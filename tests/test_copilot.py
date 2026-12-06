import pytest

from salescomp360.copilot import Copilot, GuardrailError, build_facts, check_answer, classify, provider_from_env
from salescomp360.governance import statement_data
from salescomp360.workflow import load_results, sample_rep


class FakeLLM:
    name = "llm:fake"

    def __init__(self, text=None, exc=None):
        self.text, self.exc = text, exc

    def complete(self, system, user):
        if self.exc:
            raise self.exc
        return self.text


@pytest.fixture(scope="module")
def stmt(built):
    res = load_results(built["paths"])
    return statement_data(sample_rep(res.summary), res.lines, res.summary)


@pytest.mark.parametrize(
    ("question", "intent"),
    [
        ("How much more do I need to hit the next tier?", "next_tier"),
        ("When do accelerators get paid?", "accelerator"),
        ("Why was a return clawed back?", "clawback"),
        ("Explain my draw", "draw"),
        ("What did the SPIFF pay?", "spiff"),
        ("Why is my payout low?", "why"),
        ("Explain my statement", "overview"),
    ],
)
def test_intent_classification(question, intent):
    assert classify(question) == intent


def test_template_answers_are_grounded_for_every_intent(stmt, plans):
    facts = build_facts(stmt, plans)
    cp = Copilot(plans)
    for q in ("Explain", "next tier?", "accelerators?", "clawback?", "draw?", "spiff?", "mbo?", "why so low?"):
        ans = cp.ask(stmt, q)
        assert ans.generated_by == "template"
        check_answer(ans.answer, facts)  # template never states an ungrounded number


def test_llm_answer_used_when_grounded(stmt, plans):
    facts = build_facts(stmt, plans)
    text = f"Your attainment is {facts['attainment_ytd_pct']}% and you earned {facts['total_payout_local']:,.0f}."
    ans = Copilot(plans, FakeLLM(text)).ask(stmt, "explain")
    assert ans.generated_by == "llm:fake" and ans.fallback_reason is None


def test_llm_hallucinated_number_falls_back(stmt, plans):
    ans = Copilot(plans, FakeLLM("You will earn 987,654 next quarter.")).ask(stmt, "explain")
    assert ans.generated_by == "template" and "ungrounded" in ans.fallback_reason


def test_llm_error_falls_back(stmt, plans):
    ans = Copilot(plans, FakeLLM(exc=TimeoutError("boom"))).ask(stmt, "explain")
    assert ans.generated_by == "template" and "TimeoutError" in ans.fallback_reason


def test_guardrail_rejects_other_reps_and_long_answers():
    with pytest.raises(GuardrailError):
        check_answer("R123 earned more than you", {"rep_name": "Ana"})
    with pytest.raises(GuardrailError):
        check_answer("word " * 300, {"rep_name": "Ana"})


def test_provider_from_env(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert provider_from_env() is None
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert provider_from_env().name.startswith("llm:")
    monkeypatch.setenv("SALESCOMP_LLM_PROVIDER", "template")
    assert provider_from_env() is None
