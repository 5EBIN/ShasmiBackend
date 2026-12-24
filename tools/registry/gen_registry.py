#!/usr/bin/env python3
"""Shasmi code registry: one AST-generated map of every function, class, method and route.

Agents and people search it before writing code, so the same logic is not written twice.
Stdlib only; run it isolated:

    python3 -I tools/registry/gen_registry.py            # regenerate docs/registry/*
    python3 -I tools/registry/gen_registry.py --check    # fail if stale or duplicated (CI)
    python3 -I tools/registry/gen_registry.py find "round rate"
    python3 -I tools/registry/gen_registry.py who-calls D

Format: docs/registry/registry.schema.json. Records carry `lang`, so the TypeScript extractor
for the shasmi frontend repo emits the same shape with lang "ts".
"""

from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

FORMAT_VERSION = 1
GENERATOR = "tools/registry/gen_registry.py"
ALLOW_MARK = "registry-allow-duplicate:"
MIN_BODY_NODES = 20  # below this a body is too small for "same logic" to mean anything
NEAR_THRESHOLD = 0.8  # REGISTRY-spec.md: score > 0.8 = warning
ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket"}
REGEN_CMD = "python3 -I tools/registry/gen_registry.py"
CHECK_CMD = f"{REGEN_CMD} --check"


@dataclass
class Symbol:
    """One registry record (see registry.schema.json)."""

    id: str
    kind: str
    name: str
    qualname: str
    module: str
    file: str
    line: int
    signature: str
    doc: str
    exported: bool
    lang: str = "py"
    route: dict[str, str] | None = None
    ast_hash: str | None = None
    calls: list[str] = field(default_factory=list)
    called_by: list[str] = field(default_factory=list)
    allow_duplicate: str | None = None
    # not serialised
    node: ast.AST | None = field(default=None, repr=False)
    raw_calls: set[str] = field(default_factory=set, repr=False)
    params: list[str] = field(default_factory=list, repr=False)
    stub: bool = False

    def record(self) -> dict[str, object]:
        """The JSON record, with stable key order."""
        out: dict[str, object] = {
            "id": self.id,
            "lang": self.lang,
            "kind": self.kind,
            "name": self.name,
            "qualname": self.qualname,
            "module": self.module,
            "file": self.file,
            "line": self.line,
            "signature": self.signature,
            "doc": self.doc,
            "exported": self.exported,
            "calls": self.calls,
            "called_by": self.called_by,
            "ast_hash": self.ast_hash,
        }
        if self.route is not None:
            out["route"] = self.route
        if self.allow_duplicate is not None:
            out["allow_duplicate"] = self.allow_duplicate
        return out


@dataclass
class Module:
    """A parsed source module and its import aliases."""

    name: str
    file: str
    tree: ast.Module
    lines: list[str]
    aliases: dict[str, str] = field(default_factory=dict)
    all_names: set[str] | None = None


# ---------------------------------------------------------------- extraction


