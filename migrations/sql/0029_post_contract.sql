-- 0029: IPC and variations (Sprint 3 T3). Additive.
--  1. contract_terms gets the taking-over date and the end of the defects period: retention is released
--     half at taking-over and the rest after the defects period (FIDIC 2017 14.9).
--  2. ipc_periods keeps the certified totals (cumulative figures, written once at certification), so the
--     next IPC's "previous certified" is the figure on the issued certificate, never recomputed.
--  3. A certified IPC is locked: its period row changes only to PAID, and its valuation lines and
--     materials on site no longer change (corrections go in the next IPC).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

-- 1 ---------------------------------------------------------------------------------------------
ALTER TABLE contract_terms
  ADD COLUMN taking_over_on DATE,
  ADD COLUMN defects_expiry_on DATE,
  ADD CONSTRAINT contract_terms_defects_after_taking_over
      CHECK (defects_expiry_on IS NULL OR (taking_over_on IS NOT NULL AND defects_expiry_on >= taking_over_on));

-- 2 ---------------------------------------------------------------------------------------------
ALTER TABLE ipc_periods
  ADD COLUMN totals JSONB,
  ADD CONSTRAINT ipc_periods_certified_has_totals
      CHECK (status NOT IN ('CERTIFIED','PAID') OR (totals IS NOT NULL AND certified_by IS NOT NULL));

-- 3 ---------------------------------------------------------------------------------------------
CREATE FUNCTION guard_certified_ipc() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF OLD.status IN ('CERTIFIED','PAID') THEN
    IF NEW.status NOT IN ('CERTIFIED','PAID')
       OR NEW.totals IS DISTINCT FROM OLD.totals OR NEW.cutoff_date IS DISTINCT FROM OLD.cutoff_date
       OR NEW.period_no IS DISTINCT FROM OLD.period_no OR NEW.certified_by IS DISTINCT FROM OLD.certified_by
       OR NEW.certified_at IS DISTINCT FROM OLD.certified_at OR NEW.prepared_by IS DISTINCT FROM OLD.prepared_by
       OR NEW.cap_amount IS DISTINCT FROM OLD.cap_amount OR NEW.deleted_at IS DISTINCT FROM OLD.deleted_at THEN
      RAISE EXCEPTION 'certified IPC % is locked', OLD.id USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NEW; END $$;
CREATE TRIGGER ipc_certified_locked BEFORE UPDATE ON ipc_periods
  FOR EACH ROW EXECUTE FUNCTION guard_certified_ipc();

CREATE FUNCTION guard_certified_ipc_rows() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE p uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.period_id ELSE NEW.period_id END;
BEGIN
  IF TG_OP <> 'INSERT' AND OLD.period_id IS DISTINCT FROM p THEN
    p := OLD.period_id;
  END IF;
  IF EXISTS (SELECT 1 FROM shasmi.ipc_periods i WHERE i.id = p AND i.status IN ('CERTIFIED','PAID'))
     OR (TG_OP = 'UPDATE' AND EXISTS (SELECT 1 FROM shasmi.ipc_periods i
                                        WHERE i.id = NEW.period_id AND i.status IN ('CERTIFIED','PAID'))) THEN
    RAISE EXCEPTION 'certified IPC % is locked', p USING ERRCODE = 'check_violation';
  END IF;
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END; END $$;
CREATE TRIGGER ipc_lines_locked BEFORE INSERT OR UPDATE OR DELETE ON ipc_valuation_lines
  FOR EACH ROW EXECUTE FUNCTION guard_certified_ipc_rows();
CREATE TRIGGER ipc_materials_locked BEFORE INSERT OR UPDATE OR DELETE ON materials_on_site
  FOR EACH ROW EXECUTE FUNCTION guard_certified_ipc_rows();

RESET ROLE;
RESET search_path;
