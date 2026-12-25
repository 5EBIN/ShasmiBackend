#!/usr/bin/env python3
"""Shasmi API contract gate (CI). Lints the exported OpenAPI spec and diffs it against released specs.

Usage:
  python -I api_gate.py openapi.json [--baseline DIR] [--baseline-ref REF] [--allow FILE] [--oasdiff PATH]

  openapi.json   spec exported in CI from the app (never fetched from /openapi.json in prod; that is off)
  --baseline     folder of released specs, one per supported client, e.g. specs/released/desktop-1.0.0.json.
                 Keep every spec that an installer still in support was built against; delete one only when
                 its Sunset date has passed. The diff runs against each.
  --baseline-ref git ref whose committed openapi.json is also a baseline (make check: origin/main), so a
                 push to main can't break what main's clients were generated from
  --allow        lines "RULE path-or-op-glob  # reason" that waive a lint finding
  --oasdiff      oasdiff binary (default: on PATH). If missing, a built-in fallback diff runs (fewer checks).

Breaking-change diff (C22): every baseline spec is diffed with `oasdiff breaking`, failing on ERR. Two
kinds of ERR are not counted:
  - a field added to a response (response-*-property-added): oasdiff calls it breaking only because
    the response object has additionalProperties: false (pydantic extra='forbid'). Adding response
    fields is a compatible change (Google AIP-180 "Adding a field to a response message"; Zalando
    REST guideline 108/111: clients must be tolerant readers), and the generated client ignores
    unknown fields. Request bodies stay strict.
  - any change to an operation the baseline marks `x-shasmi-stub` (a planned route that answers 501):
    no client can depend on a handler that never ran. Both are printed as notes, not findings.

Exit 1 on any finding. Rule ids match checklist.md (C1..C24).
"""
import argparse, fnmatch, json, os, re, shutil, subprocess, sys, tempfile

METHODS = {"get", "post", "put", "patch", "delete"}
WRITE = {"post", "put", "patch", "delete"}
MONEY = re.compile(r"(^|_)(rate|rates|amount|total|totals|qty|quantity|price|cost|sum|value|retention|markup|net|gross|factor|percent|pct|waste|wastage)($|_)", re.I)
# Routes that address a child object without its project in the path. Each needs a parent lookup in authz.
FLAT_CHILD = re.compile(r"^/v1/(worksheet-lines|quote-lines|quote-imports|quotes|boq|sheets|packages|imports|jobs|approvals)/\{")
PROBLEM = "application/problem+json"
findings = []


def bad(rule, where, msg):
    findings.append((rule, where, msg))


def deref(spec, node, seen=None):
    seen = seen or set()
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        if ref in seen:
            return {}
        seen.add(ref)
        cur = spec
        for part in ref.lstrip("#/").split("/"):
            cur = cur.get(part, {})
        node = cur
    return node


def walk_schema(spec, s, path="", depth=0, seen=None):
    """Yield (path, schema) for every property schema, following refs once."""
    seen = set() if seen is None else seen
    if depth > 12 or not isinstance(s, dict):
        return
    if "$ref" in s:
        if s["$ref"] in seen:
            return
        seen = seen | {s["$ref"]}
    s = deref(spec, s)
    yield path, s
    for k, v in (s.get("properties") or {}).items():
        yield from walk_schema(spec, v, f"{path}.{k}" if path else k, depth + 1, seen)
    for key in ("items", "additionalProperties"):
        if isinstance(s.get(key), dict):
            yield from walk_schema(spec, s[key], path + "[]", depth + 1, seen)
    for key in ("anyOf", "oneOf", "allOf"):
        for sub in s.get(key) or []:
            yield from walk_schema(spec, sub, path, depth + 1, seen)


def types_of(s):
    t = s.get("type")
    out = set(t if isinstance(t, list) else [t] if t else [])
    for key in ("anyOf", "oneOf"):
        for sub in s.get(key) or []:
            out |= types_of(sub)
    return out


