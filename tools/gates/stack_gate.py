#!/usr/bin/env python3
"""Shasmi stack gate: static checks per layer. Prints violations and exits 1 if any.

Usage: python3 -I stack_gate.py <repo-root> [--layer api,web,electron,ci,supply]
Pair with: db-gate.sql (database), pip-audit + pnpm audit (fail on any), Supabase splinter,
and the runtime tests in stack_gate_runtime_test.py.
Each check id maps to a rule in stack-checklist.md. Allow-list: <repo>/tools/gate-allow.txt
lines "CHECK_ID path-glob  # reason + ADR".
"""
import ast, fnmatch, json, re, sys
from pathlib import Path

if sys.argv[1:2] == ["--selftest"]:
    # Waiver rules: no reason -> finding and not applied; "dir/*" covers only files directly in dir.
    import subprocess, tempfile
    with tempfile.TemporaryDirectory() as t:
        tp = Path(t)
        for rel, text in {"tools/gate-allow.txt": "S6 tools/gates/*  # gate source quotes the patterns\nS6 apps/x.ts\n",
                          "tools/gates/g.py": "SUPABASE_SERVICE_ROLE_KEY=x\n", "tools/gates/sub/h.py": "SUPABASE_SERVICE_ROLE_KEY=x\n",
                          "apps/x.ts": "SUPABASE_SERVICE_ROLE_KEY=x\n"}.items():
            (tp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tp / rel).write_text(text)
        out = subprocess.run([sys.executable, "-I", __file__, t, "--layer=supply"], capture_output=True, text=True).stdout
    want = {"WAIVER  tools/gate-allow.txt:2": True, "S6  tools/gates/sub/h.py": True, "S6  apps/x.ts": True, "S6  tools/gates/g.py": False}
    miss = [k for k, v in want.items() if (k in out) != v]
    print("stack_gate selftest " + ("PASS" if not miss else f"FAIL {miss}\n{out}"))
    sys.exit(1 if miss else 0)

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
LAYERS = None
for a in sys.argv[2:]:
    if a.startswith("--layer"):
        LAYERS = set(a.split("=", 1)[1].split(",")) if "=" in a else None
SKIP = {"node_modules", ".git", "scratch", "dist", "build", ".venv", "v", "__pycache__"}
def glob_match(rel, g):
    """Waiver glob: '*' and '?' stay inside one folder, '**' crosses folders (fnmatch's '*' crosses '/')."""
    rx = "".join(".*" if t == "**" else "[^/]*" if t == "*" else "[^/]" if t == "?" else re.escape(t)
                 for t in re.split(r"(\*\*|\*|\?)", g) if t)
    return re.fullmatch(rx, rel.replace("\\", "/")) is not None

allow = []
viol = []
af = ROOT / "tools" / "gate-allow.txt"
if af.exists():
    for n, raw in enumerate(af.read_text().splitlines(), 1):
        body, _, reason = raw.partition("#")
        ln = body.split()
        if len(ln) >= 2:
            if not reason.strip():  # a waiver needs a reason (as ci_gate); without one it is refused, not applied
                viol.append(f"WAIVER  tools/gate-allow.txt:{n}  waiver without '# reason': {raw.strip()}")
                continue
            allow.append((ln[0], ln[1]))

def bad(cid, path, msg):
    rel = str(Path(path).relative_to(ROOT)) if str(path).startswith(str(ROOT)) else str(path)
    if any(c == cid and glob_match(rel, g) for c, g in allow):
        return
    viol.append(f"{cid}  {rel}  {msg}")

import os
def walk():
    for d, dirs, fs in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in SKIP]
        for n in fs:
            yield Path(d) / n

def files(*exts):
    return [p for p in walk() if p.suffix in exts]

def named(*globs):
    return [p for p in walk() if any(fnmatch.fnmatch(p.name, g) for g in globs)]

def on(layer):
    return LAYERS is None or layer in LAYERS

ROUTE = {"get", "post", "put", "patch", "delete"}

