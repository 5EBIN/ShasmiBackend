# Tenant export and delete

Applies when a company leaves, asks for a copy of its data, or a person asks for their data to be erased.
One path for export, deletion and desktop sync: the `.shasmi` exporter (design doc, Backups and restore).

## Status in Sprint 1
The signed `.shasmi` exporter, the org delete script and the purge jobs are not built yet; until they are,
every step below that names them is done by hand by Sebin with two people checking the counts. Update this
page when each lands.

## Company export
1. Confirm the request comes from an owner or admin of that company (in-app, signed in), not an email.
2. Export the company to a signed `.shasmi` file; record its SHA-256 and the per-table counts.
3. Send through a time-limited signed link to the requesting admin; log the export (audit event).

## Company offboarding (delete)
1. Export first (above) and give the company 30 days' grace; the org stays read-only meanwhile.
2. After 30 days: delete the company's rows from every org table in one transaction as the owner role,
   with counts before and after; sign-in memberships end the same moment.
3. Backups: deleted data stays in backups until they age out. The planned backup retention is 35 days
   (Object Lock retention, set when the bucket is created), so the data is gone everywhere 35 days after
   deletion; the DPA must say so (ops audit gap 7).
4. Silo customers with their own KMS key: schedule the key for deletion (crypto-shred) after step 3.

## A person asks for erasure
- **Account data (Shasmi is controller):** pseudonymise the user: replace `users.email` and `users.name`,
  set `users.pseudonymised_at`; delete their Supabase Auth user through the Admin API; end their
  sessions. Audit rows keep the user id only, so the chain still verifies (ADR: no PII in the hash).
- **Data inside a company's work (Shasmi is processor):** pass the request to that company; act on its
  instruction (e.g. erase a subcontractor contact in `vendors.contact`).
- **IPs in audit rows:** nulled after 400 days by the purge job; on request, null that person's earlier.

## Check
Counts after delete are zero for that org; the user's email no longer appears in `users` or Supabase
Auth; the request, dates and counts are kept in the request log (not the person's data itself).
