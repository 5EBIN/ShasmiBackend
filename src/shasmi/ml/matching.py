"""Matching a new BOQ item to rate analyses from past projects (track S9), with no paid service.

Candidates come from Postgres alone: trigram similarity (pg_trgm) and full-text rank, two ranked lists
fused by reciprocal rank fusion (Cormack, Clarke and Buettcher, SIGIR 2009; the same fusion Supabase's
hybrid-search guide uses, with k = 50). A candidate is a live item with a live build-up and the same unit,
in another project of the org where the caller can read net cost (a build-up is net cost). Each match is
stored as an OPEN RATE_MATCH suggestion whose proposal is `ra.worksheet.copy` (REPLACE) from that item.
Two ways to accept (Sebin, Dec 26: nothing switches by itself): as proposed ("Copy lines", pricing stays as
it is) or with option `accept_rate` ("Accept rate", the copy also switches the item to WORKSHEET pricing).
Either runs through the command bus as the person accepting (shasmi.ml.suggestions); the engine prices it.
A model reranker (RerankPort) stays off unless the org's `ml.rate_match.model` flag is on; no model ever
computes a rate (AGENTS invariant 3).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, match_repo
from shasmi.adapters.ml import repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.ml.suggestions import Proposal, Suggestion, SuggestionKind, store
from shasmi.modules._kit import TARGET
from shasmi.platform.ids import new_id
from shasmi.platform.uow import Caller, Runtime, UnitOfWork, transaction
from shasmi.ports.protocols import FlagsPort, RerankPort

__all__ = [
    "ACCEPT_RATE",
    "MODEL_FLAG",
    "RRF_K",
    "Candidate",
    "MatchPorts",
    "PastRateMatcher",
    "fuse",
    "suggest_rate_matches",
]

ACCEPT_RATE = "accept_rate"  # the "Accept rate" button: copy and price the item by the build-up
MODEL_FLAG = "ml.rate_match.model"  # off by default: lexical matching only
RRF_K = 50  # reciprocal rank constant (Supabase hybrid search default; 60 in Cormack et al.)
POOL = 50  # candidates per search method
TOP = 5  # suggestions kept per item
_MODEL = "pg-trgm-fts-rrf-1"
_DESC = 300  # characters of the past item's description quoted in the explanation


@dataclass(frozen=True, slots=True)
class Candidate:
    """A past item that could price the subject, with its fused score."""

    node_id: UUID
    project_id: UUID
    description: str
    unit: str | None
    similarity: Decimal  # trigram similarity 0..1, shown as the suggestion's score
    fused: Decimal  # reciprocal rank fusion, the order


def _ranks(rows: Sequence[Mapping[str, Any]], flag: str, key: str) -> dict[UUID, int]:
    found = [r for r in rows if r[flag]]
    found.sort(key=lambda r: (-Decimal(r[key]), str(r["node_id"])))
    return {r["node_id"]: i for i, r in enumerate(found, start=1)}


def fuse(rows: Sequence[Mapping[str, Any]], k: int = RRF_K) -> list[Candidate]:
    """Order candidates by reciprocal rank fusion of the trigram and full-text lists, best first."""
    trgm = _ranks(rows, "in_trgm", "similarity")
    fts = _ranks(rows, "in_fts", "text_rank")
    out = []
    for r in rows:
        nid = r["node_id"]
        score = sum((Decimal(1) / (k + ranks[nid]) for ranks in (trgm, fts) if nid in ranks), Decimal(0))
        sim = Decimal(r["similarity"])
        out.append(Candidate(nid, r["project_id"], r["description"], r["unit"], sim, score))
    out.sort(key=lambda c: (-c.fused, -c.similarity, str(c.node_id)))
    return out


class PastRateMatcher:
    """SuggesterPort over one unit of work: past build-ups for one item, best first."""

    def __init__(self, uow: UnitOfWork, rerank: RerankPort | None = None, top: int = TOP) -> None:
        self._uow, self._rerank, self._top = uow, rerank, top
        self._readable: dict[UUID, bool] = {}

    def _can_read(self, project_id: UUID) -> bool:
        if project_id not in self._readable:
            try:
                res = self._uow.project(project_id)
            except ShasmiError:  # hidden from this caller
                self._readable[project_id] = False
            else:
                self._readable[project_id] = self._uow.decide("cost.net.read", res).allowed
        return self._readable[project_id]

    def suggest(
        self, org_id: UUID, project_id: UUID | None, subject: Mapping[str, object]
    ) -> list[Suggestion]:
        """Suggestions for subject {node_id, description, unit}; empty when nothing past fits."""
        if project_id is None or org_id != self._uow.caller.org_id:
            return []
        node_id, text = UUID(str(subject["node_id"])), str(subject.get("description") or "").strip()
        if not text:
            return []
        unit = subject.get("unit")
        item = {"description": text, "unit": None if unit is None else str(unit)}
        rows = match_repo.past_rate_candidates(self._uow.session, org_id, project_id, item, pool=POOL)
        found = [c for c in fuse(rows) if self._can_read(c.project_id)]
        model = _MODEL
        if self._rerank is not None and found:
            order = self._rerank.rerank(text, [c.description for c in found])
            found = [found[i] for i in order if 0 <= i < len(found)]
            model = _MODEL + "+rerank"
        return [self._suggestion(org_id, project_id, node_id, c, model) for c in found[: self._top]]

    def _suggestion(self, org: UUID, project: UUID, node: UUID, c: Candidate, model: str) -> Suggestion:
        payload = {"from_project_id": str(c.project_id), "from_node_id": str(c.node_id), "mode": "REPLACE",
                   TARGET: {"node_id": str(node)}}  # fmt: skip
        unit = f" ({c.unit})" if c.unit else ""
        return Suggestion(
            id=new_id(), org_id=org, project_id=project, kind=SuggestionKind.RATE_MATCH, subject_id=node,
            proposal=Proposal(type="ra.worksheet.copy", version=1, project_id=project, payload=payload,
                              options={ACCEPT_RATE: {"price_by_worksheet": True}}),
            explanation=f"Build-up of a past item: {c.description[:_DESC]}{unit}", model=model,
            score=c.similarity, created_at=self._uow.now(),
        )  # fmt: skip


def _open_sources(uow: UnitOfWork, project: UUID, node: UUID) -> set[str]:
    rows = repo.list_open(uow.session, uow.caller.org_id, project, node)
    return {
        str(r["proposal"]["payload"].get("from_node_id"))
        for r in rows
        if r["kind"] == SuggestionKind.RATE_MATCH.value
    }


@dataclass(frozen=True, slots=True)
class MatchPorts:
    """The adapters matching uses: org flags, and the reranker that runs only when flagged on."""

    flags: FlagsPort
    rerank: RerankPort


def suggest_rate_matches(
    rt: Runtime, caller: Caller, project_id: UUID, node_id: UUID, ports: MatchPorts
) -> list[Suggestion]:
    """Find past build-ups for one item, store the new ones, return the item's open rate matches."""

    def run(uow: UnitOfWork) -> list[Suggestion]:
        uow.require("ra.edit", uow.bill(node_id))  # checked again inside the writing transaction
        node = boq_repo.node_get(uow.session, uow.caller.org_id, project_id, node_id)
        if node is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        if node["node_type"] != "ITEM":
            raise ShasmiError(ProblemType.VALIDATION, "Only items are matched to past rate analyses")
        model = ports.rerank if ports.flags.enabled(MODEL_FLAG, uow.caller.org_id) else None
        subject = {"node_id": node_id, "description": node["description"], "unit": node["unit"]}
        known = _open_sources(uow, project_id, node_id)
        made = PastRateMatcher(uow, model).suggest(uow.caller.org_id, project_id, subject)
        store(uow, [s for s in made if str(s.proposal.payload["from_node_id"]) not in known])
        rows = repo.list_open(uow.session, uow.caller.org_id, project_id, node_id)
        return [Suggestion.model_validate(r) for r in rows if r["kind"] == SuggestionKind.RATE_MATCH.value]

    return transaction(rt, caller, run, commit=True)
