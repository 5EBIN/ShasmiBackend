"""Write openapi.json from the app. `--check` fails when the committed file is stale."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from shasmi.api.app import create_app

OUT = Path(__file__).resolve().parent.parent / "openapi.json"


def render() -> str:
    """The spec as stable, sorted JSON."""
    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    """Write the spec, or with --check compare it to the committed file."""
    text = render()
    if "--check" in argv:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print("openapi.json is stale: run `python tools/export_openapi.py`", file=sys.stderr)
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
