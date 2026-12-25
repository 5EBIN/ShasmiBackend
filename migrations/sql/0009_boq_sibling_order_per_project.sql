-- 0009: sibling sort keys are unique per project, not across the whole database. 0001's
-- boq_sibling_order was (parent_id, sort_key) NULLS NOT DISTINCT, so every project's bills (parent_id
-- NULL) shared one key space: a second project could not have a first bill at key 'i'. The new index
-- keeps the same guarantee (no two siblings of one parent share a key, NULL parent = the project's
-- top level) and adds the project, which also leads the index for the per-project sibling scan.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;
CREATE UNIQUE INDEX boq_sibling_order_v2 ON boq_nodes (project_id, parent_id, sort_key) NULLS NOT DISTINCT;
DROP INDEX boq_sibling_order;
ALTER INDEX boq_sibling_order_v2 RENAME TO boq_sibling_order;
RESET ROLE;
RESET search_path;
