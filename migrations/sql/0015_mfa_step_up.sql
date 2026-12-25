-- 0015: the recent check for sensitive actions needs the second factor itself (Sebin, Dec 25: "require
-- the code too"), with the window and trusted-device days set per company. Additive.
--  1. auth_sessions.factor_verified_at: newest amr timestamp of a second-factor method (totp, phone,
--     webauthn). A password or SSO proof alone never counts for the recent check.
--  2. auth_sessions.mfa_trusted_until: the sign-in came from a device where this person verified a
--     code in the last N days (signed trust cookie). It lifts only the company MFA rule for ordinary
--     work; admin and approval actions still need a code inside the window.
--  3. org_settings.step_up_minutes (5..60, default 15): how recent that code must be. There is no
--     way to switch the check off.
--  4. org_settings.mfa_trusted_device_days (0..30, default 0 = off).
--  5. org_settings changes go to authz_change_log and bump the authz epoch, so a new window or a
--     switched MFA default reaches cached principals on the next request.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

ALTER TABLE shasmi_priv.auth_sessions
  ADD COLUMN factor_verified_at TIMESTAMPTZ,
  ADD COLUMN mfa_trusted_until  TIMESTAMPTZ;

ALTER TABLE org_settings
  ADD COLUMN step_up_minutes        INT NOT NULL DEFAULT 15 CHECK (step_up_minutes BETWEEN 5 AND 60),
  ADD COLUMN mfa_trusted_device_days INT NOT NULL DEFAULT 0 CHECK (mfa_trusted_device_days BETWEEN 0 AND 30);

CREATE TRIGGER authz_change AFTER INSERT OR UPDATE OR DELETE ON org_settings
  FOR EACH ROW EXECUTE FUNCTION shasmi_priv.log_authz_change();

RESET ROLE;
RESET search_path;
