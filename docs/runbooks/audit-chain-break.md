# Audit chain break

Applies when the audit verifier or `ops_gate.py db` R6 reports a broken link: a row whose `prev_hash` has
no parent, more than one chain start for an org, or a row whose hash no longer matches its fields.
A break means a row was changed, removed or inserted outside the app, or a bug in hashing. Treat it as
possible tampering until shown otherwise.

## Steps
1. **Freeze, don't fix.** Never recompute hashes to make the chain whole again: that destroys the evidence
   and is the attack it exists to show. Take a backup now (`dbops.py backup`) and keep it out of the
   normal expiry (copy it under a legal-hold prefix).
2. **Find the first bad link** for the org: walk the chain from its start with the typed verifier (UTC
   ISO-8601 timestamps with microseconds, decimals as strings, keys re-canonicalised; never Postgres
   `::text`, which follows the session TimeZone and jsonb key order: ops audit probe p2).
3. **Rule out the verifier:** if every org breaks at the same deploy, it is a canonicalisation bug; fix the
   verifier, not the rows, and re-run.
4. **Compare with history:** restore the newest backup from before the break (restore.md, new cluster)
   and diff that org's audit rows and the rows they describe. Signed daily checkpoints of chain heads
   come in Sprint 2 and will give a trusted point to compare against.
5. **Decide:** a change made outside the app to customer data is an incident: breach-notice.md, and
   rotate database passwords (key-rotation.md).
6. **Record** the break, the cause and the evidence in the incident note; the chain continues from the
   current head with an audit event that names the break.
