# Key rotation

Applies on schedule (default every 12 months for long-lived keys; at once when someone with access leaves) and at once
when a key may be exposed (then also breach-notice.md). No key or password is ever written to the repo,
a ticket or chat; they live in AWS Secrets Manager (cloud) or the OS keychain (desktop).

| Key | Where | Rotate by |
|---|---|---|
| Supabase JWT signing key | Supabase dashboard, JWT signing keys | Standby key, rotate, revoke the old one (below) |
| Database login passwords (API login role, worker, migrator) | Secrets Manager | New password, `ALTER ROLE ... PASSWORD`, roll the API, check `/readyz` |
| Supabase secret API keys | Supabase dashboard | Create new, deploy, delete old (https://supabase.com/docs/guides/security/rotate-leaked-api-keys) |
| AWS access for backups | IAM role (no long-lived keys); if a key exists, replace it with a role | IAM |
| Desktop device keys (Ed25519) | OS keychain, public half in `devices` | Revoke: set `devices.revoked_at`; the device signs in again and registers a new key |
| GitHub tokens and deploy keys | GitHub settings | Regenerate, update the secret, delete old |
| Windows code-signing certificate | Not bought yet (deferred) | Add a row when it exists |

## Supabase JWT signing keys
From https://supabase.com/docs/guides/auth/signing-keys (read 24 Dec 2026):
1. Create a standby key in the dashboard. Shasmi's API verifies tokens against the project's JWKS, never
   against a shared secret, so nothing else changes.
2. Wait for caches: JWKS is cached about 10 min at Supabase's edge and up to 10 more in client
   libraries, so up to 20 min. The API's own JWKS cache must stay under that.
3. Rotate: the standby key signs new tokens; unexpired tokens still verify, so nobody is signed out.
4. Revoke the old key after the access-token lifetime plus 15 minutes (1 h 15 min for 1 h tokens). In
   an incident revoke at once: everyone signs in again, which is the point.
5. Key state changes are throttled for about 5 minutes; plan the steps around it.

## Database passwords (zero downtime)
1. `ALTER ROLE <login role> PASSWORD '<new>'` as the owner, from a session that reads the value from
   Secrets Manager. Existing connections stay up; new ones need the new password.
2. Update the secret, restart the API tasks one by one, check `/readyz` on each.
3. After a restore, `dbops.py restore --login-role` sets the passwords again (pg_dump carries none).

## Check
Old key or password refused (try it once), `/readyz` green, the rotation noted with date in the incident
or maintenance note.
