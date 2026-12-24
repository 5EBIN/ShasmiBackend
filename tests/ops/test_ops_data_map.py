"""docs/data-map.yaml covers every personal-data column in the migrations, and names only real columns."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NOT_COLUMNS = ("UNIQUE", "PRIMARY", "CHECK", "FOREIGN", "CONSTRAINT")
KEYS = ("subjects", "purpose", "role", "retention", "erasure")
# Same name pattern the ops gate (OP11) uses to spot personal data.
PII_NAME = re.compile(
    r"(email|phone|mobile|contact|full_name|display_name|address|passport|emirates_id)", re.I
)


def _schema() -> tuple[set[str], set[str]]:
    cols: set[str] = set()
    pii: set[str] = set()
    for f in sorted((ROOT / "migrations" / "sql").glob("*.sql")):
        table = None
        for ln in f.read_text(encoding="utf-8").splitlines():
            t = re.match(r"CREATE TABLE (?:IF NOT EXISTS )?((?:shasmi_priv\.)?(?:shasmi\.)?\w+)", ln)
            if t:
                table = t.group(1).removeprefix("shasmi.")
                continue
            if ln.startswith(");"):
                table = None
            c = re.match(r"^\s+(\w+)\s+[A-Z]", ln)
            if table and c and c.group(1).upper() not in NOT_COLUMNS:
                cols.add(f"{table}.{c.group(1)}")
                if PII_NAME.search(c.group(1)) or c.group(1) == "ip":
                    pii.add(f"{table}.{c.group(1)}")
            m = re.match(r"COMMENT ON COLUMN (?:shasmi\.)?([\w.]+)\s+IS\s+'pii:", ln)
            if m:
                pii.add(m.group(1))
    return cols, pii


def _entries() -> dict[str, str]:
    text = (ROOT / "docs" / "data-map.yaml").read_text(encoding="utf-8")
    blocks = re.split(r"\n  - column: ", text.split("\nstores:", 1)[0])[1:]
    return {b.split("\n", 1)[0].strip(): b for b in blocks}


def test_every_pii_column_has_an_entry() -> None:
    _, pii = _schema()
    assert {"users.email", "audit_events.ip", "vendors.contact", "invitations.email"} <= pii
    assert sorted(pii - set(_entries())) == []


def test_entries_name_real_columns_and_say_everything() -> None:
    cols, _ = _schema()
    for col, block in _entries().items():
        assert col in cols, f"{col} is not a column in migrations/sql"
        for k in KEYS:
            assert re.search(rf"^\s+{k}: \S", block, re.M), f"{col} has no {k}"
        assert re.search(r"role: (controller|processor)", block), f"{col}: role is controller or processor"
