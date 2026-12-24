# Breach notice

Applies when personal data or a company's tender data may have been read, changed, lost or sent by someone
not allowed to. Doubt counts: start this runbook, then stand it down if the assessment clears it.
Not legal advice; confirm each notice with counsel before sending.

## Who Shasmi is for each kind of data (docs/data-map.yaml)
- **Processor** for what customers put in: tenders, rates, BOQs, quotes, subcontractor contacts. The
  customer company decides and notifies its own regulators and people; Shasmi tells the customer.
- **Controller** for its own account data: users' email and name, sign-in and session records, audit IPs.
  Shasmi notifies regulators and the people affected.

## Clocks start when Shasmi becomes aware
| Who | When | Source |
|---|---|---|
| Affected customer companies | Within the window in their contract or DPA (not written yet; set it before beta) | contract |
| India, Data Protection Board (initial notice) | Without delay | DPDP Rules 2025, Rule 7 (https://www.dpdpa.com/dpdparules/rule7.html), in force from 13 May 2027 |
| India, Data Protection Board (detailed report) | Within 72 hours of becoming aware (Board may extend on written request) | Rule 7 |
| India, each affected person | Without delay, through their account or registered contact | Rule 7 |
| UAE Data Office | On becoming aware; the exact period waits on the PDPL Executive Regulations | Federal Decree-Law 45/2021 (PDPL) Art. 9; https://atblegal.com/blog/india-uae-breach-notification-comparison/ |
| Customers in DIFC or ADGM | Their free-zone data protection law applies instead of the PDPL; check with counsel | counsel |

## Steps
1. **Contain** (first hour): revoke the exposed key or session (key-rotation.md), disable the account or
   device (`devices.revoked_at`), block the route. Keep evidence: do not delete logs or audit rows.
2. **Assess** (same day): which companies, which people, which columns (data-map.yaml), from when to
   when, read or changed. Audit events and access logs give ids; join to users only inside the incident.
3. **Decide** who must be told, using the table. If in doubt about personal data of Indian residents,
   send the Board's initial notice: "without delay" leaves no room to wait for certainty.
4. **Notify.** Board initial notice: what happened, extent, timing, location, likely impact. People:
   what happened, likely consequences, what Shasmi has done, what they can do, a contact. Customers:
   the same facts for their data, so they can meet their own duties.
5. **72-hour report** to the Board: updated facts, cause, mitigation, who caused it if known, steps to
   stop it recurring, the notices sent.
6. **Close:** fix, add a gate or test that would have caught it, write the post-incident review into
   the incident note.
