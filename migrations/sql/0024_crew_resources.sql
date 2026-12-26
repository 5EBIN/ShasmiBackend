-- 0024 (track T10): a crew prices through its own complex resource. Its members are the recipe lines
-- and per is the crew output, so a worksheet uses a crew like any resource and the engine costs it unchanged.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;
ALTER TABLE crews ADD COLUMN resource_id UUID;
ALTER TABLE crews ADD CONSTRAINT crews_resource_id_fkey
  FOREIGN KEY (org_id, resource_id) REFERENCES project_resources(org_id, id) ON DELETE RESTRICT;
CREATE UNIQUE INDEX crews_resource_id_key ON crews (org_id, resource_id);
RESET ROLE;
RESET search_path;