# ---------------- API / backend (Python) ----------------
if on("api"):
    for f in files(".py"):
        try:
            tree = ast.parse(f.read_text(), str(f))
        except SyntaxError:
            continue
        src = f.read_text()
        for node in ast.walk(tree):
            # A1: every route declares response_model (else Decimal leaves as float)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in node.decorator_list:
                    if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ROUTE:
                        kws = {k.arg for k in d.keywords}
                        if not kws & {"response_model", "response_class"} and node.returns is None:
                            bad("A1", f, f"route {node.name}() has no response_model")
            # A2/A3: request/response models: extra=forbid, no bare Decimal (use Money/Qty/Rate types)
            if isinstance(node, ast.ClassDef) and any(
                getattr(b, "id", getattr(b, "attr", "")) == "BaseModel" for b in node.bases):
                body = ast.get_source_segment(src, node) or ""
                if "extra=\"forbid\"" not in body and "extra='forbid'" not in body:
                    bad("A2", f, f"model {node.name} does not forbid extra fields (use StrictModel)")
                for st in node.body:
                    if isinstance(st, ast.AnnAssign) and "Decimal" in ast.unparse(st.annotation):
                        bad("A3", f, f"{node.name}.{ast.unparse(st.target)} is bare Decimal; use Money/Qty/Rate")
            # A4: FastAPI() must take docs/openapi urls from settings (off in cloud prod)
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "FastAPI":
                kws = {k.arg for k in node.keywords}
                if not {"docs_url", "openapi_url"} <= kws:
                    bad("A4", f, "FastAPI() without docs_url/openapi_url from settings")
            # A5: JWT decode must pin algorithms, issuer, audience; never disable verification
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "decode" and \
                    getattr(getattr(node.func, "value", None), "id", "") in {"jwt", "jose_jwt", "pyjwt"}:
                kws = {k.arg: ast.unparse(k.value) for k in node.keywords}
                for need in ("algorithms", "issuer", "audience"):
                    if need not in kws:
                        bad("A5", f, f"jwt.decode without {need}=")
                if "HS256" in kws.get("algorithms", "") or "none" in kws.get("algorithms", "").lower():
                    bad("A5", f, "jwt.decode allows HS256/none")
                if "False" in kws.get("options", ""):
                    bad("A5", f, "jwt.decode disables a verification option")
            # A6: banned calls
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                if name in {"eval", "exec", "compile", "pickle.loads", "yaml.load", "marshal.loads"}:
                    bad("A6", f, f"banned call {name}()")
                if name in {"datetime.now", "datetime.datetime.now", "datetime.utcnow"} and not node.args and not node.keywords:
                    bad("A6", f, "naive datetime.now(); use clock port")
                if name == "float" and "/engine/" in str(f):
                    bad("A6", f, "float() in engine")
                if name.endswith("extractall") or name == "shutil.unpack_archive":
                    bad("A7", f, f"{name}(): read archive members in memory with size caps (zip slip/bomb)")
                if name in {"requests.get", "httpx.get", "urllib.request.urlopen", "httpx.AsyncClient"} \
                        and "/adapters/egress" not in str(f):
                    bad("A8", f, f"{name} outside the egress port (SSRF allow-list)")
            # A9: CORS never wildcard with credentials
        if "CORSMiddleware" in src and re.search(r"allow_origins\s*=\s*\[\s*[\"']\*", src):
            bad("A9", f, "CORS allow_origins=['*']")

# ---------------- Web (React/Vite) ----------------
if on("web"):
    for f in files(".ts", ".tsx", ".js", ".jsx", ".html"):
        s = f.read_text(errors="ignore")
        for pat, cid, msg in [
            (r"dangerouslySetInnerHTML|\.innerHTML\s*=|outerHTML\s*=|insertAdjacentHTML", "W1", "raw HTML sink"),
            (r"\beval\(|new Function\(|setTimeout\(\s*[\"'`]", "W1", "string evaluation"),
            (r"localStorage|sessionStorage", "W2", "web storage (no tokens or rates there)"),
            (r"parseFloat\(|Number\(.*(amount|rate|qty|total)", "W3", "money parsed as JS number"),
            (r"https?://(localhost|127\.0\.0\.1)", "W4", "literal localhost origin"),
            (r"window\.open\(|target=[\"']_blank[\"'](?![^>]*noopener)", "W5", "new window without platform layer/noopener"),
        ]:
            if re.search(pat, s):
                bad(cid, f, msg)
    for lock in named("pnpm-lock.yaml"):
        if set(lock.parts) & SKIP:
            continue
        s = lock.read_text(errors="ignore")
        if re.search(r"^\s+xlsx@0\.(1[0-8]|19\.[0-2])\b", s, re.M) or re.search(r"/xlsx/0\.18", s):
            bad("W6", lock, "npm 'xlsx' <=0.19.2 (CVE-2023-30533, fix only on cdn.sheetjs.com)")
    for html in named("index.html"):
        if set(html.parts) & SKIP or "web" not in str(html):
            continue
        s = html.read_text(errors="ignore")
        if "Content-Security-Policy" not in s:
            bad("W7", html, "no CSP meta (script-src 'self'; object-src 'none'; base-uri 'none')")
        elif "unsafe-inline" in s or "unsafe-eval" in s:
            bad("W7", html, "CSP allows unsafe-inline/unsafe-eval")

