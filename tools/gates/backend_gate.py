#!/usr/bin/env python3
"""Shasmi backend-layer gate (static, AST). Adds to review/stack_gate.py (A1-A13); no overlap.

Usage: python3 -I backend_gate.py <repo-root> [--src apps/api]
Exit 1 and one line per violation. IDs map to layers/backend/checklist.md.
Allow-list: <repo>/tools/gate-allow.txt, lines "BKn path-glob  # reason + ADR" (same file as stack_gate).
Paths that own a pattern on purpose (the unit of work, the error mapper, the canonical encoder)
are named in OWNERS below; change them there, not by allow-listing.
"""
import ast, fnmatch, os, re, sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
SRC = ROOT / (sys.argv[sys.argv.index("--src") + 1] if "--src" in sys.argv else "apps/api")
SKIP = {"node_modules", ".git", "scratch", ".venv", "__pycache__", "dist", "build"}
OWNERS = {  # glob of the one module allowed to do the thing
    "commit": "*/platform/uow*.py",
    "errors": "*/platform/errors*.py",
    "canon": "*/core/canon*.py",
}
ROUTE = {"get", "post", "put", "patch", "delete"}
SECRET = re.compile(r"(token|authorization|password|passwd|secret|api_?key|cookie|email|phone|rate|amount|jwt)", re.I)

def glob_match(r, g):
    """Waiver glob: '*' and '?' stay inside one folder, '**' crosses folders (fnmatch's '*' crosses '/')."""
    rx = "".join(".*" if t == "**" else "[^/]*" if t == "*" else "[^/]" if t == "?" else re.escape(t)
                 for t in re.split(r"(\*\*|\*|\?)", g) if t)
    return re.fullmatch(rx, r.replace("\\", "/")) is not None

allow, viol = [], []
af = ROOT / "tools" / "gate-allow.txt"
if af.exists():
    for n, raw in enumerate(af.read_text().splitlines(), 1):
        body, _, reason = raw.partition("#")
        p = body.split()
        if len(p) >= 2:
            if not reason.strip():  # a waiver needs a reason; without one it is refused, not applied
                if re.fullmatch(r"BK\d+", p[0]):
                    viol.append(f"WAIVER  tools/gate-allow.txt:{n}  waiver without '# reason': {raw.strip()}")
                continue
            allow.append((p[0], p[1]))

def rel(p): return str(p.relative_to(ROOT)) if str(p).startswith(str(ROOT)) else str(p)
def bad(cid, f, node, msg):
    r = rel(f)
    if any(c == cid and glob_match(r, g) for c, g in allow):
        return
    viol.append(f"{cid}  {r}:{getattr(node, 'lineno', 0)}  {msg}")
def owns(f, key): return fnmatch.fnmatch("/" + rel(f), OWNERS[key])
def name(n):
    try: return ast.unparse(n)
    except Exception: return ""
def is_route(fn):
    return any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ROUTE
               for d in fn.decorator_list)
def has_yield(fn):
    return any(isinstance(x, (ast.Yield, ast.YieldFrom)) for x in ast.walk(fn))

pyfiles = []
for d, dirs, fs in os.walk(SRC if SRC.exists() else ROOT):
    dirs[:] = [x for x in dirs if x not in SKIP]
    pyfiles += [Path(d) / n for n in fs if n.endswith(".py")]

