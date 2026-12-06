"""Governance: SOX-style controls, rep statements (HTML/CSV) and a dispute workflow.

Controls are detective checks over the calculation run. Each returns PASS or EXCEPTION
with the offending records, so a comp admin can clear them before payroll.
"""

from __future__ import annotations

import html
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pandas as pd

from salescomp360.config import COMPANY, YEAR_END, YEAR_START
from salescomp360.engine import EngineInputs, proration, run_engine
from salescomp360.plans import PlanBook

# --------------------------------------------------------------------------- controls


@dataclass
class ControlResult:
    control_id: str
    name: str
    objective: str
    status: str  # PASS | EXCEPTION
    n_exceptions: int = 0
    exceptions: list = field(default_factory=list)


def _ctrl(cid: str, name: str, objective: str, exceptions: list) -> ControlResult:
    return ControlResult(cid, name, objective, "EXCEPTION" if exceptions else "PASS", len(exceptions), exceptions[:25])


def run_controls(
    lines: pd.DataFrame, inputs: EngineInputs, plans: PlanBook, con: duckdb.DuckDBPyConnection, dq: dict | None = None
) -> dict:
    reps = inputs.reps.set_index("rep_id")
    paid_reps = set(lines.loc[lines["amount_local"] != 0, "rep_id"])
    results: list[ControlResult] = []

    acks = con.execute("SELECT rep_id, plan_id FROM silver.plan_acknowledgements").df()
    acked = set(zip(acks["rep_id"], acks["plan_id"], strict=True))
    missing = [
        {"rep_id": r, "plan_id": reps.at[r, "plan_id"]}
        for r in sorted(paid_reps)
        if (r, reps.at[r, "plan_id"]) not in acked
    ]
    results.append(
        _ctrl(
            "C01",
            "Signed plan acknowledgement before payout",
            "Every paid rep has e-signed the plan document they are paid on",
            missing,
        )
    )

    gov = plans.governance
    quota = lines[lines["line_type"].isin(["ADVANCE", "TRUE_UP", "CLAWBACK", "DRAW"])]
    earned = quota.groupby("rep_id")["amount_local"].sum()
    over_cap = []
    for rep_id, amt in earned.items():
        r = reps.loc[rep_id]
        ti = r["annual_target_incentive_local"] * proration(r["plan_start"], r["plan_end"], YEAR_START, YEAR_END)
        if ti > 0 and amt / ti > gov.max_payout_multiple_of_target:
            over_cap.append({"rep_id": rep_id, "multiple_of_target": round(amt / ti, 3)})
    results.append(
        _ctrl(
            "C02",
            "Payout cap",
            f"Quota-based earnings <= {gov.max_payout_multiple_of_target}x prorated target incentive",
            over_cap,
        )
    )

    recon = con.execute(
        "SELECT round((SELECT sum(amount_usd_plan) FROM gold.credit_ledger WHERE credit_type = 'PRIMARY') "
        "- (SELECT sum(amount_usd_plan) FROM silver.invoice_lines), 2)"
    ).fetchall()[0][0]
    results.append(
        _ctrl(
            "C03",
            "Crediting reconciliation",
            "Primary credits (incl. HOUSE) reconcile to net invoiced revenue",
            [] if abs(recon or 0) <= 5 else [{"difference_usd": recon}],
        )
    )

    after_term = []
    for row in lines.itertuples():
        term = reps.at[row.rep_id, "termination_date"]
        if term is not None and pd.notna(term) and row.quarter > (term.month - 1) // 3 + 1:
            after_term.append({"rep_id": row.rep_id, "quarter": row.quarter, "line_type": row.line_type})
    results.append(
        _ctrl(
            "C04",
            "No payouts after termination",
            "No payout line dated after the rep's final settlement quarter",
            after_term,
        )
    )

    sod = con.execute(
        "SELECT change_id, territory_id, quarter, requested_by FROM silver.quota_change_log "
        "WHERE requested_by = approved_by"
    ).df()
    results.append(
        _ctrl(
            "C05",
            "Segregation of duties on quota changes",
            "Quota changes are approved by someone other than the requester",
            sod.to_dict("records"),
        )
    )

    led = inputs.ledger[(inputs.ledger["credit_type"] == "PRIMARY") & (inputs.ledger["line_type"] == "INVOICE")]
    annual_quota = inputs.quotas.groupby("rep_id")["quota_usd"].sum()
    led = led.assign(share=led["amount_usd_plan"] / led["rep_id"].map(annual_quota))
    wf = led[led["share"] > gov.windfall_pct_of_annual_quota].sort_values("share", ascending=False)
    results.append(
        _ctrl(
            "C06",
            "Windfall deal review",
            f"Any single credited sale > {gov.windfall_pct_of_annual_quota:.0%} of annual quota is "
            "routed for management review",
            [
                {"rep_id": r.rep_id, "invoice_line_id": r.invoice_line_id, "pct_of_annual_quota": round(r.share, 3)}
                for r in wf.itertuples()
            ],
        )
    )

    rerun = run_engine(plans, inputs)

    def signature(df: pd.DataFrame) -> set[tuple]:
        return set(zip(df["line_id"], df["quarter"].astype(int), df["amount_local"].round(2), strict=True))

    stored, recalculated = signature(lines), signature(rerun)
    diffs = sorted({t[0] for t in stored ^ recalculated})
    results.append(
        _ctrl(
            "C07",
            "Recalculation reproducibility",
            "An independent re-run of the engine reproduces every line (id, period, amount)",
            [{"line_id": d} for d in diffs],
        )
    )

    untraced = lines[
        lines["plan_version"].isna()
        | lines["calc_run_id"].isna()
        | lines["audit_inputs"].isna()
        | ~lines["rep_id"].isin(inputs.reps["rep_id"])
    ]
    results.append(
        _ctrl(
            "C08",
            "Payout lineage",
            "Every payout line carries run id, plan version, inputs snapshot and a valid plan assignment",
            untraced[["line_id", "rep_id"]].to_dict("records"),
        )
    )

    fx_gaps = con.execute(
        "SELECT p.currency FROM silver.fx_rates_plan p LEFT JOIN silver.fx_rates_monthly m USING (currency) "
        "GROUP BY 1 HAVING count(m.month) < 12"
    ).df()
    results.append(
        _ctrl(
            "C09",
            "FX rate completeness",
            "Monthly actual FX rate exists for every pay currency",
            fx_gaps.to_dict("records"),
        )
    )

    if dq is not None:
        failed = [c for c in dq["checks"] if c["status"] == "fail"]
        results.append(
            _ctrl("C10", "Data quality gate", "All blocking data quality checks pass before calculation", failed)
        )

    return {
        "calc_run_id": str(lines["calc_run_id"].iloc[0]) if len(lines) else None,
        "plan_version": plans.version,
        "n_controls": len(results),
        "n_exceptions": sum(r.status == "EXCEPTION" for r in results),
        "controls": [asdict(r) for r in results],
    }


