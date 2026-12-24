"""Waivers in tools/gate-allow.txt need a '# reason', and '*' stays inside one folder ('**' crosses)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

GATES = Path(__file__).resolve().parents[2] / "tools" / "gates"


def _run(*args: str) -> str:
    return subprocess.run([sys.executable, "-I", *args], capture_output=True, text=True, check=False).stdout


def _tree(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body)


def test_backend_gate(tmp_path: Path) -> None:
    bad = "from fastapi import FastAPI\nimport pydantic\ndef f(e):\n    return e.errors()\n"
    _tree(
        tmp_path,
        {
            "tools/gate-allow.txt": "BK7 src/a/*  # reason\nBK7 src/b/x.py\n",
            "src/a/x.py": bad,
            "src/a/deep/y.py": bad,
            "src/b/x.py": bad,
        },
    )
    out = _run(str(GATES / "backend_gate.py"), str(tmp_path), "--src", "src")
    assert "WAIVER  tools/gate-allow.txt:2" in out
    assert "src/a/deep/y.py" in out and "src/b/x.py" in out
    assert "src/a/x.py:" not in out


def test_ops_gate(tmp_path: Path) -> None:
    _tree(tmp_path, {"tools/gate-allow.txt": "OP07 docs/*  # reason\nOP07 docs/runbooks/restore.md\n"})
    out = _run(str(GATES / "ops_gate.py"), "static", str(tmp_path))
    assert "WAIVER  tools/gate-allow.txt:2" in out
    # docs/* doesn't reach docs/runbooks/, and the reasonless line for restore.md was not applied
    assert "OP07  docs/runbooks/restore.md" in out


def test_api_gate(tmp_path: Path) -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "t", "version": "1"},
        "paths": {
            "/v1/a/{x}": {"get": {"operationId": "a_get", "responses": {"200": {"description": "ok"}}}},
            "/v1/a/{x}/b": {"get": {"operationId": "b_get", "responses": {"200": {"description": "ok"}}}},
        },
    }
    (tmp_path / "spec.json").write_text(json.dumps(spec))
    (tmp_path / "allow.txt").write_text("C3 GET /v1/a/*  # reason\nC10 GET /v1/a/*\n")
    out = _run(
        str(GATES / "api_gate.py"), str(tmp_path / "spec.json"), "--allow", str(tmp_path / "allow.txt")
    )
    assert "WAIVER" in out and "allow.txt:2" in out
    assert "C3\tGET /v1/a/{x}/b" in out  # '*' doesn't cross '/'
    assert "C3\tGET /v1/a/{x}\t" not in out
    assert "C10\tGET /v1/a/{x}\t" in out  # the reasonless line was not applied


def test_auth_and_rbac_gates_need_a_reason(tmp_path: Path) -> None:
    route = (
        "from fastapi import APIRouter\nrouter = APIRouter()\n@router.get('/v1/x')\ndef x():\n    return 1\n"
    )
    _tree(tmp_path, {"tools/gate-allow.txt": "RB-01 shasmi/r.py reason without hash\n", "shasmi/r.py": route})
    assert "RB-01" in _run(str(GATES / "rbac_gate.py"), "static", str(tmp_path))
    (tmp_path / "tools/gate-allow.txt").write_text("RB-01 shasmi/r.py  # proved by test_x\n")
    assert "RB-01" not in _run(str(GATES / "rbac_gate.py"), "static", str(tmp_path))


def test_stack_and_ci_selftests() -> None:
    assert "PASS" in _run(str(GATES / "stack_gate.py"), "--selftest")
    assert "PASS" in _run(str(GATES / "ci_gate.py"), "--selftest")
