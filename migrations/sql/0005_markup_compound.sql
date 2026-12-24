-- 0005: per-rule compound switch on markups (Sebin, 25 Dec 2026: "Per-rule switch").
-- false = percent on net cost; true = on net cost plus every applied markup above it in sort_order.
-- Ignored for LUMP_SUM rules (engine: lump sums are added after percentages and never compounded).
-- The company template is the org's MASTER project (projects.kind = 'MASTER'): its markup_rules carry
-- the same column, and a new project copies them, so the template default needs no table of its own.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;
ALTER TABLE markup_rules ADD COLUMN compound BOOLEAN NOT NULL DEFAULT false;
RESET ROLE;
RESET search_path;