# --------------------------------------------------------------------------- statements


def statement_data(rep_id: str, lines: pd.DataFrame, summary: pd.DataFrame) -> dict:
    if rep_id not in set(summary["rep_id"]):
        raise KeyError(rep_id)
    s = summary.set_index("rep_id").loc[rep_id]
    rl = lines[lines["rep_id"] == rep_id].sort_values(["quarter", "component", "line_type"])
    by_q = rl.groupby("quarter")["amount_local"].sum()
    by_comp = rl.groupby("component")["amount_local"].sum()

    def f(v: object) -> float | None:
        return None if v is None or pd.isna(v) else float(v)

    return {
        "rep_id": rep_id,
        "rep_name": s["rep_name"],
        "role": s["role"],
        "plan_id": s["plan_id"],
        "area_id": s["area_id"],
        "region": s["region"],
        "currency": s["currency"],
        "plan_start": str(s["plan_start"]),
        "plan_end": str(s["plan_end"]),
        "annual_target_incentive_local": f(s["annual_target_incentive_local"]),
        "prorated_target_local": round(f(s["ti_prorated_local"]), 2),
        "attainment_ytd": f(s["attainment_ytd"]),
        "credit_ytd_usd": f(s["credit_ytd_usd"]),
        "quota_ytd_usd": f(s["quota_ytd_usd"]),
        "payout_factor": f(s["payout_factor"]),
        "total_payout_local": round(float(rl["amount_local"].sum()), 2),
        "total_payout_usd": round(float(rl["amount_usd"].sum()), 2),
        "payout_pct_of_target": f(s["payout_pct_of_target"]),
        "by_quarter_local": {f"Q{int(k)}": round(float(v), 2) for k, v in by_q.items()},
        "by_component_local": {k: round(float(v), 2) for k, v in by_comp.items()},
        "calc_run_id": str(rl["calc_run_id"].iloc[0]) if len(rl) else None,
        "plan_version": str(rl["plan_version"].iloc[0]) if len(rl) else None,
        "lines": [
            {k: (None if (isinstance(v, float) and pd.isna(v)) else v) for k, v in rec.items() if k != "audit_inputs"}
            for rec in rl.to_dict("records")
        ],
    }


