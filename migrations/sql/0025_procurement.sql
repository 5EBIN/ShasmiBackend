-- 0025: bid leveling (Sprint 3 T2). Additive.
--  1. vendors (the company directory) gets the fields its API has: kind, trades, active, version, and one
--     live entry per name in a company (case and outer spaces ignored).
--  2. awards records who recommended a soft award and why, whether a final award was self-approved (an org
--     in SELF_APPROVE mode only, with a reason) so separation of duties can be audited, and which resource
--     a material package's award covers (a package item is a BOQ item or a resource).
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

-- 1 ---------------------------------------------------------------------------------------------
ALTER TABLE vendors
  ADD COLUMN kind TEXT NOT NULL DEFAULT 'SUBCONTRACTOR' CHECK (kind IN ('SUBCONTRACTOR','SUPPLIER','BOTH')),
  ADD COLUMN trades TEXT[] NOT NULL DEFAULT '{}' CHECK (cardinality(trades) <= 30),
  ADD COLUMN active BOOLEAN NOT NULL DEFAULT true,
  ADD COLUMN version BIGINT NOT NULL DEFAULT 1,
  ADD CONSTRAINT vendors_name_length CHECK (char_length(name) BETWEEN 1 AND 200);
CREATE UNIQUE INDEX vendors_org_name_key ON vendors (org_id, lower(btrim(name))) WHERE deleted_at IS NULL;

-- 2 ---------------------------------------------------------------------------------------------
ALTER TABLE awards
  ADD COLUMN recommended_by UUID REFERENCES users(id),
  ADD COLUMN note TEXT CHECK (char_length(note) <= 2000),
  ADD COLUMN self_approved BOOLEAN NOT NULL DEFAULT false,
  ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  ADD COLUMN resource_id UUID,
  ADD CONSTRAINT awards_resource_fkey FOREIGN KEY (org_id, resource_id)
      REFERENCES project_resources(org_id, id) ON DELETE RESTRICT;
CREATE INDEX awards_recommended_by_fkey_idx ON awards (recommended_by);
CREATE INDEX awards_resource_fkey_idx ON awards (org_id, resource_id);

RESET ROLE;
RESET search_path;
