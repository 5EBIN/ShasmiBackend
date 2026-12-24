-- 0007: permission keys for the Sprint 1 modules (RBAC design section 4, starter catalogue) and the
-- estimate.prepare / estimate.lock separation-of-duties pair (design section 5). Additive only.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

INSERT INTO permissions (key, module, description, tier, external_ok, field_class) VALUES
  ('project.read','project','See a project and its BOQ (net cost and margin need their own keys)','LOW',false,NULL),
  ('project.create','project','Create a project','LOW',false,NULL),
  ('project.edit','project','Change project settings: name, client, currency, rounding, exchange rates','HIGH',false,NULL),
  ('project.archive','project','Archive a project','HIGH',false,NULL),
  ('boq.structure.edit','boq','Add, move, rename, omit and remove bills, levels and items','LOW',false,NULL),
  ('boq.qty.edit','boq','Change item quantities','LOW',false,NULL),
  ('boq.rate.edit','boq','Price items: pricing mode, plug rates, lump sums, typed rates, provisional sums','LOW',false,NULL),
  ('ra.edit','boq','Edit rate build-ups and project resources','LOW',false,NULL),
  ('markup.edit','boq','Edit the markup schedule and its basis','HIGH',false,NULL),
  ('estimate.prepare','boq','Submit the estimate for lock','HIGH',false,NULL),
  ('estimate.lock','boq','Approve or release the estimate lock','CRITICAL',false,NULL);

RESET ROLE;
-- sod_rules is platform seed under forced RLS with only a read policy: the migration login writes it.
INSERT INTO shasmi.sod_rules VALUES ('estimate.prepare','estimate.lock');
RESET search_path;
