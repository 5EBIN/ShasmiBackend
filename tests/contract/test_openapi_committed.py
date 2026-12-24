"""The committed openapi.json is the contract the frontend generates its client from."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_openapi_json_is_current() -> None:
    spec = importlib.util.spec_from_file_location("export_openapi", ROOT / "tools" / "export_openapi.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (ROOT / "openapi.json").read_text(encoding="utf-8") == module.render(), (
        "openapi.json is stale: run `python tools/export_openapi.py`"
    )
