"""Paths, calendar helpers and runtime settings."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

PLAN_YEAR = 2026
YEAR_START = date(PLAN_YEAR, 1, 1)
YEAR_END = date(PLAN_YEAR, 12, 31)
DAYS_IN_YEAR = (YEAR_END - YEAR_START).days + 1
QUARTERS = (1, 2, 3, 4)
COMPANY = "Veridia Diagnostics (fictional)"
PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_PLANS_FILE = PACKAGE_DIR / "conf" / "plans.yaml"
SQL_DIR = PACKAGE_DIR / "sql"


def quarter_start(q: int) -> date:
    return date(PLAN_YEAR, 3 * (q - 1) + 1, 1)


def quarter_end(q: int) -> date:
    if q == 4:
        return YEAR_END
    return quarter_start(q + 1) - timedelta(days=1)


def quarter_of(d: date) -> int:
    return (d.month - 1) // 3 + 1


def overlap_days(a_start: date, a_end: date, b_start: date, b_end: date) -> int:
    """Inclusive day overlap of two closed date ranges (0 when disjoint)."""
    start, end = max(a_start, b_start), min(a_end, b_end)
    return max(0, (end - start).days + 1)


@dataclass(frozen=True)
class Paths:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("SALESCOMP_DATA_DIR", "data")))
    artifacts_dir: Path = field(default_factory=lambda: Path(os.getenv("SALESCOMP_ARTIFACTS_DIR", "artifacts")))

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def warehouse(self) -> Path:
        return self.data_dir / "salescomp360.duckdb"

    @property
    def statements_dir(self) -> Path:
        return self.artifacts_dir / "statements"

    def ensure(self) -> Paths:
        for p in (self.data_dir, self.raw_dir, self.artifacts_dir, self.statements_dir):
            p.mkdir(parents=True, exist_ok=True)
        return self
