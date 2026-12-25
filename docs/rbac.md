# Roles, grants and the admin area

The full model is the RBAC design (scopes Org > Branch > Project > Package/Bill, roles as permission
sets, grants with a time window, context rules, separation of duties). This page records how the admin
area applies it, and Sebin's decisions of 25 Dec 2026.

## Who manages what
| Level | Where it lives | What it may do |
|---|---|---|
| Owner (super admin) | `org_memberships.org_role = OWNER` | Every admin key, support access, billing. Gives any role, approval keys included, never to themselves. Only an Owner makes or changes an Owner; the company always keeps one active Owner. |
| Admin | `org_role = ADMIN` | Members, roles, branches, access rules, devices, SSO, change log. Gives any role except approval keys they don't hold; can't touch Owners. |
| Billing | `org_role = BILLING` | Plan and billing only. |
| Branch or project manager | a role with `project.members.manage` on a project (or a branch above it) | Gives roles on that project only, and only roles whose keys they hold there. |
| Shasmi support | `support_access_grants` | Only when an Owner grants READ or READ_WRITE for up to 72 hours; never CRITICAL keys. |

The tier stays on the membership row because the database already enforces the Owner rules there
(`shasmi_priv.change_membership`). `platform/authz/tiers.py` turns each tier into one ORG-wide grant of
the admin keys, loaded per request like any role grant, so routes check keys, never tier names.
Owner and Admin hold no commercial approval keys by default: running the system and certifying money
are different duties.

## Rules that hold for everyone
- Separation of duties: one role, and one person on overlapping scopes (delegations included), never
  holds both halves of a pair: IPC prepare/certify, library rate propose/approve, award recommend/approve,
  variation raise/approve, estimate prepare/lock.
- External members take only external roles, and external grants end within 90 days.
- No self-grants (database trigger); every change is in `authz_change_log` (trigger) and the audit chain.
- Company-level decisions beat project grants: a suspended membership opens nothing, and an access rule
  (office network, registered device, hours, MFA, offline) takes rights away whatever the person holds on
  a project. Roles only add rights; rules only take them away; the strongest broken rule wins.
- CRITICAL admin keys need an MFA (aal2) session. Admin changes need a live connection (no offline replay).
- A rule that would block the admin making it, as they are right now, is refused unless they confirm.
- A device counts as registered only after an Admin approves it (`devices.approved_at`).

## Project list for admins
Owners and Admins see every project's id, code, name and branch through
`shasmi_priv.project_directory()` (migration 0012), so they can give project roles. They don't see the
BOQ, rates or costs unless a role gives them `project.read` and the cost keys.

## Built-in roles
Role templates (`modules/admin/templates.py`) follow the design matrix: Director, Commercial Manager,
Estimation Manager, Estimator, QS, Procurement, Planner, Site QS/PM, Viewer, Subcontractor, and from
Dec 25 Project Administrator (`project.members.manage`), Finance/Accounts (`finance.read`,
`payment.record`) and Document Controller (`tender.docs.issue`). A company creates its roles from them;
seeding them as read-only built-ins happens at company sign-up (not built yet).

## Seams (interface now, build later)
- SSO: `SsoPort`, `GET /admin/sso` lists providers and verified domains.
- Billing and plan: `BillingPort`, `GET /admin/billing`, `GET /admin/plan` (tier SHARED, SUBDOMAIN or
  DEDICATED and what it includes; plan names and prices are Sebin's to set).
- Support desk: `SupportDeskPort` names the support account a grant goes to.
- Invitations: stored as a token hash; emailing the link and accepting it come with sign-up.
- Package and bill grants: the admin API gives ORG, branch and project grants; package and bill grants
  come with the procurement and BOQ screens.
