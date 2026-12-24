#!/usr/bin/env python3
"""Shasmi CI / supply-chain gate. Stdlib only; run with `python -I`.

Usage:
  python -I ci_gate.py REPO_ROOT [--base REF] [--licences] [--github OWNER/REPO] [--zizmor]

  REPO_ROOT    repository root
  --base REF   also flag protected paths changed since REF (gate self-modification; warn, exit 2)
  --licences   scan the active venv (importlib.metadata) and node_modules for denied licences/packages
  --github     read live repo settings with `gh api` (workflow token default, PR self-approval, rulesets)
  --zizmor     also run zizmor (pinned in the uv dev group) on .github/workflows; its findings fail too

Rule ids G1..G17 match checklist.md. Complements review/stack_gate.py (C1-C5, S1-S7): where a rule
overlaps, this gate checks what the regex there misses (proofs/README.md).
Exit 0 clean, 1 on any finding, 2 on warnings only. Waivers: tools/gate-allow.txt lines
"G<n> path-glob  # reason" (same file stack_gate reads).
"""
import fnmatch, json, os, re, subprocess, sys
from pathlib import Path

args = sys.argv[1:]
if args[:1] == ["--selftest"]:
    # Waiver rules (same as stack_gate/electron_gate): a G line without '# reason' is a G0 finding and
    # is not applied; '*' and '?' stay inside one folder, '**' crosses folders.
    import tempfile
    wf = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ${{ github.event.issue.title }}\n"
    with tempfile.TemporaryDirectory() as t:
        tp = Path(t)
        for rel, text in {"tools/gate-allow.txt": "G2 .github/*  # too broad: must not reach workflows/\nG2 .github/workflows/b.yml\n"
                                                  "G2 .github/**/c.yml  # '**' crosses folders\n",
                          ".github/workflows/a.yml": wf, ".github/workflows/b.yml": wf, ".github/workflows/c.yml": wf}.items():
            (tp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tp / rel).write_text(text)
        out = subprocess.run([sys.executable, "-I", __file__, t], capture_output=True, text=True).stdout
    want = {"G0   tools/gate-allow.txt:2": True, "G2   .github/workflows/a.yml": True,
            "G2   .github/workflows/b.yml": True, "G2   .github/workflows/c.yml": False}
    miss = [k for k, v in want.items() if (k in out) != v]
    print("ci_gate selftest " + ("PASS" if not miss else f"FAIL {miss}\n{out}"))
    sys.exit(1 if miss else 0)
if not args or args[0].startswith("-"):
    print(__doc__); sys.exit(64)
ROOT = Path(args[0]).resolve()
opt = lambda k: (args[args.index(k) + 1] if k in args and args.index(k) + 1 < len(args) else None)
findings, warns = [], []
allow = []
af = ROOT / "tools" / "gate-allow.txt"
def glob_match(r, g):
    """Waiver glob: '*' and '?' stay inside one folder, '**' crosses folders (fnmatch's '*' crosses '/')."""
    rx = "".join(".*" if t == "**" else "[^/]*" if t == "*" else "[^/]" if t == "?" else re.escape(t)
                 for t in re.split(r"(\*\*|\*|\?)", g) if t)
    return re.fullmatch(rx, r.replace("\\", "/")) is not None

if af.exists():
    for n, ln in enumerate(af.read_text().splitlines(), 1):
        body, _, reason = ln.partition("#")
        p = body.split()
        if len(p) >= 2:
            if not reason.strip():  # a waiver needs a reason; G lines without one are a finding, never applied
                if re.fullmatch(r"G\d+", p[0]):
                    findings.append(f"G0   tools/gate-allow.txt:{n}  waiver without '# reason': {ln.strip()}")
                continue
            allow.append((p[0], p[1]))

def rel(p):
    try: return str(Path(p).resolve().relative_to(ROOT))
    except Exception: return str(p)

