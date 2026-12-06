"""Comp-analyst copilot: explains a rep's statement and answers questions in plain language.

* ``TemplateProvider`` is deterministic, needs no key or network, and routes the question
  to an intent (overview, why, next tier, accelerators/true-up, returns/clawbacks, draw,
  SPIFF, MBO). It is always available and is the fallback for every LLM failure.
* ``OpenAICompatibleProvider`` calls any ``/chat/completions`` endpoint that speaks the
  OpenAI wire format; it is used only when ``OPENAI_API_KEY`` is set.

Guardrails on LLM answers: bounded length, no talk about other reps, and a numeric
grounding check: every figure in the answer must match a figure in the facts sent to the
model (within rounding). Anything else falls back to the template answer.
"""

from __future__ import annotations

import json
import os
import re
from typing import Protocol

import httpx
from pydantic import BaseModel

from salescomp360.engine import curve_factor
from salescomp360.plans import PlanBook


class Answer(BaseModel):
    rep_id: str
    question: str
    intent: str
    answer: str
    facts: dict
    generated_by: str
    fallback_reason: str | None = None


class LLMProvider(Protocol):
    name: str

    def complete(self, system: str, user: str) -> str: ...


class OpenAICompatibleProvider:
    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)
        self.name = f"llm:{model}"

    def complete(self, system: str, user: str) -> str:
        response = self.client.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "temperature": 0.2,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]


def provider_from_env() -> LLMProvider | None:
    if os.getenv("SALESCOMP_LLM_PROVIDER", "auto").lower() == "template":
        return None
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    return OpenAICompatibleProvider(
        api_key=key,
        model=os.getenv("SALESCOMP_LLM_MODEL", "gpt-4o-mini"),
        base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
    )


# --------------------------------------------------------------------------- facts


def build_facts(statement: dict, plans: PlanBook) -> dict:
    """Compact, number-complete facts about one rep's statement (the only thing the LLM sees)."""
    plan = plans.plans[statement["plan_id"]]
    comp = plan.quota_components[0]
    lines = statement["lines"]
    att = statement["attainment_ytd"]
    quota = statement["quota_ytd_usd"] or 0.0
    credit = statement["credit_ytd_usd"] or 0.0
    next_points = [(a, f) for a, f in comp.curve if att is None or a > att + 1e-9]
    nxt = next_points[0] if next_points else None

    def total(types: tuple[str, ...]) -> float:
        return round(sum(ln["amount_local"] for ln in lines if ln["line_type"] in types), 2)

    facts = {
        "rep_name": statement["rep_name"],
        "role": statement["role"],
        "plan": plan.name,
        "currency": statement["currency"],
        "attainment_ytd_pct": None if att is None else round(att * 100, 1),
        "credit_ytd_usd": round(credit, 0),
        "quota_ytd_usd": round(quota, 0),
        "payout_factor": None if statement["payout_factor"] is None else round(statement["payout_factor"], 3),
        "prorated_target_local": round(statement["prorated_target_local"], 0),
        "time_in_plan_pct": round(
            statement["prorated_target_local"] / statement["annual_target_incentive_local"] * 100, 1
        )
        if statement["annual_target_incentive_local"]
        else None,
        "total_payout_local": round(statement["total_payout_local"], 0),
        "payout_pct_of_target": None
        if statement["payout_pct_of_target"] is None
        else round(statement["payout_pct_of_target"] * 100, 1),
        "advances_local": total(("ADVANCE",)),
        "true_up_local": total(("TRUE_UP",)),
        "clawback_local": total(("CLAWBACK", "SPIFF_CLAWBACK")),
        "draw_local": total(("DRAW",)),
        "spiff_local": total(("SPIFF", "SPIFF_CLAWBACK")),
        "mbo_local": total(("MBO",)),
        "threshold_pct": round(comp.curve[0][0] * 100, 0),
        "advance_cap_factor": comp.advance_cap,
        "curve": [[round(a * 100), f] for a, f in comp.curve],
        "product_mix": comp.product_mix,
        "by_quarter_local": statement["by_quarter_local"],
    }
    if nxt is not None and att is not None and quota > 0:
        facts["next_tier_attainment_pct"] = round(nxt[0] * 100, 0)
        facts["next_tier_factor"] = nxt[1]
        facts["credit_needed_for_next_tier_usd"] = round(max(nxt[0] * quota - credit, 0.0), 0)
    if att is not None:
        facts["factor_if_plus_10pts"] = round(curve_factor(att + 0.10, comp.curve), 3)
    return facts