def module_name(path: Path, root: Path) -> str:
    """Dotted module name of a file under a source root (`__init__` maps to the package)."""
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def first_doc_line(node: ast.AST) -> str:
    """First line of a docstring, or an empty string."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Module):
        doc = ast.get_docstring(node)
        if doc:
            return doc.strip().splitlines()[0].strip()
    return ""


def signature_of(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """`(args) -> ret` as written, defaults included."""
    sig = f"({ast.unparse(node.args)})"
    if node.returns is not None:
        sig += f" -> {ast.unparse(node.returns)}"
    return ("async " if isinstance(node, ast.AsyncFunctionDef) else "") + sig


def class_signature(node: ast.ClassDef) -> str:
    """`(Base1, Base2)` as written."""
    bases = [ast.unparse(b) for b in node.bases] + [ast.unparse(k) for k in node.keywords]
    return f"({', '.join(bases)})" if bases else ""


def read_aliases(mod: Module) -> None:
    """Map each module-level imported name to the dotted target it refers to."""
    package = mod.name if mod.file.endswith("__init__.py") else mod.name.rpartition(".")[0]
    for node in mod.tree.body:
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    mod.aliases[a.asname] = a.name
                else:
                    head = a.name.split(".")[0]
                    mod.aliases[head] = head
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                parts = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
                base = ".".join([*parts, *([base] if base else [])])
            for a in node.names:
                if a.name != "*":
                    mod.aliases[a.asname or a.name] = f"{base}.{a.name}" if base else a.name
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                continue
            if isinstance(value, list | tuple):
                mod.all_names = {str(v) for v in value}


def is_stub(body: list[ast.stmt]) -> bool:
    """Body is only a docstring and/or `...`/`pass`/`raise NotImplementedError`."""
    rest = [
        s
        for s in body
        if not (
            isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str)
        )
    ]
    if not rest:
        return True
    if len(rest) != 1:
        return False
    s = rest[0]
    if isinstance(s, ast.Pass):
        return True
    if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis:
        return True
    if isinstance(s, ast.Raise) and s.exc is not None:
        exc = s.exc.func if isinstance(s.exc, ast.Call) else s.exc
        return isinstance(exc, ast.Name) and exc.id == "NotImplementedError"
    return False


def route_of(node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, str] | None:
    """`{method, path}` when decorated like `@app.get("/x")` / `@router.post("/y")`."""
    for dec in node.decorator_list:
        if (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Attribute)
            and dec.func.attr in ROUTE_METHODS
            and dec.args
            and isinstance(dec.args[0], ast.Constant)
            and isinstance(dec.args[0].value, str)
        ):
            method = "*" if dec.func.attr == "api_route" else dec.func.attr.upper()
            return {"method": method, "path": dec.args[0].value}
    return None


def allow_reason(mod: Module, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> str | None:
    """Reason from `# registry-allow-duplicate: <reason>` on the def line or the lines above it."""
    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    for lineno in range(first - 1, node.lineno + 1):  # line above the decorators .. def line
        if 1 <= lineno <= len(mod.lines):
            text = mod.lines[lineno - 1]
            if ALLOW_MARK in text:
                reason = text.split(ALLOW_MARK, 1)[1].strip()
                return reason or None
    return None


def exported_name(name: str, mod: Module) -> bool:
    """Module-level public: no leading underscore, listed in `__all__` when the module has one."""
    if name.startswith("_"):
        return False
    return mod.all_names is None or name in mod.all_names


def collect_symbols(mod: Module) -> Iterator[Symbol]:
    """Top-level functions and classes, methods, and nested route handlers."""

    def func_symbol(
        node: ast.FunctionDef | ast.AsyncFunctionDef, qual: str, kind: str, exported: bool
    ) -> Symbol:
        route = route_of(node)
        args = node.args
        params = [
            a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs] if a.arg not in {"self", "cls"}
        ]
        return Symbol(
            id=f"py:{qual}",
            kind="route" if route else kind,
            name=node.name,
            qualname=qual,
            module=mod.name,
            file=mod.file,
            line=node.lineno,
            signature=signature_of(node),
            doc=first_doc_line(node),
            exported=exported or route is not None,
            route=route,
            allow_duplicate=allow_reason(mod, node),
            node=node,
            params=params,
            stub=is_stub(node.body),
        )

    def nested_routes(node: ast.AST, qual: str) -> Iterator[Symbol]:
        for child in ast.walk(node):
            if (
                child is not node
                and isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                and route_of(child)
            ):
                yield func_symbol(child, f"{qual}.{child.name}", "function", True)

    for node in mod.tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            qual = f"{mod.name}.{node.name}"
            yield func_symbol(node, qual, "function", exported_name(node.name, mod))
            yield from nested_routes(node, qual)
        elif isinstance(node, ast.ClassDef):
            qual = f"{mod.name}.{node.name}"
            cls_exported = exported_name(node.name, mod)
            yield Symbol(
                id=f"py:{qual}",
                kind="class",
                name=node.name,
                qualname=qual,
                module=mod.name,
                file=mod.file,
                line=node.lineno,
                signature=class_signature(node),
                doc=first_doc_line(node),
                exported=cls_exported,
                allow_duplicate=allow_reason(mod, node),
                node=node,
            )
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    mqual = f"{qual}.{item.name}"
                    dunder = item.name.startswith("__") and item.name.endswith("__")
                    is_public = cls_exported and (dunder or not item.name.startswith("_"))
                    yield func_symbol(item, mqual, "method", is_public)


# ---------------------------------------------------------------- call graph


def dotted(node: ast.expr) -> str | None:
    """`a.b.c` for a Name/Attribute chain, else None."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def body_calls(sym: Symbol, nested: set[int]) -> set[str]:
    """Dotted callee expressions in a symbol's own body (nested registered defs excluded)."""
    found: set[str] = set()
    root = sym.node
    if root is None or isinstance(root, ast.ClassDef):
        return found
    stack: list[ast.AST] = [*root.body] if isinstance(root, ast.FunctionDef | ast.AsyncFunctionDef) else []
    while stack:
        node = stack.pop()
        if id(node) in nested and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            stack.extend(node.decorator_list)  # decorators run in the enclosing scope
            continue
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name:
                found.add(name)
        stack.extend(ast.iter_child_nodes(node))
    return found


