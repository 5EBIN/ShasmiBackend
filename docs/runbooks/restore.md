# Restore

Applies to: lost or corrupted data, the restore drill, moving to a new cluster. Profiles: CLOUD (Supabase,
with the RDS seam) and the UAE profile on AWS me-central-1.

## Targets and measured numbers
- **RPO target:** 24 h while backups are nightly logical dumps (ADR 0002 and the Sprint 1 decision: nightly
  copies to S3 with Object Lock from the first real data; point-in-time recovery later, which would bring
  RPO to about 2 min on Supabase PITR). Worst case today = time since the last good nightly backup.
- **RTO target:** not set yet; decide with the first beta customers (ops checklist OP13).
- **Measured (drill, 24 Dec 2026, local Postgres 16, scratch data 2,216 rows):** restore 0.8 s,
  restore plus every check 1.4 s. Real data will be slower: re-measure on the first drill with real
  volumes and update this line (drill-log.md keeps every run).

## Rules
1. **Never restore in place.** Restore into a new database, cluster or Supabase project, check it, then
   switch the app's connection. `dbops.py restore` refuses a target that already has the `shasmi` schema.
   Supabase's own dashboard restore replaces the whole project and takes it offline, so it is the last
   resort, not the default (https://supabase.com/docs/guides/platform/backups).
2. **Roles first.** pg_dump carries no roles, memberships or role settings. Without
   `ops/db/roles-bootstrap.sql` a restore ends with every row present, no tenant policies and no app
   grants (ops audit probe p3; PostgreSQL pg_dumpall docs,
   https://www.postgresql.org/docs/16/app-pg-dumpall.html). `dbops.py restore` runs it first.
3. **Check before switching.** Row counts must equal the backup's manifest, `tools/gates/db-gate.sql`
   (G01–G22) and `ops_gate.py db` (R1–R8) must pass. Anyone tempted to "fix permissions" as
   `postgres` instead is reading every company's data.

## Steps
1. Open an incident note. Stop writes if data is being damaged (scale the API to 0 or switch it to
   read-only); desktop users keep working offline within their grace period.
2. Pick the backup: newest `shasmi-<UTC stamp>.dump` and its `.dump.json` manifest from the backup bucket
   whose stamp is before the damage. Download both.
3. Create the target: a new empty database (RDS or self-hosted Postgres 16 with pgvector) or a new
   Supabase project in the same region.
4. Put the target's superuser DSN in `SHASMI_RESTORE_DSN` (no password in it; use PGPASSWORD or a pgpass
   file) and the app login password from Secrets Manager in an env var, then run:
   ```
   python3 ops/db/dbops.py restore --dump shasmi-<stamp>.dump --login-role <login role>:<ENV VAR>
   ```
   `<login role>` is the API's login role (a member of `shasmi_app`; its name is fixed when the deploy is
   built) and `<ENV VAR>` holds its password.
   It checks the dump's SHA-256, runs the roles bootstrap, restores in one transaction, compares row
   counts and runs the gates. Any output other than `restore verified` means do not switch.
5. Point the API at the new DSN, run `/readyz`, then let writes back in.
6. Record the restore in drill-log.md (same columns) and note the data lost between the backup stamp
   and the damage; tell the affected companies.

## Drill
Before beta and then at least every 35 days (ops checklist SLO "drill age"):
```
python3 ops/db/dbops.py drill --dump shasmi-<stamp>.dump --source "<where the dump came from>" \
  --log docs/runbooks/drill-log.md
```
It makes a throwaway local cluster, restores, checks and appends a row. Run it as a non-root user
(initdb refuses root). Use the newest real nightly dump once there is one.

## Taking a backup by hand
```
SHASMI_BACKUP_DSN="host=... user=postgres dbname=postgres" python3 ops/db/dbops.py backup --out ./backups \
  [--s3 s3://<backup-bucket>/nightly]
```
One exported snapshot is shared by the row counts and `pg_dump --snapshot`, so the manifest matches the
dump exactly (https://www.postgresql.org/docs/16/app-pgdump.html). Nothing schedules this yet: the nightly
job, the bucket (separate AWS account, me-central-1, Object Lock) and the backup-age alert come with the
first real data, because they cost money and need Sebin's yes.
