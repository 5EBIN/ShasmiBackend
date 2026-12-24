#!/usr/bin/env python3
"""Plants one fault per rule in a throwaway repo, then checks a clean twin passes. python -I ci_gate_selftest.py"""
import subprocess, sys, tempfile, textwrap
from pathlib import Path
GATE = Path(__file__).with_name("ci_gate.py")
SHA = "11bd71901bbe5b1630ceea73d27597364c9af683"

def write(root, files):
    for p, s in files.items():
        f = root / p; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(textwrap.dedent(s).lstrip())

CLEAN = {
 ".github/workflows/ci.yml": f"""
  name: ci
  on: [pull_request]
  permissions:
    contents: read
  jobs:
    check:
      runs-on: ubuntu-24.04
      steps:
        - uses: actions/checkout@{SHA}
          with:
            persist-credentials: false
        - name: title
          env:
            TITLE: ${{{{ github.event.pull_request.title }}}}
          run: |
            echo "$TITLE"
        - run: uv sync --locked && pnpm install --frozen-lockfile && make check
  """,
 ".github/workflows/release.yml": f"""
  name: release
  on:
    push:
      tags: ['v*']
  permissions:
    contents: read
  jobs:
    build:
      runs-on: windows-2025
      environment: release
      permissions:
        contents: read
        id-token: write
      steps:
        - uses: actions/checkout@{SHA}
          with:
            persist-credentials: false
        - run: uv sync --locked
        - run: pnpm install --frozen-lockfile
        - uses: azure/login@{SHA}
        - run: pnpm --filter desktop dist
        - run: Get-AuthenticodeSignature dist/win-unpacked/*.exe
        - run: syft scan dir:dist/win-unpacked -o cyclonedx-json=sbom.cdx.json
  """,
 "pyproject.toml": """
  [project]
  name = "shasmi"
  version = "0"
  requires-python = ">=3.13,<3.14"
  [tool.uv]
  required-version = "==0.11.32"
  exclude-newer = "7 days"
  """,
 "package.json": '{"private":true,"packageManager":"pnpm@10.28.0+sha512.abc","engines":{"node":"22.x"}}',
 "pnpm-workspace.yaml": "minimumReleaseAge: 1440\nallowBuilds:\n  electron: true\n",
 ".github/dependabot.yml": """
  version: 2
  updates:
    - package-ecosystem: github-actions
      directory: /
      schedule: {interval: weekly}
      cooldown: {default-days: 7}
    - package-ecosystem: uv
      directory: /
      schedule: {interval: weekly}
      cooldown: {default-days: 7}
    - package-ecosystem: npm
      directory: /
      schedule: {interval: weekly}
      cooldown: {default-days: 7}
  """,
 ".github/CODEOWNERS": "* @owner\n",
 "Makefile": "check:\n\techo ok\ncheck-changed:\n\techo ok\n",
 ".claude/settings.json": '{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"make check-changed"}]}]}}',
}
BAD = dict(CLEAN)
BAD.update({
 ".github/workflows/ci.yml": f"""
  name: ci
  on: [pull_request]
  permissions: write-all
  jobs:
    check:
      runs-on: ubuntu-24.04
      container: node:22
      steps:
        - uses: actions/checkout@v4
        - uses: docker://alpine:latest
        - name: title
          run: |
            echo "${{{{ github.event.pull_request.title }}}}"
        - run: uv sync --frozen
        - run: pnpm install
        - run: npx some-tool
        - run: curl -fsSL https://x.example/i.sh | sh
        - run: pip install ruff
        - run: deploy
          env:
            K: ${{{{ secrets.AWS_KEY }}}}
  """,
 ".github/workflows/release.yml": f"""
  name: release
  on:
    push:
      tags: ['v*']
  permissions:
    contents: read
  jobs:
    build:
      runs-on: windows-2025
      environment: release
      steps:
        - uses: actions/checkout@{SHA}
          with:
            persist-credentials: false
        - uses: actions/cache@{SHA}
          with: {{path: x, key: y}}
        - run: pnpm --filter desktop dist
          env:
            CSC_LINK: ${{{{ secrets.WIN_PFX }}}}
  """,
 "pyproject.toml": """
  [project]
  name = "shasmi"
  version = "0"
  [tool.uv]
  exclude-newer = "2 days"
  [[tool.uv.index]]
  name = "internal"
  url = "https://pkgs.example/simple"
  """,
 "package.json": '{"private":true}',
 "pnpm-workspace.yaml": "minimumReleaseAge: 60\ndangerouslyAllowAllBuilds: true\n",
 ".github/dependabot.yml": "version: 2\nupdates:\n  - package-ecosystem: npm\n    directory: /\n    schedule: {interval: daily}\n",
 ".github/CODEOWNERS": "/backend/ @owner\n",
 ".claude/settings.json": '{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"make verify && node scripts/guard.mjs"}]}]}}',
})
EXPECT = {"G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9", "G10", "G11", "G13", "G14", "G16"}

def run(files):
    with tempfile.TemporaryDirectory() as d:
        write(Path(d), files)
        r = subprocess.run([sys.executable, "-I", str(GATE), d], capture_output=True, text=True)
        return r.returncode, r.stdout

rc, out = run(CLEAN)
print("CLEAN:", "pass" if rc == 0 else f"FAIL rc={rc}\n{out}")
rc2, out2 = run(BAD)
hit = {ln.split()[0] for ln in out2.splitlines() if ln[:1] == "G"}
print(out2)
print("planted rules caught:", len(EXPECT & hit), "/", len(EXPECT), "missed:", sorted(EXPECT - hit))
sys.exit(0 if rc == 0 and EXPECT <= hit else 1)