def resolve(expr: str, sym: Symbol, modules: dict[str, Module], by_qual: dict[str, Symbol]) -> str | None:
    """Registry id for a dotted callee as seen from `sym`, following import aliases."""
    mod = modules[sym.module]
    head, _, rest = expr.partition(".")
    if head in {"self", "cls"} and rest:
        target = f"{sym.qualname.rpartition('.')[0]}.{rest}"
    elif head in mod.aliases:
        target = mod.aliases[head] + (f".{rest}" if rest else "")
    else:
        target = f"{mod.name}.{expr}"
    for _ in range(6):  # follow re-exports (package __init__ importing from submodules)
        if target in by_qual:
            return by_qual[target].id
        mod_part, _, name = target.rpartition(".")
        owner = modules.get(mod_part)
        if owner is not None and name in owner.aliases:
            target = owner.aliases[name]
            continue
        # module.Class.method where module.Class is an alias
        outer, _, tail = mod_part.rpartition(".")
        owner = modules.get(outer)
        if owner is None or tail not in owner.aliases:
            return None
        target = f"{owner.aliases[tail]}.{name}"
    return None


# ---------------------------------------------------------------- duplicates


class _Normalise(ast.NodeTransformer):
    """Rename identifiers to positional placeholders, abstract literals, drop annotations."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def _rename(self, name: str) -> str:
        return self.names.setdefault(name, f"v{len(self.names)}")

    def visit_Name(self, node: ast.Name) -> ast.AST:
        return ast.copy_location(ast.Name(id=self._rename(node.id), ctx=ast.Load()), node)

    def visit_arg(self, node: ast.arg) -> ast.AST:
        return ast.arg(arg=self._rename(node.arg), annotation=None)

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        return ast.Constant(value=type(node.value).__name__)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST | None:
        if node.value is None:
            return None
        out: ast.AST = self.visit(ast.Assign(targets=[node.target], value=node.value))
        return out

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        node.returns = None
        node.name = self._rename(node.name)
        return self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        node.returns = None
        node.name = self._rename(node.name)
        return self.generic_visit(node)


def structural_hash(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """Hash of the normalised args + body; None for stubs and bodies under MIN_BODY_NODES."""
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        if isinstance(body[0].value.value, str):
            body = body[1:]
    if not body or is_stub(body):
        return None
    if sum(1 for stmt in body for _ in ast.walk(stmt)) < MIN_BODY_NODES:
        return None
    norm = _Normalise()
    args = norm.visit(copy.deepcopy(node.args))
    stmts = [norm.visit(copy.deepcopy(s)) for s in body]
    dump = ast.dump(args) + "|" + "|".join(ast.dump(s) for s in stmts if s is not None)
    return hashlib.sha256(dump.encode()).hexdigest()[:16]


def words(text: str) -> list[str]:
    """Lower-case word tokens, splitting snake_case and camelCase."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [w for w in re.split(r"[^A-Za-z0-9]+", text.lower()) if w]


def trigrams(text: str) -> set[str]:
    """Character trigrams of the joined word tokens."""
    s = f"  {' '.join(words(text))} "
    return {s[i : i + 3] for i in range(len(s) - 2)}


