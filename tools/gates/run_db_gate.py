#!/usr/bin/env python3
"""Run db-gate.sql and FAIL when any check returns rows. Stdlib only; run with `python3 -I`.

db-gate.sql prints one label line per check ("G01 ...") followed by the offending rows, if any.
psql exits 0 either way, so this wrapper turns any non-label output line into exit 1.

Usage:
  python3 -I run_db_gate.py "<libpq conninfo or URL>" [--schema shasmi] [--role shasmi_app]
  python3 -I run_db_gate.py --selftest
"""

import re
import subprocess
import sys
from pathlib import Path

LABEL = re.compile(r"^G\d{2} ")
SQL = Path(__file__).with_name("db-gate.sql")


def findings(output: str) -> list[str]:
    """Lines that are not check labels: each one is a row a check returned."""
    return [ln for ln in output.splitlines() if ln.strip() and not LABEL.match(ln)]


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-") and argv[0] != "--selftest":
        print(__doc__)
        return 64
    if argv[0] == "--selftest":
        clean = "G01 table without RLS\nG02 RLS table with no policy\n"
        dirty = clean + "shasmi|projects\n"
        ok = findings(clean) == [] and findings(dirty) == ["shasmi|projects"]
        print("run_db_gate selftest", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    opt = lambda k, d: argv[argv.index(k) + 1] if k in argv else d  # noqa: E731
    cmd = ["psql", argv[0], "-qAt", "-v", "ON_ERROR_STOP=1", "-v", f"app_schema={opt('--schema', 'shasmi')}",
           "-v", f"app_role={opt('--role', 'shasmi_app')}", "-f", str(SQL)]
    run = subprocess.run(cmd, capture_output=True, text=True, check=False)
    sys.stdout.write(run.stdout)
    if run.returncode != 0:
        sys.stderr.write(run.stderr)
        print("db gate: could not run", file=sys.stderr)
        return 2
    rows = findings(run.stdout)
    labels = sum(1 for ln in run.stdout.splitlines() if LABEL.match(ln))
    print(f"db gate: {labels} checks, {len(rows)} offending row(s)")
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
