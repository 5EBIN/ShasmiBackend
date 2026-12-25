"""Wire models for project resources, recipes, library promotions and the company template."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Coeff, Factor, Pct, Rate, StrictModel
from shasmi.modules.boq.schemas import Category, Changes
from shasmi.modules.projects.schemas import Currency

__all__ = [
    "Formula",
    "Promotion",
    "PromotionChange",
    "PromotionCreate",
    "PromotionList",
    "Recipe",
    "RecipeLine",
    "RecipeLineCreate",
    "RecipeLinePatch",
    "Resource",
    "ResourceChange",
    "ResourceCreate",
    "ResourceList",
    "ResourcePatch",
    "TemplateApply",
]

ResCode = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-/]*$")]
Formula = Annotated[str, Field(min_length=1, max_length=500)]
Desc = Annotated[str, Field(min_length=1, max_length=400)]
Unit = Annotated[str, Field(min_length=1, max_length=20)]


class ResourceCreate(StrictModel):
    """A resource. SIMPLE has a base rate in `currency` (null = project currency); COMPLEX is a recipe of
    other resources making `per` units (1 m3 of concrete, 1 gang-hour)."""

    resource_code: ResCode
    resource_kind: Literal["SIMPLE", "COMPLEX"] = "SIMPLE"
    category: Category
    description: Desc
    unit: Unit
    base_rate: Rate | None = None
    currency: Currency | None = None
    per: Factor | None = None


class ResourcePatch(StrictModel):
    """Merge patch of a resource (the kind can't change)."""

    resource_code: ResCode | None = None
    category: Category | None = None
    description: Desc | None = None
    unit: Unit | None = None
    base_rate: Rate | None = None
    currency: Currency | None = None
    per: Factor | None = None


class Resource(StrictModel):
    """A resource. `base_rate` (a net cost) is left out for callers without net-cost access."""

    id: UUID
    resource_code: str
    resource_kind: str
    category: str
    description: str
    unit: str
    currency: str | None
    per: Factor
    rate_source: str
    llc: int
    version: int
    base_rate: Rate | None = None


class ResourceList(StrictModel):
    """A page of resources by code."""

    items: list[Resource]
    next_cursor: str | None


class RecipeLineCreate(StrictModel):
    """A recipe line: `formula` gives the coefficient ('0.4 * 1.05'). After `after_id`, first, or last."""

    child_resource_id: UUID
    formula_expr: Formula
    wastage_pct: Pct | None = None
    after_id: UUID | None = None
    first: bool = False


class RecipeLinePatch(StrictModel):
    """Merge patch of a recipe line."""

    child_resource_id: UUID | None = None
    formula_expr: Formula | None = None
    wastage_pct: Pct | None = None


class RecipeLine(StrictModel):
    """A recipe line with its computed coefficient."""

    id: UUID
    child_resource_id: UUID
    child_code: str
    formula_expr: str
    coefficient: Coeff
    wastage_pct: Pct
    sort_key: str
    version: int


class Recipe(StrictModel):
    """A resource with its recipe lines (net cost: needs cost.net.read)."""

    resource: Resource
    lines: list[RecipeLine]


class ResourceChange(StrictModel):
    """Response of a resource command: the resource (null once removed), its recipe, the price changes."""

    rev: int
    resource: Resource | None
    lines: list[RecipeLine] | None = None
    changes: Changes


class PromotionCreate(StrictModel):
    """Propose a project resource's rate (and recipe) for the company library (the MASTER project).
    The approver sees the rate as it is now; any later edit makes the request STALE."""

    project_id: UUID
    resource_id: UUID
    reason: Annotated[str, Field(min_length=1, max_length=2000)] | None = None


class Promotion(StrictModel):
    """A library promotion request: the source resource, the library resource it updates (null for a
    new one), the proposed and current library rates, and its approval state."""

    id: UUID
    project_id: UUID
    resource_id: UUID
    resource_code: str
    library_resource_id: UUID | None
    state: Literal["DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "STALE"]
    requested_at: datetime
    decided_at: datetime | None = None
    reason: str | None = None
    proposed_rate: Rate | None = None
    library_rate: Rate | None = None


class PromotionList(StrictModel):
    """A page of promotion requests, newest first."""

    items: list[Promotion]
    next_cursor: str | None


class PromotionChange(StrictModel):
    """Response of a promotion command: the change log rev and the request."""

    rev: int
    promotion: Promotion


class TemplateApply(StrictModel):
    """Copy the company template (the MASTER project) into this project: its resources and recipes, and
    its markup schedule with each rule's compound switch. Existing codes are kept unless `overwrite`."""

    resources: bool = True
    markups: bool = True
    overwrite: bool = False
