# Runbooks

One page per incident type. Each says when it applies, who acts, the steps, and how to check it worked.
Owner for every runbook until the team grows: Sebin Shaiju. Keep a timestamped incident note for every
use (what was seen, when, what was done), because the breach-notice runbook and any customer report need it.

| Runbook | Use when |
|---|---|
| [restore.md](restore.md) | Data lost or corrupted; restore drill; moving to a new cluster |
| [breach-notice.md](breach-notice.md) | Personal or customer data may have reached someone it shouldn't |
| [key-rotation.md](key-rotation.md) | Scheduled rotation, or a key or password may be exposed |
| [tenant-export-delete.md](tenant-export-delete.md) | A company leaves, asks for its data, or a person asks for erasure |
| [region-outage.md](region-outage.md) | AWS me-central-1 or the Supabase region is down |
| [audit-chain-break.md](audit-chain-break.md) | The audit chain verifier or gate R6 fails |
| [drill-log.md](drill-log.md) | Record of every restore drill |

Severity: **S1** customer data exposed or lost, or the service down for everyone; **S2** one company affected
or a key exposed; **S3** degraded, no data at risk. S1 and S2 start the incident note at once
(NIST SP 800-61 Rev. 3, https://csrc.nist.gov/pubs/sp/800/61/r3/final).
