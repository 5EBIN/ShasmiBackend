"""Rate matching without a database: reciprocal rank fusion of the trigram and full-text lists."""

from __future__ import annotations

import uuid
from decimal import Decimal

from shasmi.ml.matching import RRF_K, fuse

P = uuid.uuid4()


def row(sim: str, rank: str, trgm: bool = True, fts: bool = True) -> dict[str, object]:
    found = {"in_trgm": trgm, "in_fts": fts, "similarity": Decimal(sim), "text_rank": Decimal(rank)}
    return {"node_id": uuid.uuid4(), "project_id": P, "description": "d", "unit": "m3"} | found


def test_found_by_both_beats_found_by_one() -> None:
    both, trgm_only, fts_only = row("0.5", "0.1"), row("0.9", "0", fts=False), row("0.3", "0.9", trgm=False)
    out = fuse([trgm_only, fts_only, both])
    assert out[0].node_id == both["node_id"]
    assert out[0].fused == Decimal(1) / (RRF_K + 2) + Decimal(1) / (RRF_K + 2)
    assert {c.node_id for c in out[1:]} == {trgm_only["node_id"], fts_only["node_id"]}


def test_order_is_stable_and_exact() -> None:
    a, b = row("0.7", "0.2"), row("0.6", "0.3")  # one rank each way: tie on fusion, similarity decides
    out = fuse([b, a])
    assert [c.node_id for c in out] == [a["node_id"], b["node_id"]]
    assert all(isinstance(c.fused, Decimal) for c in out)
    assert fuse([]) == []
