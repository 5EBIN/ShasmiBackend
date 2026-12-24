# ops

Operations code for ShasmiBackend (track T8). Nothing here creates cloud resources or costs money; the
backup bucket, the nightly schedule and the alerts are set up with the first real data, after Sebin's yes.

| Path | What |
|---|---|
| `db/roles-bootstrap.sql` | Roles, memberships, role settings and extensions: step 0 of every restore. Kept equal to the migrations by `tests/ops/test_ops_roles_bootstrap.py` |
| `db/dbops.py backup` | Snapshot-consistent `pg_dump -Fc` with a manifest (SHA-256, alembic head, exact row counts); optional upload to S3 |
| `db/dbops.py restore` | Restore into a new, empty database: checksum, bootstrap, restore in one transaction, row counts, DB gates |
| `db/dbops.py drill` | The same into a throwaway local cluster, timed, appended to `docs/runbooks/drill-log.md` |

Runbooks: `docs/runbooks/`. Personal data map: `docs/data-map.yaml`.

Decided (design doc, Sprint 1): cloud on AWS me-central-1 for the UAE profile and Supabase otherwise, with
the RDS seam; nightly logical backups to S3 with Object Lock in a separate account from the first real
data; point-in-time recovery later. Connection strings come from the environment and must not carry
passwords (PGPASSWORD or a pgpass file instead).