# ---------------- Electron ----------------
if on("electron"):
    main = [f for f in files(".ts", ".js", ".mjs", ".cjs") if "electron" in str(f)]
    blob = "\n".join(f.read_text(errors="ignore") for f in main)
    if main:
        for need, cid, msg in [
            (r"contextIsolation:\s*true", "E1", "contextIsolation: true"),
            (r"sandbox:\s*true", "E1", "sandbox: true"),
            (r"nodeIntegration:\s*false", "E1", "nodeIntegration: false"),
            (r"setWindowOpenHandler", "E2", "setWindowOpenHandler deny-by-default (#14)"),
            (r"will-navigate", "E2", "will-navigate handler (#13)"),
            (r"setPermissionRequestHandler", "E3", "setPermissionRequestHandler (#5)"),
            (r"protocol\.handle\(", "E4", "custom app:// protocol instead of file:// (#18)"),
            (r"senderFrame|validateSender", "E5", "IPC sender validation (#17)"),
        ]:
            if not re.search(need, blob):
                bad(cid, main[0], f"missing {msg}")
        for f in main:
            s = f.read_text(errors="ignore")
            if re.search(r"webSecurity:\s*false|allowRunningInsecureContent:\s*true|enableBlinkFeatures|experimentalFeatures:\s*true", s):
                bad("E1", f, "weakened webPreferences")
            if re.search(r"loadFile\(|file://", s):
                bad("E4", f, "file:// load")
            if re.search(r"shell\.openExternal\(", s) and "allowExternal" not in s:
                bad("E6", f, "shell.openExternal without URL allow-list (#15)")
    for cfg in named("electron-builder.*", "package.json"):
        if set(cfg.parts) & SKIP:
            continue
        s = cfg.read_text(errors="ignore")
        if "electron-builder" in cfg.name or '"build"' in s:
            for fuse in ("runAsNode", "enableEmbeddedAsarIntegrityValidation", "onlyLoadAppFromAsar",
                         "enableNodeOptionsEnvironmentVariable", "enableNodeCliInspectArguments"):
                if fuse not in s and "electron-builder" in cfg.name:
                    bad("E7", cfg, f"fuse {fuse} not set")
    for lock in named("pnpm-lock.yaml"):
        if set(lock.parts) & SKIP:
            continue
        m = re.search(r"electron-updater@(\d+)\.(\d+)\.(\d+)", lock.read_text(errors="ignore"))
        if m and tuple(map(int, m.groups())) < (6, 3, 0):
            bad("E8", lock, "electron-updater < 6.3.0 (CVE-2024-39698)")

# ---------------- CI (GitHub Actions) ----------------
if on("ci"):
    wf = list((ROOT / ".github" / "workflows").glob("*.y*ml")) if (ROOT / ".github").exists() else []
    if not wf:
        bad("C0", ROOT, "no CI workflows yet")
    for f in wf:
        s = f.read_text()
        if not re.search(r"^permissions:", s, re.M):
            bad("C1", f, "no top-level permissions: (default to contents: read)")
        if "pull_request_target" in s or "workflow_run" in s:
            bad("C2", f, "pull_request_target/workflow_run (Dangerous-Workflow)")
        for m in re.finditer(r"uses:\s*([^\s@]+)@([^\s#]+)", s):
            if not m.group(1).startswith("./") and not re.fullmatch(r"[0-9a-f]{40}", m.group(2)):
                bad("C3", f, f"action {m.group(1)}@{m.group(2)} not pinned by SHA")
        if re.search(r"run:.*\$\{\{\s*github\.(event|head_ref)", s):
            bad("C4", f, "untrusted github.event/head_ref interpolated into run: (script injection)")
        if re.search(r"secrets\.\w+", s) and "environment:" not in s:
            bad("C5", f, "secrets used without a protected environment")

# ---------------- Supply chain / repo hygiene ----------------
if on("supply"):
    for need, cid in [("SECURITY.md", "S1"), (".github/CODEOWNERS", "S2"), (".github/dependabot.yml", "S3"),
                      ("uv.lock", "S4"), ("pnpm-lock.yaml", "S4")]:
        if not (ROOT / need).exists():
            bad(cid, ROOT / need, f"missing {need}")
    ws = ROOT / "pnpm-workspace.yaml"
    s = ws.read_text() if ws.exists() else ""
    for key in ("minimumReleaseAge", "trustPolicy", "blockExoticSubdeps", "allowBuilds"):
        if key not in s:
            bad("S5", ws, f"pnpm {key} not set")
    # The JS checks (CI pnpm steps, `make js`) run only when the workspace root has package.json.
    for app in ("apps/web", "apps/desktop"):
        if (ROOT / app).is_dir() and not (ROOT / "package.json").exists():
            bad("S7", ROOT / "package.json", f"{app} exists without a root package.json (CI and make js would skip its checks)")
    if (ROOT / ".npmrc").exists() and "ignore-scripts=false" in (ROOT / ".npmrc").read_text():
        bad("S5", ROOT / ".npmrc", "ignore-scripts=false")
    for f in files(".py", ".ts", ".tsx", ".js", ".yml", ".yaml", ".json", ".toml", ".env"):
        s = f.read_text(errors="ignore")
        if re.search(r"eyJhbGciOi[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", s) or "SUPABASE_SERVICE_ROLE_KEY=" in s \
                or re.search(r"-----BEGIN (RSA |EC )?PRIVATE KEY-----", s):
            bad("S6", f, "secret-looking value committed (also run gitleaks)")

print("\n".join(viol) if viol else "stack gate: pass")
print(f"-- {len(viol)} violation(s)")
sys.exit(1 if viol else 0)
