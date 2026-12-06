from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from salescomp360.config import PLAN_YEAR, Paths
from salescomp360.engine import EngineInputs
from salescomp360.generate import GeneratorConfig
from salescomp360.plans import load_plans
from salescomp360.workflow import build_data, run_comp

SMALL = GeneratorConfig(seed=7, accounts_per_geo_territory=10, accounts_per_key_account_territory=6)


@pytest.fixture(scope="session")
def plans():
    return load_plans()


@pytest.fixture(scope="session")
def built(tmp_path_factory) -> dict:
    """A small end-to-end build (raw -> bronze/silver/gold -> payouts -> artifacts) shared by tests."""
    root = tmp_path_factory.mktemp("salescomp360")
    paths = Paths(data_dir=root / "data", artifacts_dir=root / "artifacts")
    data = build_data(paths, SMALL)
    comp = run_comp(paths, write_statements=False)
    return {"paths": paths, "data": data, **comp}


LEDGER_COLS = [
    "credit_id",
    "invoice_line_id",
    "original_invoice_line_id",
    "line_type",
    "credit_reason",
    "account_id",
    "product_family",
    "product_category",
    "territory_id",
    "rep_id",
    "credit_type",
    "credit_pct",
    "invoice_date",
    "crediting_date",
    "quarter",
    "posting_quarter",
    "amount_usd_plan",
    "amount_usd_actual",
]


def credit(
    rep_id: str,
    d: date,
    amount: float,
    category: str = "REAGENT",
    family: str = "CHEMISTRY",
    line_type: str = "INVOICE",
    line_id: str | None = None,
    original: str | None = None,
    reason: str | None = None,
    credit_type: str = "PRIMARY",
    posted: date | None = None,
) -> dict:
    posted = posted or d
    return {
        "credit_id": f"C-{line_id or d.isoformat()}-{amount}",
        "invoice_line_id": line_id or f"L-{d}-{amount}",
        "original_invoice_line_id": original,
        "line_type": line_type,
        "credit_reason": reason,
        "account_id": "A1",
        "product_family": family,
        "product_category": category,
        "territory_id": "T1",
        "rep_id": rep_id,
        "credit_type": credit_type,
        "credit_pct": 1.0,
        "invoice_date": posted,
        "crediting_date": d,
        "quarter": (d.month - 1) // 3 + 1,
        "posting_quarter": (posted.month - 1) // 3 + 1,
        "amount_usd_plan": amount,
        "amount_usd_actual": amount,
    }


def make_inputs(
    credits: list[dict],
    quota_per_q: float = 100_000.0,
    ti: float = 40_000.0,
    plan_id: str = "AE_CORE",
    role: str = "ACCOUNT_EXEC",
    start: date = date(PLAN_YEAR, 1, 1),
    end: date = date(PLAN_YEAR, 12, 31),
    hire: date = date(2020, 1, 1),
    termination: date | None = None,
    mbo: float = 1.0,
) -> EngineInputs:
    reps = pd.DataFrame(
        [
            {
                "rep_id": "R1",
                "rep_name": "Test Rep",
                "role": role,
                "plan_id": plan_id,
                "currency": "USD",
                "annual_target_incentive_local": ti,
                "annual_base_salary_local": ti * 1.5,
                "plan_start": start,
                "plan_end": end,
                "hire_date": hire,
                "termination_date": termination,
                "area_id": "A",
                "region": "NA",
                "country": "US",
            }
        ]
    )
    ledger = pd.DataFrame(credits, columns=LEDGER_COLS)
    quotas = pd.DataFrame([{"rep_id": "R1", "quarter": q, "quota_usd": quota_per_q} for q in range(1, 5)])
    fx_m = pd.DataFrame(
        [{"currency": "USD", "month": date(PLAN_YEAR, m, 1), "rate_per_usd": 1.0} for m in range(1, 13)]
    )
    fx_p = pd.DataFrame([{"currency": "USD", "plan_year": PLAN_YEAR, "rate_per_usd": 1.0}])
    return EngineInputs(reps, ledger, quotas, pd.DataFrame([{"rep_id": "R1", "mbo_score": mbo}]), fx_m, fx_p)
