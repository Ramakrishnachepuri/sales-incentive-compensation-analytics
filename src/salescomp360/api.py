"""FastAPI service: statements, copilot, analytics, what-if, controls and disputes."""

from __future__ import annotations

import os
from functools import lru_cache

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from salescomp360 import __version__
from salescomp360.analytics import Scenario, what_if
from salescomp360.config import Paths
from salescomp360.copilot import Answer, Copilot, provider_from_env
from salescomp360.governance import DisputeError, DisputeStore, render_statement_html, statement_csv, statement_data
from salescomp360.workflow import Results, load_results

app = FastAPI(
    title="SalesComp360 API",
    version=__version__,
    description="Sales incentive compensation & commercial performance analytics (synthetic data, fictional company).",
)


def get_paths() -> Paths:
    return Paths()


@lru_cache(maxsize=4)
def _results_cached(data_dir: str, artifacts_dir: str) -> Results:
    from pathlib import Path

    return load_results(Paths(Path(data_dir), Path(artifacts_dir)))


def get_results(paths: Paths = Depends(get_paths)) -> Results:
    if not paths.warehouse.exists() or not (paths.artifacts_dir / "metrics.json").exists():
        raise HTTPException(503, "no calculation found: run `salescomp360 data && salescomp360 run` first")
    return _results_cached(str(paths.data_dir), str(paths.artifacts_dir))


def get_disputes(paths: Paths = Depends(get_paths)) -> DisputeStore:
    return DisputeStore(paths.artifacts_dir / "disputes.json")


def _statement(rep_id: str, res: Results) -> dict:
    try:
        return statement_data(rep_id, res.lines, res.summary)
    except KeyError as exc:
        raise HTTPException(404, f"unknown rep {rep_id}") from exc


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "version": __version__, "llm": "enabled" if os.getenv("OPENAI_API_KEY") else "template"}


@app.get("/reps")
def reps(role: str | None = None, res: Results = Depends(get_results)) -> list[dict]:
    s = res.summary
    if role:
        s = s[s["role"] == role.upper()]
    cols = [
        "rep_id",
        "rep_name",
        "role",
        "area_id",
        "region",
        "currency",
        "plan_id",
        "attainment_ytd",
        "payout_local",
        "payout_usd",
        "payout_pct_of_target",
    ]
    return s[cols].astype(object).where(s[cols].notna(), None).to_dict("records")


@app.get("/reps/{rep_id}/statement")
def statement(rep_id: str, res: Results = Depends(get_results)) -> dict:
    return _statement(rep_id, res)


@app.get("/reps/{rep_id}/statement.html", response_class=HTMLResponse)
def statement_html(rep_id: str, res: Results = Depends(get_results)) -> str:
    return render_statement_html(_statement(rep_id, res))


@app.get("/reps/{rep_id}/statement.csv", response_class=PlainTextResponse)
def statement_as_csv(rep_id: str, res: Results = Depends(get_results)) -> str:
    return statement_csv(_statement(rep_id, res))


@app.get("/reps/{rep_id}/explain", response_model=Answer)
def explain(
    rep_id: str, question: str = Query("Explain my statement", max_length=500), res: Results = Depends(get_results)
) -> Answer:
    return Copilot(res.plans, provider_from_env()).ask(_statement(rep_id, res), question)


@app.get("/analytics/summary")
def analytics_summary(res: Results = Depends(get_results)) -> dict:
    return res.metrics


@app.get("/controls")
def controls(res: Results = Depends(get_results)) -> dict:
    return res.controls


class WhatIfRequest(BaseModel):
    name: str = "api"
    accelerator_scale: float = Field(1.0, ge=0, le=3)
    payout_cap: float | None = Field(None, gt=0, le=5)
    threshold: float | None = Field(None, ge=0, le=1.5)
    mix_overrides: dict[str, float] = Field(default_factory=dict)
    spiffs_enabled: bool = True


@app.post("/whatif")
def whatif(req: WhatIfRequest, res: Results = Depends(get_results)) -> dict:
    sc = Scenario(**req.model_dump())
    rev = res.metrics["cost_of_sales"]["net_revenue_usd"]
    try:
        return what_if(res.plans, res.inputs, [sc], res.lines, revenue_usd=rev)[0]
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class DisputeIn(BaseModel):
    rep_id: str
    line_id: str
    reason: str = Field(min_length=3, max_length=2000)
    submitted_by: str
    amount_claimed_local: float = 0.0


class TransitionIn(BaseModel):
    to: str
    actor: str
    note: str = ""
    adjustment_local: float | None = None


@app.get("/disputes")
def list_disputes(rep_id: str | None = None, store: DisputeStore = Depends(get_disputes)) -> list[dict]:
    return store.list(rep_id)


@app.post("/disputes", status_code=201)
def open_dispute(
    body: DisputeIn, store: DisputeStore = Depends(get_disputes), res: Results = Depends(get_results)
) -> dict:
    if body.line_id not in set(res.lines.loc[res.lines["rep_id"] == body.rep_id, "line_id"]):
        raise HTTPException(404, "line_id not found on this rep's statement")
    return store.open(body.rep_id, body.line_id, body.reason, body.submitted_by, body.amount_claimed_local)


@app.post("/disputes/{dispute_id}/transition")
def transition_dispute(dispute_id: str, body: TransitionIn, store: DisputeStore = Depends(get_disputes)) -> dict:
    try:
        return store.transition(dispute_id, body.to.upper(), body.actor, body.note, body.adjustment_local)
    except KeyError as exc:
        raise HTTPException(404, f"unknown dispute {dispute_id}") from exc
    except DisputeError as exc:
        raise HTTPException(409, str(exc)) from exc
