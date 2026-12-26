-- 0026 (Sprint 3 T4 takeoff): page sizes on drawing sheets.
-- Measurement coordinates are normalised to the sheet (0 to 1 on each axis), so a length needs the page's
-- aspect: a viewport's scale is drawing units per page width, and y distances are scaled by height/width.
-- The split job reads each page's size (PDF points) when it makes the sheet. created_at orders the list.
-- A measurement keeps the unit its quantity is in (m, m2, m3, nr), set with the quantity.
SET LOCAL ROLE shasmi_owner;
SET LOCAL search_path = shasmi, extensions;

ALTER TABLE drawing_sheets
  ADD COLUMN page_width d_factor,
  ADD COLUMN page_height d_factor,
  ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE takeoff_markups
  ADD COLUMN unit TEXT CHECK (char_length(unit) <= 10);

RESET ROLE;
RESET search_path;
