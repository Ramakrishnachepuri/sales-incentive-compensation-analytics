"""Commercial performance and comp-effectiveness analytics.

Cost of sales, pay-for-performance, attainment distribution, payout leakage and outliers,
quota fairness, a point-in-time forecast of the year-end payout liability (back-tested
against the actual year end) and what-if plan modelling.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import duckdb
import numpy as np
import pandas as pd

from salescomp360.config import QUARTERS, YEAR_END, YEAR_START, quarter_end
from salescomp360.engine import EngineInputs, proration, run_engine
from salescomp360.plans import PlanBook

QUOTA_LINE_TYPES = ("ADVANCE", "TRUE_UP", "CLAWBACK")
IC_ROLES = ("ACCOUNT_EXEC", "KAM", "SPECIALIST")


def _r(x: float, nd: int = 4) -> float:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), nd)


# --------------------------------------------------------------------------- rep summary


def rep_summary(lines: pd.DataFrame, inputs: EngineInputs) -> pd.DataFrame:
    reps = inputs.reps.copy()
    plan_fx = dict(zip(inputs.fx_plan["currency"], inputs.fx_plan["rate_per_usd"], strict=True))
    reps["ti_prorated_local"] = [
        r.annual_target_incentive_local * proration(r.plan_start, r.plan_end, YEAR_START, YEAR_END)
        for r in reps.itertuples()
    ]
    reps["ti_prorated_usd"] = reps["ti_prorated_local"] / reps["currency"].map(plan_fx)
    reps["base_salary_usd"] = [
        r.annual_base_salary_local * proration(r.plan_start, r.plan_end, YEAR_START, YEAR_END) / plan_fx[r.currency]
        for r in reps.itertuples()
    ]
    quota_lines = lines[lines["line_type"].isin(QUOTA_LINE_TYPES)].sort_values("quarter")
    final = quota_lines.groupby("rep_id").tail(1).set_index("rep_id")
    totals = lines.groupby("rep_id").agg(payout_local=("amount_local", "sum"), payout_usd=("amount_usd", "sum"))
    by_type = lines.pivot_table(index="rep_id", columns="line_type", values="amount_usd", aggfunc="sum", fill_value=0)
    out = (
        reps.set_index("rep_id")
        .join(totals)
        .join(
            final[["attainment_ytd", "credit_ytd_usd", "quota_ytd_usd", "payout_factor", "quarter"]].rename(
                columns={"quarter": "last_quarter"}
            )
        )
    )
    out = out.join(by_type.add_prefix("usd_"))
    out[["payout_local", "payout_usd"]] = out[["payout_local", "payout_usd"]].fillna(0.0)
    out["payout_pct_of_target"] = out["payout_local"] / out["ti_prorated_local"]
    return out.reset_index()


# --------------------------------------------------------------------------- metrics


def cost_of_sales(summary: pd.DataFrame, con: duckdb.DuckDBPyConnection) -> dict:
    rev = con.execute(
        "SELECT region_id, country, sum(revenue_usd_actual) AS revenue, sum(revenue_usd_plan) AS revenue_plan, "
        "sum(gross_margin_usd_actual) AS gm FROM gold.fact_revenue GROUP BY ALL"
    ).df()
    total_rev = float(rev["revenue"].sum())
    ic = float(summary["payout_usd"].sum())
    base = float(summary["base_salary_usd"].sum())
    by_country = []
    for country, g in rev.groupby("country"):
        pay = float(summary.loc[summary["country"] == country, "payout_usd"].sum())
        by_country.append(
            {
                "country": country,
                "revenue_usd": _r(g["revenue"].sum(), 0),
                "incentive_usd": _r(pay, 0),
                "incentive_cos_pct": _r(pay / g["revenue"].sum() * 100, 2),
            }
        )
    by_region = []
    for region, g in rev.groupby("region_id"):
        pay = float(summary.loc[summary["region"] == region, "payout_usd"].sum())
        by_region.append(
            {
                "region": region,
                "revenue_usd": _r(g["revenue"].sum(), 0),
                "incentive_usd": _r(pay, 0),
                "incentive_cos_pct": _r(pay / g["revenue"].sum() * 100, 2),
            }
        )
    return {
        "net_revenue_usd": _r(total_rev, 0),
        "net_revenue_usd_at_plan_fx": _r(rev["revenue_plan"].sum(), 0),
        "gross_margin_usd": _r(rev["gm"].sum(), 0),
        "incentive_payout_usd": _r(ic, 0),
        "incentive_cos_pct": _r(ic / total_rev * 100, 2),
        "incentive_pct_of_gross_margin": _r(ic / float(rev["gm"].sum()) * 100, 2),
        "total_comp_cos_pct": _r((ic + base) / total_rev * 100, 2),
        "by_region": by_region,
        "by_country": sorted(by_country, key=lambda d: -d["revenue_usd"]),
    }


def pay_for_performance(summary: pd.DataFrame) -> dict:
    ic = summary[summary["role"].isin(IC_ROLES) & summary["attainment_ytd"].notna()]
    att, pay = ic["attainment_ytd"].astype(float), ic["payout_pct_of_target"].astype(float)
    pearson = float(np.corrcoef(att, pay)[0, 1]) if len(ic) > 2 else float("nan")
    spearman = float(att.rank().corr(pay.rank())) if len(ic) > 2 else float("nan")
    q75 = att.quantile(0.75)
    top_share = float(ic.loc[att >= q75, "payout_usd"].sum() / ic["payout_usd"].sum())
    slope = float(np.polyfit(att, pay, 1)[0]) if len(ic) > 2 else float("nan")
    below = ic[att < 1.0]
    above = ic[att >= 1.0]
    return {
        "n_reps": len(ic),
        "pearson_attainment_vs_payout": _r(pearson),
        "spearman_attainment_vs_payout": _r(spearman),
        "payout_slope_per_1pt_attainment": _r(slope),
        "top_quartile_share_of_payout": _r(top_share),
        "avg_payout_pct_target_below_100": _r(below["payout_pct_of_target"].mean()),
        "avg_payout_pct_target_at_or_above_100": _r(above["payout_pct_of_target"].mean()),
    }


ATT_BUCKETS = [0, 0.5, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, np.inf]
ATT_LABELS = ["<50%", "50-75%", "75-90%", "90-100%", "100-110%", "110-125%", "125-150%", ">=150%"]


def attainment_distribution(summary: pd.DataFrame) -> dict:
    s = summary[summary["role"].isin(IC_ROLES)]["attainment_ytd"].dropna().astype(float)
    buckets = pd.cut(s, ATT_BUCKETS, labels=ATT_LABELS, right=False).value_counts().reindex(ATT_LABELS, fill_value=0)
    sorted_att = np.sort(s.to_numpy())
    n = len(sorted_att)
    gini = float((2 * np.arange(1, n + 1) - n - 1).dot(sorted_att) / (n * sorted_att.sum())) if n else float("nan")
    return {
        "n_reps": int(n),
        "median_attainment": _r(s.median()),
        "mean_attainment": _r(s.mean()),
        "p10_attainment": _r(s.quantile(0.10)),
        "p90_attainment": _r(s.quantile(0.90)),
        "pct_reps_at_or_above_quota": _r((s >= 1.0).mean()),
        "pct_reps_below_threshold_50": _r((s < 0.5).mean()),
        "gini_attainment": _r(gini),
        "buckets": {k: int(v) for k, v in buckets.items()},
    }


def leakage_and_outliers(
    lines: pd.DataFrame, summary: pd.DataFrame, inputs: EngineInputs, plans: PlanBook, con: duckdb.DuckDBPyConnection
) -> dict:
    total = float(lines["amount_usd"].sum())
    gov = plans.governance
    below = summary[(summary["attainment_ytd"] < 0.5) & summary["role"].isin(IC_ROLES)]
    paid_below = float(
        lines[lines["rep_id"].isin(below["rep_id"]) & lines["line_type"].isin(QUOTA_LINE_TYPES)]["amount_usd"].sum()
    )
    house = con.execute(
        "SELECT sum(amount_usd_plan) FILTER (WHERE NOT outside_clawback_window), "
        "sum(amount_usd_plan) FILTER (WHERE outside_clawback_window) "
        "FROM gold.credit_ledger WHERE credit_type = 'PRIMARY' AND rep_id = 'HOUSE'"
    ).fetchall()[0]
    fx = con.execute("SELECT sum(amount_usd_plan) - sum(amount_usd_actual) FROM silver.invoice_lines").fetchall()[0][0]
    returns = con.execute(
        "SELECT credit_reason, count(*) AS n, sum(amount_usd_plan) AS usd FROM gold.credit_ledger "
        "WHERE credit_type = 'PRIMARY' AND line_type = 'CREDIT' GROUP BY 1 ORDER BY 1"
    ).df()
    ic = summary[summary["role"].isin(IC_ROLES)].copy()
    z = (ic["payout_pct_of_target"] - ic["payout_pct_of_target"].mean()) / ic["payout_pct_of_target"].std(ddof=0)
    ic["z"] = z
    outliers = ic[ic["z"].abs() >= 2.0].sort_values("z", ascending=False)
    # windfall: one sale worth more than X% of the rep's annual quota
    led = inputs.ledger[(inputs.ledger["credit_type"] == "PRIMARY") & (inputs.ledger["line_type"] == "INVOICE")]
    annual_quota = inputs.quotas.groupby("rep_id")["quota_usd"].sum()
    led = led.assign(annual_quota=led["rep_id"].map(annual_quota))
    windfalls = led[led["amount_usd_plan"] > gov.windfall_pct_of_annual_quota * led["annual_quota"]]
    by_type = lines.groupby("line_type")["amount_usd"].sum()
    return {
        "total_payout_usd": _r(total, 0),
        "spiff_cost_usd": _r(by_type.get("SPIFF", 0.0) + by_type.get("SPIFF_CLAWBACK", 0.0), 0),
        "draw_topups_usd": _r(by_type.get("DRAW", 0.0), 0),
        "clawbacks_usd": _r(by_type.get("CLAWBACK", 0.0) + by_type.get("SPIFF_CLAWBACK", 0.0), 0),
        "overlay_specialist_cost_usd": _r(summary.loc[summary["role"] == "SPECIALIST", "payout_usd"].sum(), 0),
        "quota_payout_to_reps_below_threshold_usd": _r(paid_below, 0),
        "house_revenue_vacancy_usd": _r(house[0] or 0.0, 0),
        "house_revenue_late_credits_outside_window_usd": _r(house[1] or 0.0, 0),
        "constant_currency_gap_usd": _r(fx or 0.0, 0),
        "credits_by_reason": [
            {"reason": r.credit_reason, "n_lines": int(r.n), "usd": _r(r.usd, 0)} for r in returns.itertuples()
        ],
        "payout_outliers_z2": [
            {
                "rep_id": r.rep_id,
                "role": r.role,
                "attainment": _r(r.attainment_ytd),
                "payout_pct_of_target": _r(r.payout_pct_of_target),
                "z": _r(r.z, 2),
            }
            for r in outliers.itertuples()
        ],
        "windfall_lines": int(len(windfalls)),
        "windfall_usd": _r(windfalls["amount_usd_plan"].sum(), 0),
    }


def quota_fairness(summary: pd.DataFrame, con: duckdb.DuckDBPyConnection) -> dict:
    year = YEAR_START.year
    terr = con.execute(
        f"""
        WITH pot AS (
            SELECT al.territory_id, sum(a.annual_potential_usd * coalesce(s.split_pct, 1.0)) AS potential_usd
            FROM silver.account_alignments al JOIN silver.accounts a USING (account_id)
            LEFT JOIN silver.split_rules s ON s.account_id = al.account_id AND s.territory_id = al.territory_id
            WHERE DATE '{year}-01-01' BETWEEN al.effective_start AND al.effective_end
            GROUP BY 1
            UNION ALL
            SELECT s.territory_id, sum(a.annual_potential_usd * s.split_pct)
            FROM silver.split_rules s JOIN silver.accounts a USING (account_id)
            JOIN silver.account_alignments al ON al.account_id = s.account_id AND al.territory_id <> s.territory_id
            GROUP BY 1
        ),
        q AS (SELECT territory_id, sum(quota_usd) AS quota_usd FROM silver.quotas
              WHERE quota_type = 'TERRITORY' GROUP BY 1),
        cr AS (SELECT territory_id, sum(amount_usd_plan) AS credit_usd FROM gold.credit_ledger
               WHERE credit_type = 'PRIMARY' GROUP BY 1)
        SELECT t.territory_id, t.area_id, t.territory_type, sum(pot.potential_usd) AS potential_usd,
               any_value(q.quota_usd) AS quota_usd, any_value(cr.credit_usd) AS credit_usd
        FROM silver.territories t JOIN pot USING (territory_id) JOIN q USING (territory_id) JOIN cr USING (territory_id)
        GROUP BY ALL
        """
    ).df()
    terr["quota_to_potential"] = terr["quota_usd"] / terr["potential_usd"]
    terr["territory_attainment"] = terr["credit_usd"] / terr["quota_usd"]
    # index within area so market-size differences between countries are neutralised
    terr["quota_index"] = terr["quota_to_potential"] / terr.groupby("area_id")["quota_to_potential"].transform("median")
    corr = float(terr["quota_index"].rank().corr(terr["territory_attainment"].rank()))
    cv = float(terr["quota_to_potential"].std() / terr["quota_to_potential"].mean())
    tough = terr.sort_values("quota_index", ascending=False).head(3)
    easy = terr.sort_values("quota_index").head(3)
    return {
        "n_territories": len(terr),
        "quota_to_potential_cv": _r(cv),
        "spearman_quota_index_vs_attainment": _r(corr),
        "pct_territories_quota_index_gt_1_15": _r((terr["quota_index"] > 1.15).mean()),
        "toughest_quotas": [
            {
                "territory_id": r.territory_id,
                "quota_index": _r(r.quota_index, 3),
                "attainment": _r(r.territory_attainment, 3),
            }
            for r in tough.itertuples()
        ],
        "easiest_quotas": [
            {
                "territory_id": r.territory_id,
                "quota_index": _r(r.quota_index, 3),
                "attainment": _r(r.territory_attainment, 3),
            }
            for r in easy.itertuples()
        ],
    }


# --------------------------------------------------------------------------- forecast


def project_inputs(inputs: EngineInputs, as_of: date) -> EngineInputs:
    """Point-in-time inputs plus projected credits for the rest of the year.

    Each rep's remaining quarters are projected at their YTD attainment pace applied to the
    remaining quota (quota phasing carries the seasonality), keeping their YTD product mix.
    """
    cut = inputs.cut(as_of)
    last_q = max(q for q in QUARTERS if quarter_end(q) <= as_of)
    led = cut.ledger
    projected = []
    quotas = inputs.quotas
    for (rep_id, ctype), g in led.groupby(["rep_id", "credit_type"]):
        ytd = float(g["amount_usd_plan"].sum())
        rq = quotas[quotas["rep_id"] == rep_id]
        ytd_quota = float(rq.loc[rq["quarter"] <= last_q, "quota_usd"].sum())
        if ytd_quota <= 0 or ytd <= 0:
            continue
        pace = ytd / ytd_quota
        mix = g.groupby(["product_category", "product_family"])["amount_usd_plan"].sum() / ytd
        for q in range(last_q + 1, 5):
            qq = float(rq.loc[rq["quarter"] == q, "quota_usd"].sum())
            for (cat, fam), share in mix.items():
                projected.append(
                    {
                        "credit_id": f"PROJ-{rep_id}-{ctype}-{q}-{cat}-{fam}",
                        "invoice_line_id": f"PROJ-{rep_id}-{q}",
                        "original_invoice_line_id": None,
                        "line_type": "PROJECTION",
                        "credit_reason": None,
                        "account_id": None,
                        "product_family": fam,
                        "product_category": cat,
                        "territory_id": None,
                        "rep_id": rep_id,
                        "credit_type": ctype,
                        "credit_pct": 1.0,
                        "invoice_date": quarter_end(q),
                        "crediting_date": quarter_end(q) - pd.Timedelta(days=45),
                        "quarter": q,
                        "posting_quarter": q,
                        "amount_usd_plan": pace * qq * float(share),
                        "amount_usd_actual": pace * qq * float(share),
                    }
                )
    proj = pd.DataFrame(projected, columns=led.columns)
    proj["crediting_date"] = [d if isinstance(d, date) else d.date() for d in proj["crediting_date"]]
    ledger = pd.concat([led, proj], ignore_index=True)
    return EngineInputs(
        inputs.reps,
        ledger,
        inputs.quotas,
        inputs.mbo,
        inputs.fx_monthly,
        inputs.fx_plan,
        YEAR_END,
        {"projected_from": as_of.isoformat()},
    )


def forecast_liability(
    plans: PlanBook, inputs: EngineInputs, as_of: date, actual_lines: pd.DataFrame | None = None
) -> dict:
    cut_lines = run_engine(plans, inputs.cut(as_of))
    paid = float(cut_lines["amount_usd"].sum())
    proj_lines = run_engine(plans, project_inputs(inputs, as_of))
    projected_total = float(proj_lines["amount_usd"].sum())
    out = {
        "as_of": as_of.isoformat(),
        "paid_to_date_usd": _r(paid, 0),
        "projected_annual_payout_usd": _r(projected_total, 0),
        "projected_remaining_liability_usd": _r(projected_total - paid, 0),
        "method": "YTD attainment pace x remaining phased quota, YTD product mix, full plan mechanics re-run",
    }
    if actual_lines is not None:
        actual_total = float(actual_lines["amount_usd"].sum())
        actual_remaining = actual_total - paid
        out.update(
            {
                "actual_annual_payout_usd": _r(actual_total, 0),
                "actual_remaining_liability_usd": _r(actual_remaining, 0),
                "forecast_error_pct_of_remaining": _r((projected_total - actual_total) / actual_remaining * 100, 2),
                "forecast_error_pct_of_annual": _r((projected_total - actual_total) / actual_total * 100, 2),
            }
        )
    return out


# --------------------------------------------------------------------------- what-if


@dataclass
class Scenario:
    name: str = "scenario"
    accelerator_scale: float = 1.0  # scales the factor gained above 100% attainment
    payout_cap: float | None = None  # clamp the maximum payout factor
    threshold: float | None = None  # raise the payout threshold (first curve point) to this attainment
    mix_overrides: dict[str, float] = field(default_factory=dict)
    spiffs_enabled: bool = True


def apply_scenario(plans: PlanBook, sc: Scenario) -> PlanBook:
    new = plans.copy_deep()
    for plan in new.plans.values():
        for comp in plan.quota_components:
            pts = [(a, f) for a, f in comp.curve]
            pts = [(a, 1.0 + (f - 1.0) * sc.accelerator_scale if a > 1.0 else f) for a, f in pts]
            if sc.threshold is not None:
                a0, f0 = pts[0]
                if a0 < sc.threshold < pts[1][0]:  # raise only; plans already above are untouched
                    pts[0] = (sc.threshold, f0)
            if sc.payout_cap is not None:
                pts = [(a, min(f, sc.payout_cap)) for a, f in pts]
            # keep the curve non-decreasing after scaling
            for i in range(1, len(pts)):
                pts[i] = (pts[i][0], max(pts[i][1], pts[i - 1][1]))
            comp.curve = pts
            for cat, m in sc.mix_overrides.items():
                if comp.product_mix or plan.id in ("AE_CORE", "KAM_STRATEGIC"):
                    comp.product_mix[cat] = m
    if not sc.spiffs_enabled:
        new.spiffs = []
    return PlanBook.model_validate(new.model_dump())


def what_if(
    plans: PlanBook,
    inputs: EngineInputs,
    scenarios: list[Scenario],
    baseline: pd.DataFrame | None = None,
    revenue_usd: float | None = None,
) -> list[dict]:
    base = baseline if baseline is not None else run_engine(plans, inputs)
    base_total = float(base["amount_usd"].sum())
    out = []
    for sc in scenarios:
        lines = run_engine(apply_scenario(plans, sc), inputs)
        total = float(lines["amount_usd"].sum())
        role = lines.groupby("role")["amount_usd"].sum() - base.groupby("role")["amount_usd"].sum()
        row = {
            "scenario": sc.name,
            "total_payout_usd": _r(total, 0),
            "delta_vs_baseline_usd": _r(total - base_total, 0),
            "delta_pct": _r((total - base_total) / base_total * 100, 2),
            "delta_by_role_usd": {k: _r(v, 0) for k, v in role.fillna(0).items()},
        }
        if revenue_usd:
            row["incentive_cos_pct"] = _r(total / revenue_usd * 100, 3)
        out.append(row)
    return out


DEFAULT_SCENARIOS = [
    Scenario("accelerators +50%", accelerator_scale=1.5),
    Scenario("accelerators -50%", accelerator_scale=0.5),
    Scenario("cap payout factor at 1.8x", payout_cap=1.8),
    Scenario("threshold raised to 70%", threshold=0.70),
    Scenario(
        "flatten product mix (all 1.0)",
        mix_overrides={"REAGENT": 1.0, "INSTRUMENT": 1.0, "SERVICE": 1.0, "SOFTWARE": 1.0},
    ),
    Scenario("no SPIFFs", spiffs_enabled=False),
]
