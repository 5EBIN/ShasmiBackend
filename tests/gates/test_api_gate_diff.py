"""api_gate's breaking-change diff (C22): a removed operation fails against a baseline folder and against the
spec committed at a git ref; an added response field and changes to x-shasmi-stub operations don't count."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "tools" / "gates" / "api_gate.py"
_LOCAL = ROOT / ".venv" / "bin" / "oasdiff"
OASDIFF = str(_LOCAL) if _LOCAL.exists() else shutil.which("oasdiff")


def _op(props: dict[str, Any], stub: bool = False) -> dict[str, Any]:
    body = {"type": "object", "additionalProperties": False, "properties": props, "required": list(props)}
    op: dict[str, Any] = {
        "operationId": f"t_{len(props)}_{stub}",
        "responses": {"200": {"description": "ok", "content": {"application/json": {"schema": body}}}},
    }
    return op | ({"x-shasmi-stub": "S1"} if stub else {})


def _spec(paths: dict[str, Any]) -> dict[str, Any]:
    return {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}, "paths": paths}


OLD = _spec({
    "/v1/a": {"get": _op({"x": {"type": "string"}})},
    "/v1/b": {"get": _op({"x": {"type": "string"}})},
    "/v1/s": {"get": _op({"x": {"type": "string"}}, stub=True)},
})  # fmt: skip
NEW = _spec({"/v1/a": {"get": _op({"x": {"type": "string"}, "y": {"type": "string"}})}})


# A git hook exports GIT_DIR and GIT_INDEX_FILE; without scrubbing them, git here would act on this repo.
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _c22(cwd: Path, *args: str) -> list[str]:
    out = subprocess.run(
        [sys.executable, "-I", str(GATE), *args],
        check=False,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=ENV,
    )
    return sorted(line.split("\t")[1] for line in out.stdout.splitlines() if line.startswith("C22"))


@pytest.mark.parametrize("use_oasdiff", [False, True])
def test_removed_operation_breaks_added_field_and_stub_do_not(tmp_path: Path, use_oasdiff: bool) -> None:
    if use_oasdiff and OASDIFF is None:
        pytest.skip("oasdiff not installed (make oasdiff)")
    binary = OASDIFF if use_oasdiff else None
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "old.json").write_text(json.dumps(OLD))
    (tmp_path / "new.json").write_text(json.dumps(NEW))
    tool = ["--oasdiff", binary] if binary else ["--oasdiff", str(tmp_path / "missing")]
    assert _c22(tmp_path, "new.json", "--baseline", "base", *tool) == ["GET /v1/b"]


def test_baseline_ref_reads_the_committed_spec(tmp_path: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True, env=ENV)
    (tmp_path / "openapi.json").write_text(json.dumps(OLD))
    subprocess.run([*git, "add", "openapi.json"], check=True, env=ENV)
    subprocess.run([*git, "commit", "-qm", "base"], check=True, env=ENV)
    (tmp_path / "openapi.json").write_text(json.dumps(NEW))
    missing = ["--oasdiff", str(tmp_path / "missing")]
    assert _c22(tmp_path, "openapi.json", "--baseline-ref", "HEAD", *missing) == ["GET /v1/b"]
    assert _c22(tmp_path, "openapi.json", "--baseline-ref", "nope", *missing) == ["nope"]