def lint(spec):
    if not str(spec.get("openapi", "")).startswith(("3.0", "3.1")):
        bad("C0", "spec", "not an OpenAPI 3.0/3.1 document")
    schemes = spec.get("components", {}).get("securitySchemes", {})
    global_sec = spec.get("security")
    op_ids = {}
    for path, item in spec.get("paths", {}).items():
        if not path.startswith("/v1/") and path not in ("/health",):
            bad("C1", path, "path outside /v1 (versioned prefix)")
        if FLAT_CHILD.match(path) and "{project_id}" not in path:
            bad("C7", path, "child object addressed without its project; authz must load the parent (allow-list with the test name that proves it)")
        for method, op in item.items():
            if method not in METHODS:
                continue
            where = f"{method.upper()} {path}"
            oid = op.get("operationId", "")
            if not oid or re.search(r"_(get|post|put|patch|delete)$", oid):
                bad("C2", where, f"operationId missing or FastAPI default ({oid!r}); set generate_unique_id_function so client names stay stable")
            if oid in op_ids:
                bad("C2", where, f"duplicate operationId {oid} (also {op_ids[oid]})")
            op_ids[oid] = where
            params = [deref(spec, p) for p in item.get("parameters", []) + op.get("parameters", [])]
            hdr = {p["name"].lower(): p for p in params if p.get("in") == "header"}
            query = {p["name"]: p for p in params if p.get("in") == "query"}
            sec = op.get("security", global_sec)
            if path != "/health" and not sec:
                bad("C3", where, "no security requirement")
            if path.startswith("/v1/portal/") and sec and not any("portal" in k.lower() for s in sec for k in s):
                bad("C4", where, "portal route must use the portal security scheme (separate audience)")
            if not path.startswith("/v1/portal/") and sec and any("portal" in k.lower() for s in sec for k in s):
                bad("C4", where, "portal scheme used outside /v1/portal")
            if method in WRITE:
                p = hdr.get("idempotency-key")
                if not p or not p.get("required"):
                    bad("C5", where, "Idempotency-Key header not declared as required")
            if method in {"put", "patch", "delete"}:
                p = hdr.get("if-match")
                if not p or not p.get("required"):
                    bad("C6", where, "If-Match header not declared as required (ETag concurrency)")
                elif "428" not in op.get("responses", {}) or "412" not in op.get("responses", {}):
                    bad("C6", where, "412 and 428 responses not documented")
            if method == "delete" and op.get("requestBody"):
                bad("C8", where, "DELETE with a body (RFC 9110 9.3.5: no defined semantics; proxies drop it)")
            if method == "patch" and op.get("requestBody"):
                ct = list(op["requestBody"].get("content", {}))
                if ct and not any(c in ("application/merge-patch+json", "application/json-patch+json") for c in ct):
                    bad("C9", where, f"PATCH body is {ct}; declare application/merge-patch+json (RFC 7396) so null vs absent is defined")
            responses = op.get("responses", {})
            errs = [c for c in responses if c[0] in "45" or c == "default"]
            if not errs:
                bad("C10", where, "no error responses documented")
            for code in errs:
                ct = deref(spec, responses[code]).get("content", {})
                if code != "422" and ct and PROBLEM not in ct:
                    bad("C10", where, f"{code} not application/problem+json")
            for code in ("401", "403", "429"):
                if path != "/health" and code not in responses and "default" not in responses:
                    bad("C10", where, f"{code} not documented")
            if op.get("deprecated"):
                hdrs = {h.lower() for r in responses.values() for h in deref(spec, r).get("headers", {})}
                if not {"deprecation", "sunset"} <= hdrs:
                    bad("C11", where, "deprecated without Deprecation (RFC 9745) and Sunset (RFC 8594) response headers")
            # request body checks
            body = deref(spec, op.get("requestBody", {}))
            for ct, media in (body.get("content") or {}).items():
                root = deref(spec, media.get("schema", {}))
                if ct.startswith("multipart/") or ct == "application/octet-stream":
                    if "x-max-bytes" not in op and "x-max-bytes" not in root:
                        bad("C12", where, "upload without x-max-bytes")
                for sp, s in walk_schema(spec, media.get("schema", {})):
                    if s.get("type") == "object" and s.get("properties") and s.get("additionalProperties", True) is not False:
                        bad("C13", where, f"request object {sp or '<root>'} allows extra fields (extra='forbid')")
                    if "array" in types_of(s) and "maxItems" not in s:
                        bad("C14", where, f"request array {sp or '<root>'} has no maxItems (bulk/batch cap)")
                    if s.get("type") == "string" and "maxLength" not in s and "enum" not in s and "const" not in s and "format" not in s and "pattern" not in s:
                        bad("C15", where, f"request string {sp} has no maxLength")
            # response checks
            for code, r in responses.items():
                r = deref(spec, r)
                for ct, media in (r.get("content") or {}).items():
                    if not ct.endswith("json"):
                        continue
                    root = deref(spec, media.get("schema", {}))
                    if code.startswith("2") and not media.get("schema"):
                        bad("C16", where, f"{code} has no response schema (untyped responses hide breaking changes from the diff)")
                    if code.startswith("2") and root.get("type") == "array":
                        bad("C17", where, "top-level JSON array; return an object so paging/metadata can be added without breaking")
                    if method == "get" and code == "200" and "items" in (root.get("properties") or {}):
                        if "limit" not in query or "cursor" not in query:
                            bad("C18", where, "collection without limit + cursor query params")
                        else:
                            mx = deref(spec, query["limit"].get("schema", {})).get("maximum")
                            if mx is None or mx > 500:
                                bad("C18", where, f"limit maximum {mx} (cap at <= 500)")
                        if "next_cursor" not in (root.get("properties") or {}):
                            bad("C18", where, "collection response without next_cursor")
            # money as strings, both directions
            schemas = [m.get("schema", {}) for m in (body.get("content") or {}).values()]
            schemas += [m.get("schema", {}) for r in responses.values() for m in (deref(spec, r).get("content") or {}).values()]
            for sch in schemas:
                for sp, s in walk_schema(spec, sch):
                    leaf = sp.split(".")[-1].rstrip("[]")
                    if MONEY.search(leaf) and types_of(s) & {"number", "integer"}:
                        bad("C19", where, f"{sp} is a JSON number; money/qty/rate must be a decimal string")
    if "servers" in spec and any("localhost" in s.get("url", "") for s in spec["servers"]):
        bad("C21", "servers", "localhost server URL in the published spec")