# --------------------------------------------------------------------------- template

INTENTS = [
    ("next_tier", r"\b(next|reach|need|gap|how much more|tier|get to)\b"),
    ("accelerator", r"accelerat|true.?up|cap|curve|decelerat|advance"),
    ("clawback", r"claw|return|cancel|credit memo|reversal"),
    ("draw", r"\bdraw|guarantee"),
    ("spiff", r"spiff|bonus program|software attach|placement"),
    ("mbo", r"\bmbo|objective"),
    ("why", r"\bwhy|low|less|lower|smaller|missing|expected more"),
]


def classify(question: str) -> str:
    q = question.lower()
    for name, pattern in INTENTS:
        if re.search(pattern, q):
            return name
    return "overview"


def _m(v: float | None, ccy: str) -> str:
    return "n/a" if v is None else f"{v:,.0f} {ccy}"


class TemplateProvider:
    name = "template"

    def answer(self, intent: str, f: dict) -> str:
        ccy = f["currency"]
        att = "n/a" if f["attainment_ytd_pct"] is None else f"{f['attainment_ytd_pct']}%"
        overview = (
            f"{f['rep_name']} is on the {f['plan']} plan. "
            f"Year-to-date mix-weighted credit is {f['credit_ytd_usd']:,.0f} USD "
            f"against a quota of {f['quota_ytd_usd']:,.0f} USD, "
            f"so attainment is {att} and the payout curve gives a factor of {f['payout_factor']}. "
            f"Total incentive earned is {_m(f['total_payout_local'], ccy)}, "
            f"which is {f['payout_pct_of_target']}% of the prorated target of {_m(f['prorated_target_local'], ccy)}: "
            f"advances {_m(f['advances_local'], ccy)}, year-end true-up {_m(f['true_up_local'], ccy)}, "
            f"MBO {_m(f['mbo_local'], ccy)}, SPIFFs {_m(f['spiff_local'], ccy)}"
            + (f", draw top-ups {_m(f['draw_local'], ccy)}" if f["draw_local"] else "")
            + (f", clawbacks {_m(f['clawback_local'], ccy)}" if f["clawback_local"] else "")
            + "."
        )
        mix = (
            "Product mix matters: credit is weighted "
            + ", ".join(f"{k.lower()} x{v}" for k, v in f["product_mix"].items())
            + " before attainment is measured."
            if f["product_mix"]
            else ""
        )
        if intent == "next_tier":
            if "credit_needed_for_next_tier_usd" not in f:
                return overview + " There is no higher tier left on the curve: the payout factor is at its cap."
            return (
                f"At {att} attainment the next curve point is {f['next_tier_attainment_pct']:.0f}% "
                f"(factor {f['next_tier_factor']}). That needs about {f['credit_needed_for_next_tier_usd']:,.0f} USD "
                f"more credited revenue at plan FX. {mix} Ten more points of attainment would "
                f"move the factor to {f['factor_if_plus_10pts']}."
            )
        if intent == "accelerator":
            return (
                f"Quarterly advances are paid on year-to-date attainment with the factor limited to "
                f"{f['advance_cap_factor']}, so accelerators above 100% are only paid at the Q4 true-up "
                f"(or final settlement). The curve points (attainment %, factor) are {f['curve']}; below "
                f"{f['threshold_pct']:.0f}% nothing is paid and beyond the last point the factor is capped. "
                f"The true-up for this statement is {_m(f['true_up_local'], ccy)}."
            )
        if intent == "clawback":
            return (
                "Returns and cancellations reverse credit against the original sale when they happen inside the "
                "180-day clawback window, which lowers year-to-date attainment and is netted in the next payment. "
                f"Explicit clawback lines on this statement total {_m(f['clawback_local'], ccy)}; "
                "credits outside the window are absorbed by the house."
            )
        if intent == "draw":
            if not f["draw_local"]:
                return "No draw was paid on this statement: draws only apply to new hires in their first months."
            return (
                f"As a new hire, a guaranteed draw topped up commissions by {_m(f['draw_local'], ccy)}. "
                "A recoverable draw is netted against later earnings at true-up; a non-recoverable draw is not."
            )
        if intent == "spiff":
            return (
                f"SPIFF earnings on this statement total {_m(f['spiff_local'], ccy)}. SPIFFs are paid in the quarter "
                "the qualifying sale posts and are clawed back if a qualifying order is cancelled."
            )
        if intent == "mbo":
            return (
                f"The MBO component paid {_m(f['mbo_local'], ccy)} at year end, based on the approved MBO score "
                "(capped) times the prorated MBO target. It is forfeited if the rep leaves before year end."
            )
        if intent == "why":
            reasons = []
            if f["attainment_ytd_pct"] is not None and f["attainment_ytd_pct"] < f["threshold_pct"]:
                reasons.append(
                    f"attainment of {att} is below the {f['threshold_pct']:.0f}% threshold, so the quota "
                    "component pays nothing"
                )
            elif f["attainment_ytd_pct"] is not None and f["attainment_ytd_pct"] < 100:
                reasons.append(
                    f"attainment of {att} sits below 100%, where the curve pays a factor of {f['payout_factor']}"
                )
            if f["clawback_local"]:
                reasons.append(f"clawbacks of {_m(f['clawback_local'], ccy)} were netted")
            if f["time_in_plan_pct"] is not None and f["time_in_plan_pct"] < 99.5:
                reasons.append(
                    f"the target is prorated to {_m(f['prorated_target_local'], ccy)} "
                    f"({f['time_in_plan_pct']}% of the year in plan)"
                )
            reasons.append(
                f"accelerators are only paid at true-up (advance factor limited to {f['advance_cap_factor']})"
            )
            return "The main drivers: " + "; ".join(reasons) + ". " + overview
        return overview


