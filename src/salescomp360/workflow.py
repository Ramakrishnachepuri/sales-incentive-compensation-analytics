"""End-to-end orchestration used by the CLI, API, dashboard and tests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime

import pandas as pd

from salescomp360 import analytics
from salescomp360.config import PLAN_YEAR, Paths, quarter_end
from salescomp360.engine import EngineInputs, load_inputs, run_engine
from salescomp360.generate import GeneratorConfig, generate, write_raw
from salescomp360.governance import render_statement_html, run_controls, statement_data
from salescomp360.pipeline import build_warehouse, connect
from salescomp360.plans import PlanBook, load_plans
from salescomp360.quality import run_checks


def _write_json(path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def build_data(paths: Paths, cfg: GeneratorConfig = GeneratorConfig(), plans: PlanBook | None = None) -> dict:
    """Generate raw extracts, build bronze/silver/gold, run data quality checks."""
    plans = plans or load_plans()
    paths.ensure()
    raw_counts = write_raw(generate(cfg), paths.raw_dir)
    build = build_warehouse(paths, plans)
    with connect(paths) as con:
        dq = run_checks(con)
    dq["raw_row_counts"] = raw_counts
    _write_json(paths.artifacts_dir / "dq_report.json", dq)
    if not dq["passed"]:
        failed = [c["name"] for c in dq["checks"] if c["status"] == "fail"]
        raise RuntimeError(f"data quality gate failed: {failed}")
    return {"raw": raw_counts, "tables": build["tables"], "dq": dq}


def run_comp(
    paths: Paths, plans: PlanBook | None = None, as_of_forecast: date = quarter_end(3), write_statements: bool = True
) -> dict:
    """Calculate payouts, persist the audit trail, run analytics + controls, write artifacts."""
    plans = plans or load_plans()
    dq_path = paths.artifacts_dir / "dq_report.json"
    dq = json.loads(dq_path.read_text()) if dq_path.exists() else None
    with connect(paths) as con:
        inputs = load_inputs(con)
        lines = run_engine(plans, inputs)
        summary = analytics.rep_summary(lines, inputs)
        con.register("_lines", lines)
        con.execute("CREATE OR REPLACE TABLE gold.payout_lines AS SELECT * FROM _lines")
        con.unregister("_lines")
        con.execute(
            "CREATE TABLE IF NOT EXISTS gold.calc_runs (calc_run_id VARCHAR, plan_version VARCHAR, "
            "input_fingerprint VARCHAR, created_at TIMESTAMP, n_lines INTEGER, total_payout_usd DOUBLE)"
        )
        con.execute(
            "INSERT INTO gold.calc_runs VALUES (?, ?, ?, ?, ?, ?)",
            [
                str(lines["calc_run_id"].iloc[0]),
                plans.version,
                inputs.fingerprint,
                datetime.now(UTC).replace(tzinfo=None),
                len(lines),
                float(lines["amount_usd"].sum()),
            ],
        )
        cos = analytics.cost_of_sales(summary, con)
        metrics = {
            "plan_year": PLAN_YEAR,
            "calc_run_id": str(lines["calc_run_id"].iloc[0]),
            "plan_version": plans.version,
            "n_reps_paid": int(summary["payout_usd"].gt(0).sum()),
            "n_payout_lines": len(lines),
            "cost_of_sales": cos,
            "pay_for_performance": analytics.pay_for_performance(summary),
            "attainment": analytics.attainment_distribution(summary),
            "leakage": analytics.leakage_and_outliers(lines, summary, inputs, plans, con),
            "quota_fairness": analytics.quota_fairness(summary, con),
            "payout_by_line_type_usd": {
                k: round(float(v), 0) for k, v in lines.groupby("line_type")["amount_usd"].sum().items()
            },
            "payout_by_role_usd": {
                k: round(float(v), 0) for k, v in summary.groupby("role")["payout_usd"].sum().items()
            },
        }
        controls = run_controls(lines, inputs, plans, con, dq)
    metrics["liability_forecast"] = analytics.forecast_liability(plans, inputs, as_of_forecast, lines)
    metrics["what_if"] = analytics.what_if(
        plans, inputs, analytics.DEFAULT_SCENARIOS, lines, revenue_usd=cos["net_revenue_usd"]
    )
    metrics["controls"] = {
        "n_controls": controls["n_controls"],
        "n_exceptions": controls["n_exceptions"],
        "exceptions": [c["control_id"] for c in controls["controls"] if c["status"] != "PASS"],
    }
    _write_json(paths.artifacts_dir / "metrics.json", metrics)
    _write_json(paths.artifacts_dir / "controls_report.json", controls)
    if write_statements:
        paths.statements_dir.mkdir(parents=True, exist_ok=True)
        for rep_id in summary["rep_id"]:
            html = render_statement_html(statement_data(rep_id, lines, summary))
            (paths.statements_dir / f"{rep_id}.html").write_text(html, encoding="utf-8")
        sample = sample_rep(summary)
        (paths.artifacts_dir / "sample_statement.html").write_text(
            render_statement_html(statement_data(sample, lines, summary)), encoding="utf-8"
        )
    return {"lines": lines, "summary": summary, "metrics": metrics, "controls": controls}


def sample_rep(summary: pd.DataFrame) -> str:
    """A representative account exec for demos: the one closest to median attainment."""
    ae = summary[(summary["role"] == "ACCOUNT_EXEC") & summary["attainment_ytd"].notna()]
    med = ae["attainment_ytd"].median()
    return str(ae.iloc[(ae["attainment_ytd"] - med).abs().argsort().iloc[0]]["rep_id"])


@dataclass
class Results:
    plans: PlanBook
    inputs: EngineInputs
    lines: pd.DataFrame
    summary: pd.DataFrame
    metrics: dict
    controls: dict


def load_results(paths: Paths, plans: PlanBook | None = None) -> Results:
    """Read a finished calculation back from the warehouse and artifacts (read-only)."""
    plans = plans or load_plans()
    with connect(paths, read_only=True) as con:
        inputs = load_inputs(con)
        lines = con.execute("SELECT * FROM gold.payout_lines").df()
    summary = analytics.rep_summary(lines, inputs)
    metrics = json.loads((paths.artifacts_dir / "metrics.json").read_text())
    controls = json.loads((paths.artifacts_dir / "controls_report.json").read_text())
    return Results(plans, inputs, lines, summary, metrics, controls)


def ensure_built(paths: Paths) -> None:
    """Build data and run the calculation if the warehouse or results are missing."""
    if not paths.warehouse.exists() or not (paths.artifacts_dir / "metrics.json").exists():
        build_data(paths)
        run_comp(paths)
        return
    with connect(paths, read_only=True) as con:
        ok = con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'gold' AND table_name = 'payout_lines'"
        ).fetchall()[0][0]
    if not ok:
        run_comp(paths)