def normalise(spec):
    """oasdiff misreads JSON Schema 2020-12 `const` (FastAPI emits it for single-value Literal): proved on
    oasdiff 1.46.0 it reports both old enum values as removed. Turn const into a one-value enum first."""
    def fix(n):
        if isinstance(n, dict):
            if "const" in n and "enum" not in n:
                n["enum"] = [n.pop("const")]
            for v in n.values():
                fix(v)
        elif isinstance(n, list):
            for v in n:
                fix(v)
    fix(spec)
    return spec


TOLERATED = {"response-required-property-added", "response-optional-property-added"}


def stub_ops(spec):
    """(METHOD, path) of every operation marked x-shasmi-stub."""
    return {(m.upper(), p) for p, item in spec.get("paths", {}).items() for m, op in item.items()
            if m in METHODS and isinstance(op, dict) and "x-shasmi-stub" in op}


def note(msg):
    print(f"note\t{msg}", file=sys.stderr)


def fallback_diff(old, new, tag):
    """Minimal breaking-change diff when oasdiff is not installed."""
    stubs = stub_ops(old)
    def props(spec, sch):
        out = {}
        for p, s in walk_schema(spec, sch):
            out[p] = s
        return out
    for path, item in old.get("paths", {}).items():
        for m, op in item.items():
            if m not in METHODS:
                continue
            where = f"{m.upper()} {path}"
            if (m.upper(), path) in stubs:
                continue
            nop = new.get("paths", {}).get(path, {}).get(m)
            if nop is None:
                if not op.get("deprecated"):
                    bad("C22", where, f"removed without a deprecation period (vs {tag})")
                continue
            for code, r in op.get("responses", {}).items():
                if not code.startswith("2"):
                    continue
                o = deref(old, r).get("content", {}).get("application/json", {}).get("schema", {})
                n = deref(new, nop.get("responses", {}).get(code, {})).get("content", {}).get("application/json", {}).get("schema", {})
                op_, np_ = props(old, o), props(new, n)
                for k in op_:
                    if k and k not in np_:
                        bad("C22", where, f"response field {k} removed (vs {tag})")
            o = next(iter((deref(old, op.get("requestBody", {})).get("content") or {}).values()), {}).get("schema", {})
            n = next(iter((deref(new, nop.get("requestBody", {})).get("content") or {}).values()), {}).get("schema", {})
            oreq = {(p, r) for p, s in walk_schema(old, o) for r in s.get("required", [])}
            for p, s in walk_schema(new, n):
                for r in s.get("required", []):
                    if (p, r) not in oreq:
                        bad("C22", where, f"new required request field {p+'.' if p else ''}{r} (vs {tag})")


