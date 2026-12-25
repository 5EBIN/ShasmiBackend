-- 0017: library promotions (Sprint 2 S2). A promotion is an approval request (subject_type RATE_PROMOTION)
-- on the company library: project_id is the org's MASTER project, subject_id the proposed resource in
-- its own project. Additive.
--  1. source_project_id: the project the proposed resource lives in.
--  2. subject_code, subject_rate: the code and rate the requester proposed, kept as they were, so the
--     request still reads after the source changes or is hidden from the reader. subject_amount stays
--     NULL for promotions: approval value limits are tender amounts, not unit rates.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

ALTER TABLE approval_requests
  ADD COLUMN source_project_id UUID,
  ADD COLUMN subject_code      TEXT CHECK (char_length(subject_code) <= 40),
  ADD COLUMN subject_rate      d_rate,
  ADD CONSTRAINT approval_requests_source_project_fkey
      FOREIGN KEY (org_id, source_project_id) REFERENCES projects(org_id, id),
  ADD CONSTRAINT promotion_has_source CHECK (subject_type <> 'RATE_PROMOTION'
      OR (source_project_id IS NOT NULL AND subject_code IS NOT NULL AND subject_rate IS NOT NULL));
CREATE INDEX approval_requests_source_project_fkey_idx ON approval_requests (org_id, source_project_id);
CREATE INDEX approval_requests_kind_state ON approval_requests (org_id, subject_type, state, requested_at DESC)
  WHERE deleted_at IS NULL;

RESET ROLE;
RESET search_path;
