-- 0028 (track T10): the company's working day in hours, used to turn day-rated labour and plant into hours
-- and crew hours into durations in days. Default 8: the UAE's normal working day (Federal Decree-Law
-- 33/2021 on labour relations, Art. 17); a company changes it in its settings. Additive.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;
ALTER TABLE org_settings
  ADD COLUMN working_day_hours d_qty NOT NULL DEFAULT 8
  CHECK (working_day_hours > 0 AND working_day_hours <= 24);
RESET ROLE;
RESET search_path;