def bad(rule, where, msg, warn=False):
    r = rel(where)
    if any(rule == a and glob_match(r, g) for a, g in allow): return
    (warns if warn else findings).append(f"{rule:4} {r}  {msg}")

def read(p):
    p = ROOT / p
    return p.read_text(errors="ignore") if p.exists() else None

SHA = re.compile(r"^[0-9a-f]{40}$")
UNTRUSTED = re.compile(r"\$\{\{\s*(github\.(event\.(issue|comment|review|review_comment|pull_request|head_commit|commits|discussion|pages|workflow_run)[^}]*|head_ref)|inputs\.[^}]*|steps\.[^}]*outputs[^}]*)\s*\}\}")

# ---------- workflow model: jobs, per-job text, run/script blocks (no YAML lib needed) ----------
def blocks(text, key):
    """Yield (lineno, body) for `key:` scalars incl. multi-line | and > blocks."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(rf"^(\s*)(-\s+)?{key}:\s*(.*)$", lines[i])
        if m:
            ind = len(m.group(1)) + (len(m.group(2) or ""))
            rest = m.group(3)
            if rest.strip()[:1] in ("|", ">"):
                body, j = [], i + 1
                while j < len(lines) and (not lines[j].strip() or len(lines[j]) - len(lines[j].lstrip()) > ind):
                    body.append(lines[j]); j += 1
                yield i + 1, "\n".join(body); i = j; continue
            yield i + 1, rest
        i += 1

def jobs(text):
    """Split a workflow into {job_id: text} by the `jobs:` map (2-space or any indent)."""
    m = re.search(r"^jobs:\s*$", text, re.M)
    if not m: return {}
    body = text[m.end():].splitlines()
    out, cur, ind = {}, None, None
    for ln in body:
        if ln.strip() and not ln.startswith((" ", "\t")): break
        mm = re.match(r"^(\s+)([A-Za-z0-9_-]+):\s*$", ln)
        if mm and (ind is None or len(mm.group(1)) == ind):
            ind = len(mm.group(1)); cur = mm.group(2); out[cur] = []; continue
        if cur: out[cur].append(ln)
    return {k: "\n".join(v) for k, v in out.items()}

wfdir = ROOT / ".github" / "workflows"
wfs = sorted(list(wfdir.glob("*.yml")) + list(wfdir.glob("*.yaml"))) if wfdir.exists() else []
release_wfs = []
for f in wfs:
    s = f.read_text(errors="ignore")
    trig = s.split("jobs:")[0]
    is_release = bool(re.search(r"\b(release|tags|workflow_dispatch|schedule)\b", trig)) and "pull_request" not in trig
    if is_release: release_wfs.append((f, s))
    # G1 permissions: write-all / read-all-but-broad at top level; top-level write scopes
    top = re.search(r"^permissions:\s*(.*)$", s, re.M)
    if top and top.group(1).strip() in ("write-all",):
        bad("G1", f, "top-level permissions: write-all")
    for _, body in blocks(s, "permissions"):
        if "write-all" in body and not (top and top.group(1).strip() == "write-all"):
            bad("G1", f, "job permissions: write-all")
    if top and not top.group(1).strip():
        tb = s[top.end():].split("\n\n")[0]
        if re.search(r"^\s+\w[\w-]*:\s*write", tb, re.M):
            bad("G1", f, "write scope granted at top level; grant it per job")
    if "pull_request" in trig and re.search(r"(contents|packages|id-token|actions|pull-requests|deployments):\s*write", s) and not is_release:
        bad("G1", f, "PR workflow holds a write scope (PR code runs with it)", warn="pull-requests: write" in s and "contents: write" not in s)
    # G2 template injection anywhere in run:/script:, incl. multi-line blocks
    for key in ("run", "script"):
        for ln, body in blocks(s, key):
            if UNTRUSTED.search(body):
                bad("G2", f, f"line {ln}: attacker-controllable ${{{{ }}}} expanded inside {key}: (pass it through env:)")
    # G3 every uses: pinned: actions + reusable workflows by SHA, docker:// and container images by digest
    for m in re.finditer(r"uses:\s*['\"]?([^\s'\"#]+)", s):
        ref = m.group(1)
        if ref.startswith("./"): continue
        if ref.startswith("docker://"):
            if "@sha256:" not in ref: bad("G3", f, f"{ref} not pinned by digest")
            continue
        name, _, ver = ref.partition("@")
        if not SHA.match(ver): bad("G3", f, f"{ref} not pinned by full commit SHA")
    for _, img in list(blocks(s, "image")) + [(0, x) for x in re.findall(r"container:\s*([^\s{]+:[^\s]+)", s)]:
        img = img.strip().strip("'\"")
        if img and "@sha256:" not in img and not img.startswith("${{"): bad("G3", f, f"image {img} not pinned by digest")
    js = jobs(s)
    for jid, jt in js.items():
        # G4 checkout leaves the token on disk unless persist-credentials: false
        for m in re.finditer(r"uses:\s*actions/checkout@\S+", jt):
            seg = jt[m.end():m.end() + 300]
            nxt = seg.find("- ")
            seg = seg if nxt < 0 else seg[:nxt]
            if "persist-credentials: false" not in seg:
                bad("G4", f, f"job {jid}: actions/checkout without persist-credentials: false")
        # G5 secrets only inside jobs with a protected environment (per job, not per file)
        sec = set(re.findall(r"secrets\.([A-Za-z0-9_]+)", jt)) - {"GITHUB_TOKEN"}
        if sec and not re.search(r"^\s+environment:", jt, re.M):
            bad("G5", f, f"job {jid} uses secrets {sorted(sec)} without environment:")
        # G6 no caches in release jobs (cache poisoning, ultralytics Dec 2024)
        if is_release and re.search(r"actions/cache@|actions/setup-\w+@[^\n]*\n(?:[^\n]*\n){0,4}\s+cache:|enable-cache:\s*true|cache:\s*['\"]?(pnpm|npm|pip|uv)", jt):
            bad("G6", f, f"job {jid}: cache restored in a release workflow (cache poisoning)")
        # G13 signing: OIDC, never a PFX/cert secret
        if re.search(r"CSC_LINK|WIN_CSC|_PFX|CERTIFICATE_PASSWORD|CSC_KEY_PASSWORD", jt):
            bad("G13", f, f"job {jid}: long-lived code-signing certificate secret; sign through a cloud HSM with OIDC")
    # G7 install / fetch discipline in run steps
    for ln, body in blocks(s, "run"):
        b = " ".join(body.split())
        if re.search(r"\buv sync\b(?![^;&|]*--locked)", b): bad("G7", f, f"line {ln}: `uv sync` without --locked (--frozen ignores a stale lock: proofs/uv_frozen.txt)")
        if re.search(r"\buv (run|pip install)\b(?![^;&|]*--(locked|frozen|no-sync))", b) and "uv run" in b and "--locked" not in b:
            bad("G7", f, f"line {ln}: `uv run` may re-lock; use `uv run --locked`", warn=True)
        if re.search(r"\bpip install\b(?![^;&|]*--require-hashes)", b): bad("G7", f, f"line {ln}: pip install without --require-hashes")
        if re.search(r"\b(npm|pnpm) (install|i)\b(?![^;&|]*(--frozen-lockfile|ci))", b): bad("G7", f, f"line {ln}: package install without --frozen-lockfile")
        if re.search(r"\bnpm install -g\b|\bnpx\s+(?!--no-install)|\bpnpm dlx\b|\buvx\s+(?!\S+@\d)", b): bad("G7", f, f"line {ln}: unpinned ad-hoc tool (npx/dlx/uvx/-g); pin it in the lockfile")
        if re.search(r"(curl|wget)[^|;&]*\|\s*(ba|z)?sh", b): bad("G7", f, f"line {ln}: curl | sh (download, verify sha256, then run)")

# ---------- repository files ----------
# G8 toolchain pins
pp = read("pyproject.toml") or ""
pkg = read("package.json")
if pp:
    if not (ROOT / ".python-version").exists() and "requires-python" not in pp: bad("G8", ROOT, "no .python-version / requires-python")
    if "required-version" not in pp: bad("G8", ROOT / "pyproject.toml", "[tool.uv] required-version not set (uv itself is unpinned)")
if pkg:
    try: pj = json.loads(pkg)
    except Exception: pj = {}
    pm = pj.get("packageManager", "")
    if not re.match(r"pnpm@\d+\.\d+\.\d+\+sha(256|512)\.", pm): bad("G8", ROOT / "package.json", "packageManager not pinned as pnpm@x.y.z+sha512.<hash>")
    if "node" not in pj.get("engines", {}) and not (ROOT / ".nvmrc").exists() and not (ROOT / ".node-version").exists():
        bad("G8", ROOT / "package.json", "Node version not pinned (.nvmrc or engines.node)")
# G9 resolver cooldown and index safety
uvcfg = (read("uv.toml") or "") + pp
if pp or read("uv.toml"):
    m = re.search(r'exclude-newer\s*=\s*"(\d+)\s*(day|days|week|weeks)"', uvcfg)
    if not m: bad("G9", ROOT / "pyproject.toml", 'no `exclude-newer = "7 days"` cooldown for uv')
    elif int(m.group(1)) * (7 if m.group(2).startswith("week") else 1) < 7: bad("G9", ROOT / "pyproject.toml", "uv cooldown under 7 days")
    for ix in re.findall(r"\[\[tool\.uv\.index\]\](.*?)(?=\n\[|\Z)", uvcfg, re.S):
        if "explicit = true" not in ix and "pypi.org" not in ix: bad("G9", ROOT / "pyproject.toml", "extra uv index without explicit = true (dependency confusion)")
    if re.search(r'index-strategy\s*=\s*"unsafe', uvcfg): bad("G9", ROOT / "pyproject.toml", "unsafe index-strategy")
ws = read("pnpm-workspace.yaml") or ""
if pkg or ws:
    m = re.search(r"minimumReleaseAge:\s*(\d+)", ws)
    if not m or int(m.group(1)) < 1440: bad("G9", ROOT / "pnpm-workspace.yaml", "minimumReleaseAge missing or under 1440 minutes")
    if re.search(r"dangerouslyAllowAllBuilds:\s*true|onlyBuiltDependencies:\s*\[\s*['\"]\*", ws): bad("G9", ROOT / "pnpm-workspace.yaml", "all dependency build scripts allowed")
npmrc = read(".npmrc") or ""
if re.search(r"^registry\s*=\s*(?!https://registry\.npmjs\.org)", npmrc, re.M): bad("G9", ROOT / ".npmrc", "non-default npm registry")
# G10 Dependabot / Renovate cooldown on every ecosystem incl. Actions
db = read(".github/dependabot.yml") or read(".github/dependabot.yaml")
ren = read("renovate.json") or read(".github/renovate.json")
if db:
    ecos = re.findall(r"package-ecosystem:\s*['\"]?([\w-]+)", db)
    for need in ("github-actions", "uv", "npm"):
        if (need == "uv" and not pp) or (need == "npm" and not pkg): continue
        if need not in ecos: bad("G10", ROOT / ".github/dependabot.yml", f"no {need} ecosystem")
    if db.count("cooldown:") < len(ecos): bad("G10", ROOT / ".github/dependabot.yml", "an ecosystem has no cooldown: block")
elif ren:
    if "minimumReleaseAge" not in ren: bad("G10", ROOT / "renovate.json", "no minimumReleaseAge")
elif wfs: bad("G10", ROOT, "no Dependabot or Renovate config")
# G11 CODEOWNERS covers the paths that can switch the gates off
PROTECTED = [".github/", ".claude/", "tools/gates/", "tools/gate-allow.txt", "Makefile", "pyproject.toml",
             "uv.lock", "pnpm-workspace.yaml", "pnpm-lock.yaml", "package.json", ".npmrc", "AGENTS.md", "CLAUDE.md", "desktop/build/"]
co = read(".github/CODEOWNERS") or read("CODEOWNERS")
if co is not None:
    pats = [l.split()[0] for l in co.splitlines() if l.strip() and not l.startswith("#") and len(l.split()) > 1]
    if "*" not in pats:
        for p in PROTECTED:
            if not any(p.rstrip("/").lstrip("/") in q.strip("/") or fnmatch.fnmatch(p, q.lstrip("/")) for q in pats):
                bad("G11", ROOT / ".github/CODEOWNERS", f"{p} has no owner")
elif wfs: bad("G11", ROOT, "no CODEOWNERS")
# G12 gate self-modification since --base
base = opt("--base")
if base:
    try:
        ch = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", f"{base}...HEAD"], capture_output=True, text=True, timeout=30).stdout.split()
    except Exception as e:
        ch = []; bad("G12", ROOT, f"git diff failed: {e}", warn=True)
    for c in ch:
        if any(c == p or c.startswith(p) for p in PROTECTED):
            bad("G12", ROOT / c, "changes a gate/CI/agent-config path: owner review, and the gate runs from the base ref", warn=True)
# G14 agent hooks call things that exist (stale hooks silently skip or block everything)
cs = read(".claude/settings.json")
if cs:
    mk = read("Makefile") or ""
    targets = set(re.findall(r"^([A-Za-z0-9_.-]+):", mk, re.M))
    for cmd in re.findall(r'"command"\s*:\s*"([^"]+)"', cs):
        for t in re.findall(r"\bmake\s+(?:-\S+\s+)*([A-Za-z0-9_.-]+)", cmd):
            if t not in targets: bad("G14", ROOT / ".claude/settings.json", f"hook calls missing make target {t}")
        for scr in re.findall(r"(?:node|python3?|bash|sh)\s+(?:-\S+\s+)*([\w./-]+\.(?:mjs|js|py|sh))", cmd):
            if not (ROOT / scr).exists(): bad("G14", ROOT / ".claude/settings.json", f"hook runs missing file {scr}")
        if re.search(r"\b(pnpm|npm)\b", cmd) and not pkg: bad("G14", ROOT / ".claude/settings.json", f"hook uses pnpm/npm but there is no package.json: `{cmd}`")
        if re.search(r"curl|wget|\|\s*sh", cmd): bad("G14", ROOT / ".claude/settings.json", "hook downloads/executes remote code")
# G15 licences (opt-in; needs installed deps)
DENY_LIC = re.compile(r"\b(A?GPL|SSPL|BUSL|Business Source|Commons Clause|Elastic License|CC-BY-NC|Polyform)", re.I)
DENY_PKG = {"pymupdf", "fitz", "hyperformula", "scikit-survival", "opentakeoff", "openconstructionerp", "bidwright"}
LGPL_OK = {"pyinstaller"}  # GPL with bootloader exception; record in LICENCES.md
if "--licences" in args:
    import importlib.metadata as md
    for d in md.distributions():
        n = (d.metadata.get("Name") or "").lower()
        lic = " ".join(filter(None, [d.metadata.get("License-Expression"), d.metadata.get("License")] +
                                [c for c in (d.metadata.get_all("Classifier") or []) if c.startswith("License")]))
        lic = " ".join(lic.split())
        if n in DENY_PKG: bad("G15", ROOT, f"python package {n} is on the deny list")
        elif n not in LGPL_OK and DENY_LIC.search(lic) and not re.search(r"\bLGPL\b|Lesser", lic):
            bad("G15", ROOT, f"python package {n}: {lic[:80]}")
    nm = ROOT / "node_modules" / ".pnpm"
    if nm.exists():
        for pj in nm.glob("*/node_modules/**/package.json"):
            if "/node_modules/" in str(pj.relative_to(nm)).split("/node_modules/", 1)[1]: continue
            try: j = json.loads(pj.read_text())
            except Exception: continue
            n, lic = str(j.get("name", "")).lower(), str(j.get("license", j.get("licenses", "")))
            if n in DENY_PKG: bad("G15", ROOT, f"npm package {n} is on the deny list")
            elif DENY_LIC.search(lic) and "LGPL" not in lic: bad("G15", ROOT, f"npm package {n}: {lic[:60]}")
# G16 release: SBOM of what ships, notices, signing, immutable feed
if release_wfs:
    rs = "\n".join(s for _, s in release_wfs)
    if not re.search(r"cyclonedx|syft|cdxgen", rs, re.I): bad("G16", release_wfs[0][0], "release builds no CycloneDX SBOM")
    if not re.search(r"syft\s+(scan\s+)?(dir:|file:|\S*(dist|release|win-unpacked))", rs): bad("G16", release_wfs[0][0], "SBOM is not taken from the packaged app (lockfiles miss PyInstaller/Postgres/Electron binaries)", warn=True)
    if not re.search(r"id-token:\s*write", rs): bad("G13", release_wfs[0][0], "release has no id-token: write (OIDC signing/cloud)")
    if not re.search(r"signtool verify|Get-AuthenticodeSignature|osslsigncode verify", rs, re.I): bad("G13", release_wfs[0][0], "signed binaries are not verified after signing (every .exe/.dll incl. sidecar and Postgres)")
    if re.search(r"cache", rs) and "G6" not in " ".join(findings): pass
# G17 live GitHub settings (opt-in, needs gh)
repo = opt("--github")
if repo:
    def gh(path):
        r = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
    wp = gh(f"repos/{repo}/actions/permissions/workflow")
    if wp is None: bad("G17", ROOT, "could not read workflow permissions (gh api)", warn=True)
    else:
        if wp.get("default_workflow_permissions") != "read": bad("G17", ROOT, "default GITHUB_TOKEN is write; set Read")
        if wp.get("can_approve_pull_request_reviews"): bad("G17", ROOT, "Actions may approve PRs; turn it off")
    ap = gh(f"repos/{repo}/actions/permissions")
    if ap and ap.get("allowed_actions") == "all": bad("G17", ROOT, "all actions allowed; use selected actions")
    if ap and ap.get("sha_pinning_required") is False: bad("G17", ROOT, "SHA pinning not required in Actions policy")
    rules = gh(f"repos/{repo}/rules/branches/main")
    if not rules: bad("G17", ROOT, "no ruleset/branch protection on main (private repos need GitHub Pro or above)")
    else:
        types = {r.get("type") for r in rules}
        for need in ("pull_request", "required_status_checks", "non_fast_forward", "deletion"):
            if need not in types: bad("G17", ROOT, f"main ruleset lacks {need}")
    meta = gh(f"repos/{repo}")
    if meta and meta.get("private") is False and not (meta.get("security_and_analysis") or {}).get("secret_scanning_push_protection", {}).get("status") == "enabled":
        bad("G17", ROOT, "push protection off", warn=True)
# zizmor (opt-in)
if "--zizmor" in args and wfs:
    r = subprocess.run(["zizmor", "--offline", "--format", "plain", "--min-severity", "medium", str(wfdir)], capture_output=True, text=True)
    for ln in r.stdout.splitlines():
        if re.match(r"^(error|warning)\[", ln): bad("G3z", wfdir, "zizmor " + ln)
    if r.returncode not in (0, 10, 11, 12, 13, 14) and not r.stdout: bad("G3z", wfdir, f"zizmor failed: {r.stderr[:120]}")
if not wfs: warns.append("G0   .github/workflows  no workflows yet (G1-G7, G13, G16 not exercised)")

out = findings + [("warn " + w) for w in warns]
print("\n".join(out) if out else "ci gate: pass")
print(f"-- {len(findings)} finding(s), {len(warns)} warning(s)")
sys.exit(1 if findings else (2 if warns else 0))