def baselines(base_dir, base_ref, spec_path):
    """(name, spec) of every baseline: the released specs in base_dir and the spec committed at base_ref."""
    out = []
    if base_dir and os.path.isdir(base_dir):
        out += [(f, json.load(open(os.path.join(base_dir, f)))) for f in sorted(os.listdir(base_dir)) if f.endswith(".json")]
    if base_ref:
        rel = os.path.relpath(os.path.abspath(spec_path), _git_root(spec_path)).replace(os.sep, "/")
        r = subprocess.run(["git", "show", f"{base_ref}:{rel}"], capture_output=True, text=True, cwd=_git_root(spec_path))
        if r.returncode != 0:
            bad("C22", base_ref, f"no committed spec to diff against: {r.stderr.strip()[:200]}")
        else:
            out.append((base_ref.replace("/", "-") + ".json", json.loads(r.stdout)))
    return out


def _git_root(spec_path):
    d = os.path.dirname(os.path.abspath(spec_path))
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, cwd=d)
    return r.stdout.strip() or d


def diff(new_path, base_dir, oasdiff, base_ref=None):
    olds = baselines(base_dir, base_ref, new_path)
    if not olds:
        return
    tmp = tempfile.mkdtemp()
    new = normalise(json.load(open(new_path)))
    npth = os.path.join(tmp, "new.json")
    json.dump(new, open(npth, "w"))
    for f, old in olds:
        old = normalise(old)
        opth = os.path.join(tmp, "old-" + f)
        json.dump(old, open(opth, "w"))
        stubs = stub_ops(old)
        if oasdiff:
            r = subprocess.run([oasdiff, "breaking", opth, npth, "--fail-on", "ERR", "--format", "json"], capture_output=True, text=True)
            try:
                items = json.loads(r.stdout or "[]")
            except json.JSONDecodeError:
                bad("C22", f, f"oasdiff failed: {r.stderr.strip()[:200]}")
                continue
            for it in items:
                if it.get("level", 3) < 3:  # not ERR
                    continue
                if it.get("id") in TOLERATED or (it.get("operation", ""), it.get("path", "")) in stubs:
                    note(f"{it.get('operation','')} {it.get('path','')} {it.get('id')} (vs {f}): not counted")
                    continue
                bad("C22", f"{it.get('operation','')} {it.get('path','')}", f"{it.get('id')}: {it.get('text','')} (vs {f})")
        else:
            note("oasdiff not found: built-in fallback diff (run `make oasdiff` for the full check)")
            fallback_diff(old, new, f)


def glob_match(r, g):
    """Waiver glob: '*' and '?' stay inside one folder, '**' crosses folders (fnmatch's '*' crosses '/')."""
    rx = "".join(".*" if t == "**" else "[^/]*" if t == "*" else "[^/]" if t == "?" else re.escape(t)
                 for t in re.split(r"(\*\*|\*|\?)", g) if t)
    return re.fullmatch(rx, r.replace("\\", "/")) is not None

def apply_allow(path):
    if not path or not os.path.exists(path):
        return findings
    rules = []
    refused = []
    for n, raw in enumerate(open(path), 1):
        body, _, reason = raw.partition("#")
        parts = body.split(None, 1)
        if len(parts) < 2 or not re.fullmatch(r"C\d+", parts[0]):
            continue
        if not reason.strip():  # a waiver needs a reason; without one it is refused, not applied
            refused.append(("WAIVER", f"{path}:{n}", f"waiver without '# reason': {raw.strip()}"))
            continue
        rules.append((parts[0], parts[1].strip()))
    return refused + [f for f in findings if not any(f[0] == r and glob_match(f[1], g) for r, g in rules)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("--baseline")
    ap.add_argument("--baseline-ref")
    ap.add_argument("--allow")
    ap.add_argument("--oasdiff", default=shutil.which("oasdiff"))
    a = ap.parse_args()
    spec = json.load(open(a.spec))
    lint(spec)
    diff(a.spec, a.baseline, a.oasdiff if a.oasdiff and os.path.exists(a.oasdiff) else None, a.baseline_ref)
    left = apply_allow(a.allow)
    for rule, where, msg in sorted(set(left)):
        print(f"{rule}\t{where}\t{msg}")
    print(f"api_gate: {len(set(left))} finding(s)", file=sys.stderr)
    sys.exit(1 if left else 0)


if __name__ == "__main__":
    main()