def jaccard(a: set[str], b: set[str]) -> float:
    """Set overlap in [0, 1]; two empty sets score 0."""
    return len(a & b) / len(a | b) if a and b else 0.0


def near_score(a: Symbol, b: Symbol) -> float:
    """Intent similarity of two functions: name trigrams, doc words, parameter names."""
    name = jaccard(trigrams(a.name), trigrams(b.name))
    doc = jaccard(set(words(a.doc)), set(words(b.doc)))
    params = jaccard(set(a.params), set(b.params)) if a.params or b.params else 1.0
    return round(0.5 * name + 0.3 * doc + 0.2 * params, 3)


def where(s: Symbol) -> str:
    """`file:line name()`."""
    return f"{s.file}:{s.line} {s.qualname}()"


def find_duplicates(symbols: list[Symbol]) -> list[str]:
    """DUPLICATE errors: same structural hash in two places, second copy not allow-listed."""
    seen: dict[str, Symbol] = {}
    errors: list[str] = []
    for s in sorted(symbols, key=lambda s: (s.file, s.line)):
        if s.ast_hash is None:
            continue
        first = seen.setdefault(s.ast_hash, s)
        if first is not s and s.allow_duplicate is None:
            errors.append(
                f"DUPLICATE {where(s)} has the same body as {where(first)}.\n"
                f"  Reuse {first.name}() or put `# {ALLOW_MARK} <reason>` above {s.name}. "
                f"Re-run: {CHECK_CMD}"
            )
    return errors


def find_near(symbols: list[Symbol], known: set[str]) -> list[str]:
    """NEAR warnings for functions new since the committed registry that look like an existing one."""
    funcs = [s for s in symbols if s.kind in {"function", "method", "route"} and not s.stub]
    fresh = [s for s in funcs if s.id not in known and s.allow_duplicate is None]
    warnings: list[str] = []
    for s in fresh:
        best: tuple[float, Symbol] | None = None
        for o in funcs:
            if o is s or (s.kind == o.kind == "method" and s.name == o.name):
                continue  # same-name methods implement one interface on purpose
            score = near_score(s, o)
            if score > NEAR_THRESHOLD and (best is None or score > best[0]):
                best = (score, o)
        if best:
            warnings.append(
                f"NEAR {where(s)} looks like {where(best[1])} (score {best[0]}).\n"
                f"  Check whether {best[1].name}() already does this; "
                f"if not, put `# {ALLOW_MARK} <reason>` above {s.name}."
            )
    return warnings


# ---------------------------------------------------------------- build + render


def iter_sources(root: Path, src_dirs: Iterable[str]) -> Iterator[tuple[Path, Path]]:
    """(file, source root) for every .py file, sorted."""
    for d in src_dirs:
        base = root / d
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" not in path.parts:
                yield path, base


def build(root: Path, src_dirs: Iterable[str] = ("src",)) -> list[Symbol]:
    """Parse every module and return symbols with resolved, sorted call edges."""
    modules: dict[str, Module] = {}
    for path, base in iter_sources(root, src_dirs):
        text = path.read_text(encoding="utf-8")
        mod = Module(
            name=module_name(path, base),
            file=path.relative_to(root).as_posix(),
            tree=ast.parse(text, filename=str(path)),
            lines=text.splitlines(),
        )
        read_aliases(mod)
        modules[mod.name] = mod
    symbols: list[Symbol] = []
    for mod in modules.values():
        symbols.extend(collect_symbols(mod))
    by_qual = {s.qualname: s for s in symbols}
    nested = {id(s.node) for s in symbols if s.node is not None}
    for s in symbols:
        if isinstance(s.node, ast.FunctionDef | ast.AsyncFunctionDef):
            s.ast_hash = structural_hash(s.node)
            s.raw_calls = body_calls(s, nested - {id(s.node)})
    by_id = {s.id: s for s in symbols}
    for s in symbols:
        targets = {t for e in s.raw_calls if (t := resolve(e, s, modules, by_qual)) and t != s.id}
        s.calls = sorted(targets)
        for t in targets:
            by_id[t].called_by.append(s.id)
    for s in symbols:
        s.called_by.sort()
    symbols.sort(key=lambda s: (s.file, s.line, s.qualname))
    return symbols


