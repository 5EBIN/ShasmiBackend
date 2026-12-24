"""ops/db/dbops.py: the parts that need no database. The full path is proven by the restore drill."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("dbops", ROOT / "ops" / "db" / "dbops.py")
assert _spec and _spec.loader
dbops = importlib.util.module_from_spec(_spec)
sys.modules["dbops"] = dbops
_spec.loader.exec_module(dbops)


@pytest.mark.parametrize(
    "dsn",
    ["host=db user=x password=hunter2", "postgresql://u:secret@db/shasmi", "PASSWORD = x host=db"],
)
def test_dsn_with_password_refused(monkeypatch: pytest.MonkeyPatch, dsn: str) -> None:
    monkeypatch.setenv("SHASMI_BACKUP_DSN", dsn)
    with pytest.raises(dbops.OpsError, match="embeds a password"):
        dbops.dsn_from_env("SHASMI_BACKUP_DSN")


def test_dsn_without_password_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHASMI_BACKUP_DSN", "postgresql://u@db/shasmi")
    assert dbops.dsn_from_env("SHASMI_BACKUP_DSN") == "postgresql://u@db/shasmi"
    monkeypatch.delenv("SHASMI_BACKUP_DSN")
    with pytest.raises(dbops.OpsError, match="not set"):
        dbops.dsn_from_env("SHASMI_BACKUP_DSN")


def test_count_diff_names_missing_and_changed_tables() -> None:
    want = {"shasmi.orgs": 2, "shasmi.users": 5}
    assert dbops.count_diff(want, dict(want)) == []
    got = {"shasmi.orgs": 2, "shasmi.users": 4, "shasmi.extra": 0}
    assert dbops.count_diff(want, got) == [
        "shasmi.extra: backup None restored 0",
        "shasmi.users: backup 5 restored 4",
    ]


def test_gate_output_rows_are_violations() -> None:
    out = "G01 table without RLS\nG02 policy gap\nprojects\nG03 x\n\n"
    assert dbops.gate_violations(out) == ["G02 projects"]
    assert dbops.gate_violations("G01 a\nG02 b\n") == []


def _manifest(tmp: Path, body: bytes) -> Path:
    dump = tmp / "shasmi-x.dump"
    dump.write_bytes(body)
    m = dbops.Manifest(dump.name, dbops.sha256_of(dump), len(body), "x", "0002", "16", {"shasmi.orgs": 1})
    dump.with_suffix(".dump.json").write_text(m.to_json(), encoding="utf-8")
    return dump


def test_manifest_round_trip(tmp_path: Path) -> None:
    dump = _manifest(tmp_path, b"abc")
    m = dbops.Manifest.load(dump.with_suffix(".dump.json"))
    assert m.sha256 == dbops.sha256_of(dump) and m.counts == {"shasmi.orgs": 1}


def test_restore_refuses_a_changed_dump_before_touching_the_target(tmp_path: Path) -> None:
    dump = _manifest(tmp_path, b"abc")
    dump.write_bytes(b"abd")
    with pytest.raises(dbops.OpsError, match="SHA-256"):
        dbops.restore(dump, "host=/nonexistent dbname=never", [])


def test_drill_log_row_has_every_column() -> None:
    m = dbops.Manifest("d.dump", "f" * 64, 1, "x", "0002", "16", {"a": 2, "b": 3})
    row = dbops.drill_log_row(m, "scratch", 0.84, 1.36, "pass")
    assert row.count("|") == 9 and "0.8 s" in row and "1.4 s" in row and "| 5 |" in row
