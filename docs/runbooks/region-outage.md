# Region outage

Applies when AWS me-central-1 (UAE profile) or the Supabase region the cloud runs in (Mumbai, nearest to the
UAE) is down or degraded. Check first that it is the provider, not Shasmi: AWS Health Dashboard and
https://status.supabase.com.

## While it lasts
1. Post a status note to customers: what is down, that desktop users can keep working offline.
2. Desktop-lite keeps working on local data within each device's offline grace (`devices.grace_until`);
   commands queue and upload when the cloud is back (ADR 0004). Offline approvals of IPC, award, tender
   price and estimate lock stay provisional until the cloud confirms them.
3. Do not restore into another region on your own: the data's region is part of what customers were told.
   Moving region is Sebin's decision and needs customer agreement (open decision; no second region is
   set up today).
4. If the outage runs past what customers can wait for and they agree to another region: follow
   restore.md into a new cluster there from the newest off-site backup (the backup bucket is in its own
   account, so the backups can be reached when the app account can't).

## After
1. When the region is back, check `/readyz`, then watch desktop queues drain (sync receipts, no rejected
   commands beyond expected conflicts).
2. If any data was written in a temporary region, plan the move back with the same restore path.
3. Write the incident note: start, end, what customers saw, data lost (RPO used).