def render_json(symbols: list[Symbol]) -> str:
    """registry.json text (deterministic)."""
    doc = {"format": FORMAT_VERSION, "generator": GENERATOR, "symbols": [s.record() for s in symbols]}
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def _cell(text: str, limit: int = 90) -> str:
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _short(ids: list[str], limit: int = 4) -> str:
    names = [i.rsplit(".", 1)[-1] for i in ids]
    more = f" +{len(names) - limit}" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def render_md(symbols: list[Symbol]) -> str:
    """CODE_REGISTRY.md text (deterministic)."""
    out = [
        "# Code registry",
        "",
        f"Generated by `{REGEN_CMD}` from the AST. Do not edit; regenerate.",
        'Search here (or `gen_registry.py find "words"`) before writing a function.',
        "",
        f"{len(symbols)} symbols. Kinds: "
        + ", ".join(
            f"{k} {sum(1 for s in symbols if s.kind == k)}" for k in ("class", "function", "method", "route")
        ),
        "",
    ]
    routes = [s for s in symbols if s.route]
    if routes:
        out += ["## Routes", "", "| method | path | handler | where |", "|---|---|---|---|"]
        for s in sorted(routes, key=lambda s: (s.route or {}).get("path", "")):
            r = s.route or {}
            out.append(f"| {r['method']} | `{r['path']}` | {s.name} | {s.file}:{s.line} |")
        out.append("")
    by_module: dict[str, list[Symbol]] = {}
    for s in symbols:
        by_module.setdefault(s.module, []).append(s)
    for module in sorted(by_module):
        out += [
            f"## {module}",
            "",
            "| symbol | where | signature | does | callers | calls |",
            "|---|---|---|---|---|---|",
        ]
        for s in by_module[module]:
            label = s.qualname[len(module) + 1 :]
            if not s.exported:
                label += " (private)"
            out.append(
                f"| `{_cell(label, 60)}` | {s.file}:{s.line} | `{_cell(s.signature)}` | {_cell(s.doc)} "
                f"| {_short(s.called_by)} | {_short(s.calls)} |"
            )
        out.append("")
    return "\n".join(out)


def outputs(symbols: list[Symbol], out_dir: Path) -> dict[Path, str]:
    """Generated file path -> content."""
    return {out_dir / "registry.json": render_json(symbols), out_dir / "CODE_REGISTRY.md": render_md(symbols)}


def ids_in(text: str | None) -> set[str]:
    """Symbol ids in registry.json text (empty when missing or unreadable)."""
    try:
        data = json.loads(text or "")
        return {str(r["id"]) for r in data.get("symbols", [])}
    except (ValueError, KeyError, TypeError, AttributeError):
        return set()


def read_text(path: Path) -> str | None:
    """File text, or None when it does not exist."""
    return path.read_text(encoding="utf-8") if path.exists() else None


def text_at(root: Path, ref: str, rel: str) -> str | None:
    """`git show ref:rel`, or None when git, the ref or the file is missing."""
    try:
        res = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(root), "show", f"{ref}:{rel}"],  # noqa: S607 - git from PATH
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return res.stdout if res.returncode == 0 else None


# ---------------------------------------------------------------- queries


