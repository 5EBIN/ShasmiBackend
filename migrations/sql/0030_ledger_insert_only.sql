-- 0030: the payment ledger is insert-only for the app. Tightening only.
-- ledger_events records every certified measurement, retention and advance repayment, and 0001 says
-- corrections are REVERSAL rows, never edits. 0001 revoked DELETE, but the schema's default privileges
-- still gave shasmi_app UPDATE. The app never updates it (only INSERT, in post_contract_repo).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

REVOKE UPDATE, DELETE, TRUNCATE ON ledger_events FROM shasmi_app;

RESET ROLE;
RESET search_path;
