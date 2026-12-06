"""Comp engine: crediting outputs + plan book -> auditable payout lines.

Mechanics (all driven by ``conf/plans.yaml``):

* **Attainment** = product-mix-weighted credit / prorated quota, year to date, measured in
  USD at fixed plan FX rates (constant currency, so reps carry no FX risk).
* **Payout curve**: piecewise-linear factor with threshold, accelerators, decelerators and
  a cap (``curve_factor``).
* **Quarterly advance + annual true-up**: each quarter pays
  ``target_ytd x factor_ytd - paid_to_date`` with the factor limited to ``advance_cap``;
  the Q4 true-up (or the final settlement on termination) applies the full curve.
  A negative quarterly result is carried forward; a negative settlement is a clawback.
* **Returns / cancellations** reverse credit against the original sale inside the clawback
  window (handled in the gold crediting ledger), so they flow through the YTD netting.
* **Proration**: targets and quotas are prorated by days in plan / days in territory.
* **Draws** for new hires: a guaranteed minimum per quarter, recoverable or not.
* **MBOs** settle at year end (forfeited when the plan requires being active at year end).
* **SPIFFs**: per-unit or % of revenue, with clawback when a qualifying order is cancelled.

Every payout line carries the inputs that produced it (audit trail) plus the plan version.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date

import duckdb
import pandas as pd

from salescomp360.config import DAYS_IN_YEAR, QUARTERS, YEAR_END, YEAR_START, overlap_days, quarter_end, quarter_start
from salescomp360.plans import Component, Plan, PlanBook

# --------------------------------------------------------------------------- pure math


def curve_factor(attainment: float | None, curve: list[tuple[float, float]]) -> float:
    """Payout factor for an attainment on a piecewise-linear curve.

    Below the first point (threshold) -> 0. Between points -> linear interpolation.
    Beyond the last point -> flat at the last factor (cap).
    """
    if attainment is None or not curve or attainment < curve[0][0]:
        return 0.0
    if attainment >= curve[-1][0]:
        return float(curve[-1][1])
    for (a0, f0), (a1, f1) in zip(curve, curve[1:], strict=False):
        if a0 <= attainment <= a1:
            return float(f0 + (f1 - f0) * (attainment - a0) / (a1 - a0))
    return float(curve[-1][1])  # pragma: no cover - unreachable for a validated curve


def proration(start: date, end: date, period_start: date, period_end: date, basis_days: int = DAYS_IN_YEAR) -> float:
    """Fraction of ``basis_days`` covered by [start, end] within the period."""
    return overlap_days(start, end, period_start, period_end) / basis_days


@dataclass
class QuarterInput:
    quarter: int
    target_ytd: float  # local currency
    attainment_ytd: float | None
    draw_guarantee: float = 0.0  # local currency, for this quarter only
    settlement: bool = False  # Q4 true-up or final settlement on termination


@dataclass
class QuarterResult:
    quarter: int
    factor: float
    factor_uncapped: float
    earned_ytd: float
    paid_prior: float
    incremental: float
    commission: float
    draw_topup: float
    carry_forward: float


def settle_component(
    quarters: list[QuarterInput],
    curve: list[tuple[float, float]],
    advance_cap: float = 1.0,
    draw_type: str | None = None,
) -> list[QuarterResult]:
    """YTD-cumulative settlement of one quota component across quarters."""
    paid_for_netting = 0.0
    out: list[QuarterResult] = []
    for qi in quarters:
        full = curve_factor(qi.attainment_ytd, curve)
        factor = full if qi.settlement else min(full, advance_cap)
        earned = qi.target_ytd * factor
        incremental = earned - paid_for_netting
        if qi.draw_guarantee > 0:
            commission = max(incremental, 0.0)
            payout = max(incremental, qi.draw_guarantee)
        else:
            commission = incremental if qi.settlement else max(incremental, 0.0)
            payout = commission
        draw_topup = payout - commission
        paid_prior = paid_for_netting
        paid_for_netting += payout if draw_type == "recoverable" else commission
        out.append(
            QuarterResult(
                quarter=qi.quarter,
                factor=factor,
                factor_uncapped=full,
                earned_ytd=earned,
                paid_prior=paid_prior,
                incremental=incremental,
                commission=commission,
                draw_topup=draw_topup,
                carry_forward=max(paid_for_netting - earned, 0.0) if not qi.settlement else 0.0,
            )
        )
        if qi.settlement:
            break
    return out


def mix_weighted_credit(credits: pd.DataFrame, component: Component) -> float:
    """Sum of credit (USD @ plan) weighted by the component's product-mix multipliers."""
    if credits.empty:
        return 0.0
    weights = credits["product_category"].map(lambda c: component.mix(c))
    return float((credits["amount_usd_plan"] * weights).sum())