def _money(v: float | None, ccy: str = "") -> str:
    return "-" if v is None else f"{v:,.2f} {ccy}".strip()


def render_statement_html(st: dict) -> str:
    e = html.escape
    ccy = st["currency"]
    att = "n/a" if st["attainment_ytd"] is None else f"{st['attainment_ytd']:.1%}"
    rows = "\n".join(
        f"<tr><td>{e(ln['period'])}</td><td>{e(ln['component'])}</td><td>{e(ln['line_type'])}</td>"
        f"<td class='num'>{_money(ln['amount_local'])}</td><td>{e(ln['explanation'])}</td>"
        f"<td class='mono'>{e(ln['line_id'])}</td></tr>"
        for ln in st["lines"]
    )
    quarters = "".join(f"<td class='num'>{_money(v)}</td>" for v in st["by_quarter_local"].values())
    qhead = "".join(f"<th>{e(k)}</th>" for k in st["by_quarter_local"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Incentive statement - {e(st["rep_name"])} - FY{YEAR_START.year}</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:32px;color:#1d2433}}
h1{{font-size:22px;margin:0}} .sub{{color:#5b6475;margin:4px 0 20px}}
.kpis{{display:flex;gap:16px;flex-wrap:wrap;margin-bottom:20px}}
.kpi{{border:1px solid #dde2ea;border-radius:8px;padding:10px 14px;min-width:150px}}
.kpi b{{display:block;font-size:18px}} table{{border-collapse:collapse;width:100%;font-size:13px;margin-bottom:18px}}
th,td{{border-bottom:1px solid #e6e9ef;padding:6px 8px;text-align:left;vertical-align:top}}
th{{background:#f4f6f9}} .num{{text-align:right;white-space:nowrap}} .mono{{font-family:monospace;color:#7a8291}}
footer{{color:#7a8291;font-size:12px;margin-top:24px}}
@media print{{body{{margin:12mm}}}}
</style></head><body>
<h1>Incentive compensation statement - FY{YEAR_START.year}</h1>
<div class="sub">{e(COMPANY)} &middot; {e(st["rep_name"])} ({e(st["rep_id"])}) &middot; {e(st["role"])} &middot;
plan {e(st["plan_id"])} &middot; in plan {e(st["plan_start"])} to {e(st["plan_end"])}</div>
<div class="kpis">
<div class="kpi">YTD attainment<b>{att}</b></div>
<div class="kpi">Prorated target incentive<b>{_money(st["prorated_target_local"], ccy)}</b></div>
<div class="kpi">Total earned<b>{_money(st["total_payout_local"], ccy)}</b></div>
<div class="kpi">Mix-weighted credit / quota (USD @ plan FX)
<b>{_money(st["credit_ytd_usd"])} / {_money(st["quota_ytd_usd"])}</b></div>
</div>
<table><tr>{qhead}</tr><tr>{quarters}</tr></table>
<table><thead><tr><th>Period</th><th>Component</th><th>Type</th><th>Amount ({e(ccy)})</th><th>How it was calculated</th>
<th>Line id</th></tr></thead><tbody>
{rows}
</tbody></table>
<footer>Calculation run {e(str(st["calc_run_id"]))} &middot; plan version {e(str(st["plan_version"]))}.
Attainment is measured in USD at fixed plan FX rates; payouts are made in {e(ccy)}.
Questions or disagreements: open a dispute referencing the line id. Synthetic data - fictional company.</footer>
</body></html>"""


def statement_csv(st: dict) -> str:
    df = pd.DataFrame(st["lines"])
    return df.to_csv(index=False)


# --------------------------------------------------------------------------- disputes

TRANSITIONS = {
    "OPEN": {"UNDER_REVIEW", "WITHDRAWN"},
    "UNDER_REVIEW": {"APPROVED", "REJECTED"},
    "APPROVED": {"RESOLVED"},
    "REJECTED": {"RESOLVED"},
    "RESOLVED": set(),
    "WITHDRAWN": set(),
}


class DisputeError(ValueError):
    pass


class DisputeStore:
    """A small JSON-file dispute workflow: open -> review -> approve/reject -> resolve.

    Approvals must come from someone other than the submitter (segregation of duties), and
    an approved dispute records the adjustment that the next calculation run should book.
    """

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, indent=2, default=str), encoding="utf-8")
        tmp.replace(self.path)

    def list(self, rep_id: str | None = None) -> list[dict]:
        return [d for d in self._load() if rep_id is None or d["rep_id"] == rep_id]

    def get(self, dispute_id: str) -> dict:
        for d in self._load():
            if d["dispute_id"] == dispute_id:
                return d
        raise KeyError(dispute_id)

    def open(
        self, rep_id: str, line_id: str, reason: str, submitted_by: str, amount_claimed_local: float = 0.0
    ) -> dict:
        if not reason.strip():
            raise DisputeError("a reason is required")
        now = datetime.now(UTC).isoformat()
        d = {
            "dispute_id": f"DSP-{uuid.uuid4().hex[:8].upper()}",
            "rep_id": rep_id,
            "line_id": line_id,
            "reason": reason.strip(),
            "amount_claimed_local": float(amount_claimed_local),
            "submitted_by": submitted_by,
            "status": "OPEN",
            "adjustment_local": None,
            "history": [{"at": now, "by": submitted_by, "from": None, "to": "OPEN", "note": reason.strip()}],
        }
        items = self._load()
        items.append(d)
        self._save(items)
        return d

    def transition(
        self, dispute_id: str, to: str, actor: str, note: str = "", adjustment_local: float | None = None
    ) -> dict:
        items = self._load()
        for d in items:
            if d["dispute_id"] != dispute_id:
                continue
            if to not in TRANSITIONS[d["status"]]:
                raise DisputeError(f"cannot move dispute from {d['status']} to {to}")
            if to == "APPROVED":
                if actor == d["submitted_by"]:
                    raise DisputeError("segregation of duties: the submitter cannot approve their own dispute")
                d["adjustment_local"] = float(
                    adjustment_local if adjustment_local is not None else d["amount_claimed_local"]
                )
            d["history"].append(
                {"at": datetime.now(UTC).isoformat(), "by": actor, "from": d["status"], "to": to, "note": note}
            )
            d["status"] = to
            self._save(items)
            return d
        raise KeyError(dispute_id)
