# Restore drill log

Every drill and every real restore adds one row (`dbops.py drill --log` writes it). Gate result covers
row counts against the manifest, db-gate.sql G01–G22 and ops_gate.py R1–R8.

| Date | Backup | Source | Alembic head | Rows | Restore | Total | Gates |
|---|---|---|---|---|---|---|---|
| 2026-12-24 | shasmi-20261224T230447Z.dump (sha256 154252a8e514) | local PG16, schema 0002, 200 orgs + 2000 users | 0002 | 2216 | 0.8 s | 1.4 s | pass (row counts, G01-G22, R1-R8) |

Negative check, same day: the same dump restored with a bootstrap missing the `shasmi_app` timeouts was
caught (G19 and R2, drill exit 1), so the checks are not vacuous.