def load(path: Path) -> list[dict[str, object]]:
    """Records from a registry.json."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data["symbols"])


def find(
    records: list[dict[str, object]], query: str, limit: int = 10
) -> list[tuple[float, dict[str, object]]]:
    """Rank records by word and trigram overlap of the query with name, doc and module."""
    q_words, q_tri = set(words(query)), trigrams(query)
    ranked: list[tuple[float, dict[str, object]]] = []
    for r in records:
        name, doc, module = str(r["name"]), str(r["doc"]), str(r["module"])
        score = (
            2.0 * jaccard(q_tri, trigrams(name))
            + 1.0 * len(q_words & set(words(f"{name} {doc}"))) / max(len(q_words), 1)
            + 0.3 * len(q_words & set(words(module))) / max(len(q_words), 1)
        )
        if score > 0.2:
            ranked.append((round(score, 3), r))
    ranked.sort(key=lambda t: (-t[0], str(t[1]["id"])))
    return ranked[:limit]


def who_calls(records: list[dict[str, object]], name: str) -> list[dict[str, object]]:
    """Records whose qualname is `name` or ends with `.name`."""
    return [r for r in records if r["qualname"] == name or str(r["qualname"]).endswith(f".{name}")]


# ---------------------------------------------------------------- CLI


def query(json_path: Path, cmd: str, args: argparse.Namespace) -> int:
    """`find` and `who-calls` over the committed registry.json."""
    if not json_path.exists():
        print(f"No registry at {json_path}. Run: {REGEN_CMD}", file=sys.stderr)
        return 2
    records = load(json_path)
    if cmd == "find":
        for score, r in find(records, args.query, args.n):
            print(f"{score:5.2f}  {r['file']}:{r['line']}  {r['qualname']}{r['signature']}  {r['doc']}")
            callers = [str(c) for c in r["called_by"]]  # type: ignore[attr-defined]
            if callers:
                print(f"       called by: {_short(callers, 6)}")
        return 0
    hits = who_calls(records, args.symbol)
    if not hits:
        print(f"No symbol named {args.symbol!r}. Try: {REGEN_CMD} find {args.symbol!r}", file=sys.stderr)
        return 1
    for r in hits:
        callers = [str(c) for c in r["called_by"]]  # type: ignore[attr-defined]
        print(f"{r['qualname']} ({r['file']}:{r['line']}): {len(callers)} caller(s)")
        for c in callers:
            print(f"  {c}")
    return 0


def stale_message(root: Path, stale: list[Path], json_path: Path, symbols: list[Symbol]) -> str:
    """STALE error naming the out-of-date files and the symbols added or removed."""
    before = ids_in(read_text(json_path))
    after = {s.id for s in symbols}
    added, removed = sorted(after - before), sorted(before - after)
    detail = ""
    if added or removed:
        detail = f" (+{len(added)} -{len(removed)} symbols: {', '.join((added + removed)[:5])})"
    names = ", ".join(path.relative_to(root).as_posix() for path in stale)
    return f"STALE {names} differ from the code{detail}.\n  Run: {REGEN_CMD} and commit the result."


def main(argv: list[str] | None = None) -> int:
    """Entry point; returns the exit code."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    p.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (default: cwd)")
    p.add_argument("--src", action="append", help="source dir under root (default: src)")
    p.add_argument("--out", type=Path, default=Path("docs/registry"), help="output dir under root")
    p.add_argument("--check", action="store_true", help="fail if outputs are stale or a duplicate exists")
    p.add_argument(
        "--base", help="git ref whose registry counts as known for NEAR warnings, e.g. origin/main"
    )
    sub = p.add_subparsers(dest="cmd")
    f = sub.add_parser("find", help="ranked matches for words")
    f.add_argument("query")
    f.add_argument("-n", type=int, default=10)
    w = sub.add_parser("who-calls", help="callers of a symbol (name or qualname)")
    w.add_argument("symbol")
    args = p.parse_args(argv)
    root: Path = args.root.resolve()
    out_dir = root / args.out
    json_path = out_dir / "registry.json"
    if args.cmd:
        return query(json_path, args.cmd, args)

    symbols = build(root, args.src or ["src"])
    files = outputs(symbols, out_dir)
    rel = json_path.relative_to(root).as_posix()
    previous = text_at(root, args.base, rel) if args.base else read_text(json_path)
    if previous is not None:
        for warning in find_near(symbols, ids_in(previous)):
            print(warning, file=sys.stderr)
    if not args.check:
        out_dir.mkdir(parents=True, exist_ok=True)
        for path, text in files.items():
            path.write_text(text, encoding="utf-8")
        print(f"registry: {len(symbols)} symbols -> {args.out}")
        return 0

    failures = find_duplicates(symbols)
    stale = [path for path, text in files.items() if read_text(path) != text]
    if stale:
        failures.append(stale_message(root, stale, json_path, symbols))
    for failure in failures:
        print(failure, file=sys.stderr)
    if failures:
        return 1
    print(f"registry: {len(symbols)} symbols, up to date, no duplicates")
    return 0


if __name__ == "__main__":
    sys.exit(main())