# --------------------------------------------------------------------------- inputs


@dataclass
class EngineInputs:
    reps: pd.DataFrame  # gold.dim_rep
    ledger: pd.DataFrame  # gold.credit_ledger (rep-level rows)
    quotas: pd.DataFrame  # gold.rep_quarter_quota
    mbo: pd.DataFrame  # silver.mbo_scores
    fx_monthly: pd.DataFrame  # silver.fx_rates_monthly
    fx_plan: pd.DataFrame  # silver.fx_rates_plan
    as_of: date = YEAR_END
    meta: dict = field(default_factory=dict)

    def cut(self, as_of: date) -> EngineInputs:
        """Point-in-time view: only transactions posted on or before ``as_of``."""
        led = self.ledger[self.ledger["invoice_date"] <= as_of]
        return EngineInputs(self.reps, led, self.quotas, self.mbo, self.fx_monthly, self.fx_plan, as_of, self.meta)

    @property
    def fingerprint(self) -> str:
        h = hashlib.sha256()
        h.update(str(len(self.ledger)).encode())
        h.update(f"{self.ledger['amount_usd_plan'].sum():.2f}".encode())
        h.update(f"{self.quotas['quota_usd'].sum():.2f}".encode())
        h.update(self.as_of.isoformat().encode())
        return h.hexdigest()[:12]


def _to_date(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s).dt.date


def load_inputs(con: duckdb.DuckDBPyConnection) -> EngineInputs:
    reps = con.execute("SELECT * FROM gold.dim_rep ORDER BY rep_id").df()
    for col in ("hire_date", "termination_date", "plan_start", "plan_end"):
        reps[col] = [None if pd.isna(v) else pd.Timestamp(v).date() for v in reps[col]]
    ledger = con.execute(
        "SELECT credit_id, invoice_line_id, original_invoice_line_id, line_type, credit_reason, account_id, "
        "product_family, product_category, territory_id, rep_id, credit_type, credit_pct, invoice_date, "
        "crediting_date, quarter, posting_quarter, amount_usd_plan, amount_usd_actual "
        "FROM gold.credit_ledger WHERE rep_id <> 'HOUSE'"
    ).df()
    for col in ("invoice_date", "crediting_date"):
        ledger[col] = _to_date(ledger[col])
    quotas = con.execute("SELECT * FROM gold.rep_quarter_quota").df()
    mbo = con.execute("SELECT * FROM silver.mbo_scores").df()
    fx_m = con.execute("SELECT * FROM silver.fx_rates_monthly").df()
    fx_m["month"] = _to_date(fx_m["month"])
    fx_p = con.execute("SELECT * FROM silver.fx_rates_plan").df()
    return EngineInputs(reps, ledger, quotas, mbo, fx_m, fx_p)


# --------------------------------------------------------------------------- orchestration

LINE_COLUMNS = [
    "line_id",
    "calc_run_id",
    "plan_version",
    "rep_id",
    "rep_name",
    "role",
    "plan_id",
    "component",
    "line_type",
    "quarter",
    "period",
    "currency",
    "target_ytd_local",
    "credit_ytd_usd",
    "quota_ytd_usd",
    "attainment_ytd",
    "payout_factor",
    "earned_ytd_local",
    "paid_prior_local",
    "amount_local",
    "fx_rate_payment",
    "amount_usd",
    "explanation",
    "audit_inputs",
]


