#!/usr/bin/env python3
"""Waivers marked TEMPORARY must carry an expiry date, and fail once it has passed.

In tools/gate-allow.txt a temporary waiver's reason reads "TEMPORARY expires YYYY-MM-DD ...".
Exit 1 when a TEMPORARY waiver has no date or its date is before today (UTC); warn 7 days ahead.

Usage:  python3 -I allow_expiry.py <repo_root> [--today YYYY-MM-DD]   |   --selftest
"""

import datetime as dt
import re
import sys
from pathlib import Path

DATE = re.compile(r"expires (\d{4}-\d{2}-\d{2})")


def check(text: str, today: dt.date) -> tuple[list[str], list[str]]:
    """Return (failures, warnings) for the allow-list text."""
    fails, warns = [], []
    for n, line in enumerate(text.splitlines(), 1):
        if "#" not in line or "TEMPORARY" not in line.split("#", 1)[1] or not line.split("#")[0].strip():
            continue
        m = DATE.search(line)
        if not m:
            fails.append(f"line {n}: TEMPORARY waiver without 'expires YYYY-MM-DD': {line.strip()}")
            continue
        when = dt.date.fromisoformat(m.group(1))
        if when < today:
            fails.append(f"line {n}: waiver expired {when}: {line.strip()}")
        elif (when - today).days <= 7:
            warns.append(f"line {n}: waiver expires {when}: {line.strip()}")
    return fails, warns


def main(argv: list[str]) -> int:
    if argv[:1] == ["--selftest"]:
        today = dt.date(2027, 1, 10)
        text = ("A1 x  # permanent reason\nB1 y  # TEMPORARY no date\nC1 z  # TEMPORARY expires 2027-01-09\n"
                "D1 w  # TEMPORARY expires 2027-01-12\nE1 v  # TEMPORARY expires 2027-03-01\n")
        f, w = check(text, today)
        ok = len(f) == 2 and "line 2" in f[0] and "line 3" in f[1] and len(w) == 1 and "line 4" in w[0]
        print("allow_expiry selftest", "PASS" if ok else f"FAIL {f} {w}")
        return 0 if ok else 1
    if not argv:
        print(__doc__)
        return 64
    today = dt.date.fromisoformat(argv[argv.index("--today") + 1]) if "--today" in argv else dt.datetime.now(dt.UTC).date()
    path = Path(argv[0]) / "tools" / "gate-allow.txt"
    fails, warns = check(path.read_text(encoding="utf-8") if path.exists() else "", today)
    for w in warns:
        print("WARN", w)
    for f in fails:
        print("FAIL", f)
    print(f"allow_expiry: {len(fails)} failure(s), {len(warns)} warning(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
