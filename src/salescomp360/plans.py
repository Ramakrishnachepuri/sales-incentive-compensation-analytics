"""Plan book: YAML plan definitions validated into typed models.

The plan book is the single source of truth for comp mechanics. Its content hash
(``PlanBook.version``) is stamped on every payout line so any number can be traced
back to the exact plan text that produced it.
"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from salescomp360.config import DEFAULT_PLANS_FILE

CATEGORIES = ("INSTRUMENT", "REAGENT", "SERVICE", "SOFTWARE")


class Component(BaseModel):
    id: str
    type: Literal["quota", "mbo"]
    weight: float = Field(gt=0, le=1)
    measure: Literal["PRIMARY", "OVERLAY", "ROLLUP"] | None = None
    advance_cap: float = Field(default=1.0, gt=0)
    curve: list[tuple[float, float]] = Field(default_factory=list)
    product_mix: dict[str, float] = Field(default_factory=dict)
    score_cap: float = 1.2
    requires_active_at_year_end: bool = True

    @field_validator("curve")
    @classmethod
    def _curve_monotonic(cls, curve: list[tuple[float, float]]) -> list[tuple[float, float]]:
        for (a0, f0), (a1, f1) in zip(curve, curve[1:], strict=False):
            if a1 <= a0:
                raise ValueError("curve attainment points must be strictly increasing")
            if f1 < f0:
                raise ValueError("curve payout factors must be non-decreasing")
        if any(a < 0 or f < 0 for a, f in curve):
            raise ValueError("curve points must be non-negative")
        return curve

    @field_validator("product_mix")
    @classmethod
    def _known_categories(cls, mix: dict[str, float]) -> dict[str, float]:
        unknown = set(mix) - set(CATEGORIES)
        if unknown:
            raise ValueError(f"unknown product categories in product_mix: {sorted(unknown)}")
        return mix

    @model_validator(mode="after")
    def _quota_needs_curve(self) -> Component:
        if self.type == "quota" and (not self.curve or self.measure is None):
            raise ValueError(f"quota component {self.id} needs a measure and a curve")
        return self

    def mix(self, category: str) -> float:
        return self.product_mix.get(category, 1.0)


class Draw(BaseModel):
    type: Literal["recoverable", "non_recoverable"]
    months: int = Field(ge=1, le=12)
    pct_of_target: float = Field(gt=0, le=1.5)


class Plan(BaseModel):
    id: str = ""
    name: str
    roles: list[str]
    components: list[Component]
    draw: Draw | None = None

    @model_validator(mode="after")
    def _weights_sum_to_one(self) -> Plan:
        total = sum(c.weight for c in self.components)
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"plan {self.id or self.name}: component weights sum to {total:.3f}, expected 1.0")
        return self

    @property
    def quota_components(self) -> list[Component]:
        return [c for c in self.components if c.type == "quota"]

    @property
    def mbo(self) -> Component | None:
        return next((c for c in self.components if c.type == "mbo"), None)


class Spiff(BaseModel):
    id: str
    name: str
    kind: Literal["per_unit", "pct_of_revenue"]
    eligible_plans: list[str]
    start: date
    end: date
    product_family: str | None = None
    product_category: str | None = None
    amount_usd: float = 0.0
    rate: float = 0.0
    max_units_per_rep: int | None = None
    clawback_on_cancel: bool = False


class Governance(BaseModel):
    max_payout_multiple_of_target: float = 2.6
    windfall_pct_of_annual_quota: float = 0.15
    outlier_zscore: float = 3.0


class PlanBook(BaseModel):
    plan_year: int
    clawback_window_days: int = 180
    governance: Governance = Field(default_factory=Governance)
    plans: dict[str, Plan]
    spiffs: list[Spiff] = Field(default_factory=list)

    @model_validator(mode="after")
    def _stamp_ids(self) -> PlanBook:
        for key, plan in self.plans.items():
            plan.id = key
        for s in self.spiffs:
            missing = set(s.eligible_plans) - set(self.plans)
            if missing:
                raise ValueError(f"spiff {s.id} references unknown plans {sorted(missing)}")
        return self

    @property
    def version(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:12]

    def plan_for_role(self, role: str) -> Plan:
        for plan in self.plans.values():
            if role in plan.roles:
                return plan
        raise KeyError(f"no plan covers role {role}")

    def copy_deep(self) -> PlanBook:
        return PlanBook.model_validate(copy.deepcopy(self.model_dump()))


def load_plans(path: Path | str | None = None) -> PlanBook:
    with open(path or DEFAULT_PLANS_FILE, encoding="utf-8") as fh:
        return PlanBook.model_validate(yaml.safe_load(fh))