def _line_id(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


class CompEngine:
    def __init__(self, plans: PlanBook, inputs: EngineInputs):
        self.plans = plans
        self.inputs = inputs
        self.plan_fx = dict(zip(inputs.fx_plan["currency"], inputs.fx_plan["rate_per_usd"], strict=True))
        self.fx_month = {
            (c, m): r for c, m, r in inputs.fx_monthly[["currency", "month", "rate_per_usd"]].itertuples(index=False)
        }
        self.mbo = dict(zip(inputs.mbo["rep_id"], inputs.mbo["mbo_score"], strict=True))
        self.run_id = _line_id(plans.version, inputs.fingerprint)[:12]
        self.credit_by_rep = {k: g for k, g in inputs.ledger.groupby("rep_id")}
        self.quota_by_rep = {
            k: dict(zip(g["quarter"], g["quota_usd"], strict=True)) for k, g in inputs.quotas.groupby("rep_id")
        }

    # -- helpers -------------------------------------------------------------
    def payment_fx(self, currency: str, quarter: int) -> float:
        qe = quarter_end(quarter)
        return float(self.fx_month.get((currency, date(qe.year, qe.month, 1)), self.plan_fx[currency]))

    def _last_quarter(self) -> int:
        return max(q for q in QUARTERS if quarter_start(q) <= self.inputs.as_of)

    def _line(
        self,
        rep: pd.Series,
        component: str,
        line_type: str,
        quarter: int,
        amount_local: float,
        explanation: str,
        **audit: object,
    ) -> dict:
        fx = self.payment_fx(rep["currency"], quarter)
        return {
            "line_id": _line_id(self.run_id, rep["rep_id"], component, line_type, quarter),
            "calc_run_id": self.run_id,
            "plan_version": self.plans.version,
            "rep_id": rep["rep_id"],
            "rep_name": rep["rep_name"],
            "role": rep["role"],
            "plan_id": rep["plan_id"],
            "component": component,
            "line_type": line_type,
            "quarter": quarter,
            "period": f"{YEAR_START.year}-Q{quarter}",
            "currency": rep["currency"],
            "target_ytd_local": round(float(audit.get("target_ytd_local", 0.0)), 2),
            "credit_ytd_usd": round(float(audit.get("credit_ytd_usd", 0.0)), 2),
            "quota_ytd_usd": round(float(audit.get("quota_ytd_usd", 0.0)), 2),
            "attainment_ytd": audit.get("attainment_ytd"),
            "payout_factor": round(float(audit.get("payout_factor", 0.0)), 6),
            "earned_ytd_local": round(float(audit.get("earned_ytd_local", 0.0)), 2),
            "paid_prior_local": round(float(audit.get("paid_prior_local", 0.0)), 2),
            "amount_local": round(amount_local, 2),
            "fx_rate_payment": fx,
            "amount_usd": round(amount_local / fx, 2),
            "explanation": explanation,
            "audit_inputs": json.dumps({k: v for k, v in audit.items() if k != "explanation"}, default=str),
        }

    # -- components ----------------------------------------------------------
    def _quota_component(
        self,
        rep: pd.Series,
        plan: Plan,
        comp: Component,
        settle_q: int | None,
        last_q: int,
        draw_by_q: dict[int, float],
    ) -> list[dict]:
        credits = self.credit_by_rep.get(rep["rep_id"], pd.DataFrame(columns=self.inputs.ledger.columns))
        credits = credits[credits["credit_type"] == comp.measure]
        quotas = self.quota_by_rep.get(rep["rep_id"], {})
        ti = float(rep["annual_target_incentive_local"])
        q_inputs, audit_by_q = [], {}
        for q in QUARTERS:
            if q > last_q or (settle_q is not None and q > settle_q):
                break
            if quarter_end(q) < rep["plan_start"]:
                continue
            # period-close semantics: quarter q only sees transactions posted by its close date;
            # late credits (returns/cancellations) land in the next close via the YTD netting
            posted = credits[(credits["quarter"] <= q) & (credits["invoice_date"] <= quarter_end(q))]
            ytd_credit = mix_weighted_credit(posted, comp)
            ytd_quota = sum(v for k, v in quotas.items() if k <= q)
            att = ytd_credit / ytd_quota if ytd_quota > 0 else None
            target = ti * comp.weight * proration(rep["plan_start"], rep["plan_end"], YEAR_START, quarter_end(q))
            q_inputs.append(QuarterInput(q, target, att, draw_by_q.get(q, 0.0), settlement=(q == settle_q)))
            audit_by_q[q] = {
                "credit_ytd_usd": ytd_credit,
                "quota_ytd_usd": ytd_quota,
                "target_ytd_local": target,
                "attainment_ytd": None if att is None else round(att, 6),
            }
        lines = []
        draw_type = plan.draw.type if plan.draw else None
        for r in settle_component(q_inputs, comp.curve, comp.advance_cap, draw_type):
            a = audit_by_q[r.quarter]
            att_txt = "n/a" if a["attainment_ytd"] is None else f"{a['attainment_ytd']:.1%}"
            settle = r.quarter == settle_q
            kind = "TRUE_UP" if settle else "ADVANCE"
            capped = " (advance capped)" if r.factor < r.factor_uncapped else ""
            expl = (
                f"{kind} {comp.id}: YTD attainment {att_txt} -> factor {r.factor:.3f}{capped}; earned YTD "
                f"{r.earned_ytd:,.0f} minus paid {r.paid_prior:,.0f} = {r.incremental:,.0f} {rep['currency']}"
            )
            common = dict(
                a,
                payout_factor=r.factor,
                earned_ytd_local=r.earned_ytd,
                paid_prior_local=r.paid_prior,
                factor_uncapped=r.factor_uncapped,
                curve=comp.curve,
                advance_cap=comp.advance_cap,
                product_mix=comp.product_mix,
                measure=comp.measure,
            )
            line_type = "CLAWBACK" if (settle and r.commission < 0) else kind
            lines.append(self._line(rep, comp.id, line_type, r.quarter, r.commission, expl, **common))
            if r.draw_topup > 0:
                lines.append(
                    self._line(
                        rep,
                        comp.id,
                        "DRAW",
                        r.quarter,
                        r.draw_topup,
                        f"{plan.draw.type.replace('_', '-')} draw top-up to guaranteed "
                        f"{draw_by_q[r.quarter]:,.0f} {rep['currency']}",
                        **common,
                    )
                )
            if r.carry_forward > 0:
                lines[-1]["explanation"] += f"; {r.carry_forward:,.0f} carried forward against future earnings"
        return lines

    def _mbo(self, rep: pd.Series, comp: Component, settle_q: int) -> list[dict]:
        score = float(self.mbo.get(rep["rep_id"], 0.0))
        frac = proration(rep["plan_start"], rep["plan_end"], YEAR_START, YEAR_END)
        target = float(rep["annual_target_incentive_local"]) * comp.weight * frac
        terminated = rep["plan_end"] < YEAR_END
        if terminated and comp.requires_active_at_year_end:
            amount, expl = 0.0, "MBO forfeited: plan requires being active at year end"
        else:
            amount = target * min(score, comp.score_cap)
            expl = f"MBO score {score:.2f} (cap {comp.score_cap}) x prorated target {target:,.0f} {rep['currency']}"
        return [
            self._line(
                rep,
                comp.id,
                "MBO",
                settle_q,
                amount,
                expl,
                target_ytd_local=target,
                payout_factor=min(score, comp.score_cap),
                mbo_score=score,
                proration=frac,
            )
        ]

    def _spiffs(self, rep: pd.Series, last_q: int) -> list[dict]:
        lines = []
        credits = self.credit_by_rep.get(rep["rep_id"])
        if credits is None:
            return lines
        prim = credits[credits["credit_type"] == "PRIMARY"]
        fx_plan = self.plan_fx[rep["currency"]]
        for sp in self.plans.spiffs:
            if rep["plan_id"] not in sp.eligible_plans:
                continue
            in_window = prim[(prim["crediting_date"] >= sp.start) & (prim["crediting_date"] <= sp.end)]
            if sp.product_category:
                in_window = in_window[in_window["product_category"] == sp.product_category]
            if sp.product_family:
                in_window = in_window[in_window["product_family"] == sp.product_family]
            by_q: dict[int, float] = {}
            if sp.kind == "per_unit":
                sales = in_window[in_window["line_type"] == "INVOICE"].sort_values("invoice_date")
                units_left = float(sp.max_units_per_rep or 1e9)
                qualified: dict[str, float] = {}
                for row in sales.itertuples():
                    u = min(float(row.credit_pct), units_left)
                    if u <= 0:
                        break
                    units_left -= u
                    qualified[row.invoice_line_id] = u
                    by_q[row.posting_quarter] = by_q.get(row.posting_quarter, 0.0) + u * sp.amount_usd
                if sp.clawback_on_cancel and qualified:
                    cancels = in_window[
                        (in_window["line_type"] == "CREDIT")
                        & (in_window["credit_reason"] == "CANCELLATION")
                        & (in_window["original_invoice_line_id"].isin(list(qualified)))
                    ]
                    for row in cancels.itertuples():
                        u = qualified[row.original_invoice_line_id]
                        by_q[-row.posting_quarter] = by_q.get(-row.posting_quarter, 0.0) - u * sp.amount_usd
            else:
                for q, amt in in_window.groupby("posting_quarter")["amount_usd_plan"].sum().items():
                    by_q[int(q)] = float(amt) * sp.rate
            for q, usd in sorted(by_q.items(), key=lambda kv: (abs(kv[0]), kv[0] < 0)):
                quarter = abs(q)
                if quarter > last_q or abs(usd) < 0.005:
                    continue
                clawback = q < 0 or usd < 0
                kind = "SPIFF_CLAWBACK" if clawback else "SPIFF"
                expl = (
                    f"{sp.name}: {'clawback of ' if clawback else ''}{abs(usd):,.0f} USD "
                    f"converted at plan rate {fx_plan:g}"
                )
                line = self._line(rep, sp.id, kind, quarter, usd * fx_plan, expl, spiff=sp.id, amount_usd_basis=usd)
                line["line_id"] = _line_id(line["line_id"], q)
                lines.append(line)
        return lines

    # -- public --------------------------------------------------------------
    def rep_lines(self, rep: pd.Series) -> list[dict]:
        plan = self.plans.plans[rep["plan_id"]]
        last_q = self._last_quarter()
        terminated = rep["plan_end"] < YEAR_END
        settle_q = min(4, (rep["plan_end"].month - 1) // 3 + 1) if terminated else 4
        settle_q_eff = None if settle_q > last_q else settle_q
        draw_by_q: dict[int, float] = {}
        new_hire = rep["hire_date"] is not None and rep["hire_date"] >= YEAR_START
        if plan.draw and new_hire:
            ds = rep["plan_start"]
            m = ds.month - 1 + plan.draw.months
            de = date(ds.year + m // 12, m % 12 + 1, min(ds.day, 28)) if m < 12 else YEAR_END
            quota_weight = sum(c.weight for c in plan.quota_components)
            for q in QUARTERS:
                days = overlap_days(ds, de, quarter_start(q), quarter_end(q))
                if days:
                    draw_by_q[q] = (
                        float(rep["annual_target_incentive_local"])
                        * quota_weight
                        * plan.draw.pct_of_target
                        * days
                        / DAYS_IN_YEAR
                    )
        lines: list[dict] = []
        for comp in plan.quota_components:
            lines += self._quota_component(rep, plan, comp, settle_q_eff, last_q, draw_by_q)
        if plan.mbo and settle_q_eff is not None:
            lines += self._mbo(rep, plan.mbo, settle_q_eff)
        lines += self._spiffs(rep, min(last_q, settle_q))
        return lines

    def run(self) -> pd.DataFrame:
        rows: list[dict] = []
        for _, rep in self.inputs.reps.iterrows():
            rows += self.rep_lines(rep)
        return pd.DataFrame(rows, columns=LINE_COLUMNS)


def run_engine(plans: PlanBook, inputs: EngineInputs) -> pd.DataFrame:
    return CompEngine(plans, inputs).run()