handlers, app_files = set(), []
for f in pyfiles:
    src = f.read_text(errors="replace")
    try: tree = ast.parse(src, str(f))
    except SyntaxError as e:
        viol.append(f"BK0  {rel(f)}  does not parse: {e.msg}"); continue
    if "test" in f.name: continue
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # BK2 routes are plain def (sync SQLAlchemy runs in the threadpool, never on the event loop)
            if isinstance(node, ast.AsyncFunctionDef) and is_route(node):
                bad("BK2", f, node, f"async route {node.name}(): use def (sync DB + Decimal engine would block the loop)")
            # BK1b no commit inside a yield dependency (teardown runs after the response is sent: proved)
            if has_yield(node):
                for x in ast.walk(node):
                    if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and x.func.attr == "commit":
                        bad("BK1", f, x, f"commit() inside generator {node.name}(): client already got 200 if it fails")
        if not isinstance(node, ast.Call):
            continue
        fn, attr = name(node.func), getattr(node.func, "attr", None)
        kw = {k.arg: k.value for k in node.keywords}
        # BK1 commit only in the unit of work, before the response is built
        if attr == "commit" and not owns(f, "commit"):
            bad("BK1", f, node, "commit() outside platform/uow: the command bus owns the transaction")
        # BK3 quantize must state its rounding (default context is ROUND_HALF_EVEN: 2.665 -> 2.66, proved)
        if attr == "quantize" and len(node.args) < 2 and "rounding" not in kw:
            bad("BK3", f, node, "quantize() without rounding=: use the rounding policy")
        # BK4 no global decimal context changes; engine uses localcontext()
        if fn in {"decimal.setcontext", "setcontext"}:
            bad("BK4", f, node, "setcontext(): use decimal.localcontext(ctx)")
        # BK5 no Decimal from float
        if fn in {"Decimal", "decimal.Decimal", "D"} and node.args:
            a = node.args[0]
            if (isinstance(a, ast.Constant) and isinstance(a.value, float)) or name(a).startswith("float("):
                bad("BK5", f, node, "Decimal(float): 0.1 becomes 0.1000000000000000055...")
        # BK6 one canonical decimal encoder (normalize() gives '1E+2' and '-0'; str() keeps '1.50' vs '1.5')
        if attr == "normalize" and not owns(f, "canon"):
            bad("BK6", f, node, "normalize() outside core/canon: use canon_decimal() for hashes and keys")
        # BK7 Pydantic .errors() echoes the submitted value ('input'): only the error mapper may call it
        if attr == "errors" and not owns(f, "errors"):
            ia = kw.get("include_input")
            if not (isinstance(ia, ast.Constant) and ia.value is False):
                bad("BK7", f, node, ".errors() outside platform/errors (echoes rates/PII in 'input')")
        # BK8 no hand-parsed bodies (json.loads recursion -> 500 at depth 1000, proved; bypasses StrictModel)
        if fn.endswith("request.json") or (fn in {"json.loads", "orjson.loads"} and "request" in name(node)):
            bad("BK8", f, node, "hand-parsed request body: declare a StrictModel parameter")
        # BK9 no string-built SQL
        if fn in {"text", "sqlalchemy.text", "sa.text"} or attr in {"exec_driver_sql"} or \
                (attr == "execute" and node.args and isinstance(node.args[0], (ast.JoinedStr, ast.BinOp))):
            a0 = node.args[0] if node.args else None
            if isinstance(a0, ast.JoinedStr) or (isinstance(a0, ast.BinOp) and isinstance(a0.op, (ast.Mod, ast.Add))) or \
                    (isinstance(a0, ast.Call) and getattr(a0.func, "attr", "") == "format"):
                bad("BK9", f, node, "SQL built with f-string/%/+/format: bind parameters")
        # BK10 no secrets or money in log calls
        if attr in {"debug", "info", "warning", "error", "exception", "critical", "log"} and \
                re.match(r"(log|logger|_log|LOG|structlog|logging)\b", fn):
            for i, a in enumerate(list(node.args) + list(kw.values())):
                for n in ast.walk(a):
                    nm = n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else \
                        (n.value if i and isinstance(n, ast.Constant) and isinstance(n.value, str) else None)
                    if nm and SECRET.search(nm):
                        bad("BK10", f, node, f"log call passes '{nm}' (secret/PII/rate): log ids only"); break
                else: continue
                break
        # BK11 proxy headers trusted from anyone (spoofed X-Forwarded-For in audit ip and rate limits)
        fa = kw.get("forwarded_allow_ips")
        if fa is not None and isinstance(fa, ast.Constant) and str(fa.value).strip() == "*":
            bad("BK11", f, node, "forwarded_allow_ips='*': list the load balancer subnet")
        # BK12 engine pool sized explicitly (threadpool 40 vs default pool 5+10, then 30 s waits)
        if fn in {"create_engine", "sqlalchemy.create_engine", "sa.create_engine"}:
            for need in ("pool_size", "max_overflow", "pool_timeout", "pool_pre_ping"):
                if need not in kw:
                    bad("BK12", f, node, f"create_engine() without {need}=")
        # BK13 no raising the recursion limit to make a parser 'work'
        if fn == "sys.setrecursionlimit":
            bad("BK13", f, node, "setrecursionlimit(): make the formula parser iterative or depth-capped")
        # BK14 no int()/format on request Decimals before bounds (int(D('1e300000')) takes 1 s, proved) - heuristic
        if fn == "int" and node.args and re.search(r"(qty|quantity|amount|rate|count|number)", name(node.args[0]), re.I):
            bad("BK14", f, node, f"int({name(node.args[0])}): check bounds first or use a bounded type")
        # collect exception handlers for BK15
        if attr in {"add_exception_handler", "exception_handler"} and node.args:
            handlers.add(name(node.args[0]).split(".")[-1])
        if fn == "FastAPI":
            app_files.append((f, node))
    # BK4 also: assignment to getcontext().x
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign)):
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                if "getcontext()" in name(t):
                    bad("BK4", f, node, "assigns getcontext(): use decimal.localcontext(ctx)")

# BK15 one problem+json mapper covers all three error sources (else 500 is text/plain, 404/405 {"detail"}: proved)
for f, node in app_files:
    for need in ("RequestValidationError", "HTTPException", "Exception"):
        if need not in handlers:
            bad("BK15", f, node, f"no exception handler for {need} (register the RFC 9457 mapper)")

print("\n".join(sorted(viol)) or "backend gate: clean")
print(f"{len(viol)} violation(s) in {len(pyfiles)} file(s) under {rel(SRC) if SRC.exists() else '.'}")
sys.exit(1 if viol else 0)
