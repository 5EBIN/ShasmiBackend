"""SQL for matching a BOQ item to past rate analyses (track S9): Postgres trigram and full-text search.

Two candidate lists, one by trigram similarity (pg_trgm `%` and `similarity`, GIN index boq_trgm) and one
by full-text rank (`ts_rank_cd` on desc_tsv, GIN index boq_tsv), are fused in Python by reciprocal rank
(shasmi.ml.matching). Only live, active items with a live build-up and the same unit, in other projects of
the org, are candidates; the caller's project-level access is checked by the caller of this repo.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows

__all__ = ["past_rate_candidates"]

# Units fold the same way on both sides: case, spaces, dots, superscript 2 and 3 (M³ = m3).
_CANDIDATES = text("""
WITH q AS (SELECT plainto_tsquery('english', :q) AS tsq),
trgm AS (
  SELECT n.id FROM shasmi.boq_nodes n
   WHERE
     n.org_id = :org AND n.project_id <> :project AND n.node_type = 'ITEM' AND n.deleted_at IS NULL
     AND n.status = 'ACTIVE'
     AND translate(lower(coalesce(n.unit, '')), '³² .', '32')
         = translate(lower(coalesce(CAST(:unit AS text), '')), '³² .', '32')
     AND EXISTS (SELECT 1 FROM shasmi.boq_worksheet_lines w
                  WHERE w.org_id = :org AND w.boq_item_id = n.id AND w.deleted_at IS NULL)
     AND n.description OPERATOR(extensions.%) :q
   ORDER BY extensions.similarity(n.description, :q) DESC, n.id LIMIT :pool
),
fts AS (
  SELECT n.id FROM shasmi.boq_nodes n, q
   WHERE
     n.org_id = :org AND n.project_id <> :project AND n.node_type = 'ITEM' AND n.deleted_at IS NULL
     AND n.status = 'ACTIVE'
     AND translate(lower(coalesce(n.unit, '')), '³² .', '32')
         = translate(lower(coalesce(CAST(:unit AS text), '')), '³² .', '32')
     AND EXISTS (SELECT 1 FROM shasmi.boq_worksheet_lines w
                  WHERE w.org_id = :org AND w.boq_item_id = n.id AND w.deleted_at IS NULL)
     AND n.desc_tsv @@ q.tsq
   ORDER BY ts_rank_cd(n.desc_tsv, q.tsq) DESC, n.id LIMIT :pool
)
SELECT n.id AS node_id, n.project_id, n.description, n.unit,
       n.id IN (SELECT id FROM trgm) AS in_trgm, n.id IN (SELECT id FROM fts) AS in_fts,
       round(CAST(extensions.similarity(n.description, :q) AS numeric), 4) AS similarity,
       round(CAST(ts_rank_cd(n.desc_tsv, q.tsq) AS numeric), 6) AS text_rank
  FROM shasmi.boq_nodes n, q
 WHERE n.org_id = :org AND n.id IN (SELECT id FROM trgm UNION SELECT id FROM fts)
""")


def past_rate_candidates(
    s: Session, org: UUID, project: UUID, item: Mapping[str, object], *, pool: int
) -> list[dict[str, Any]]:
    """Items elsewhere in the org whose build-up could price `item` ({description, unit}): up to `pool`
    per search method."""
    params = {
        "org": org,
        "project": project,
        "q": item["description"],
        "unit": item.get("unit"),
        "pool": pool,
    }
    return all_rows(s, _CANDIDATES, params)