SYSTEM_PROMPT = """You are a sales compensation analyst explaining one sales rep's incentive statement.
Use ONLY the facts provided in JSON. Never invent numbers, rules or other reps' data.
Every number you write must appear in the facts. Plain language, at most 150 words, no markdown tables."""


class GuardrailError(ValueError):
    pass


def _allowed_numbers(facts: object) -> list[float]:
    nums: list[float] = []
    if isinstance(facts, dict):
        for v in facts.values():
            nums += _allowed_numbers(v)
    elif isinstance(facts, list | tuple):
        for v in facts:
            nums += _allowed_numbers(v)
    elif isinstance(facts, int | float) and not isinstance(facts, bool):
        nums += [float(facts), float(facts) * 100, float(facts) / 100]
    return nums


def check_answer(text: str, facts: dict) -> str:
    if not text or len(text.split()) > 220:
        raise GuardrailError("empty or too long")
    allowed = _allowed_numbers(facts) + [180.0, 100.0]
    for raw in re.findall(r"-?\d[\d,]*\.?\d*", text):
        v = float(raw.replace(",", "").rstrip("."))
        if abs(v) <= 12 or v in (2025.0, 2026.0, 2027.0):
            continue  # quarters, months, years, small counts
        if not any(abs(v - a) <= max(1.0, abs(a) * 0.005) for a in allowed):
            raise GuardrailError(f"ungrounded number {raw}")
    if re.search(r"\bR\d{3}\b", text) and not re.search(re.escape(facts.get("rep_name", "")), text):
        raise GuardrailError("mentions another rep")
    return text.strip()


class Copilot:
    def __init__(self, plans: PlanBook, llm: LLMProvider | None = None):
        self.plans = plans
        self.llm = llm
        self.template = TemplateProvider()

    def ask(self, statement: dict, question: str = "Explain my statement") -> Answer:
        facts = build_facts(statement, self.plans)
        intent = classify(question)
        fallback = None
        if self.llm is not None:
            try:
                user = json.dumps({"question": question, "facts": facts}, default=str)
                text = check_answer(self.llm.complete(SYSTEM_PROMPT, user), facts)
                return Answer(
                    rep_id=statement["rep_id"],
                    question=question,
                    intent=intent,
                    answer=text,
                    facts=facts,
                    generated_by=self.llm.name,
                )
            except Exception as exc:  # noqa: BLE001 - any LLM failure falls back to the template
                fallback = f"{type(exc).__name__}: {exc}"[:200]
        return Answer(
            rep_id=statement["rep_id"],
            question=question,
            intent=intent,
            answer=self.template.answer(intent, facts),
            facts=facts,
            generated_by="template",
            fallback_reason=fallback,
        )
