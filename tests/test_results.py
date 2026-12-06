"""Integration checks on the full calculation over the small synthetic build."""

import pytest

from salescomp360 import analytics
from salescomp360.analytics import Scenario, apply_scenario, what_if
from salescomp360.config import quarter_end
from salescomp360.engine import run_engine
from salescomp360.pipeline import connect
from salescomp360.workflow import load_results


@pytest.fixture(scope="module")
def res(built):
    return load_results(built["paths"])


def test_every_rep_is_paid_and_lines_are_unique(res):
    assert set(res.summary["rep_id"]) == set(res.lines["rep_id"])
    assert res.lines["line_id"].is_unique


def test_amount_usd_is_local_over_payment_fx(res):
    df = res.lines
    assert ((df["amount_local"] / df["fx_rate_payment"] - df["amount_usd"]).abs() < 0.02).all()
    assert (
        set(df.loc[df["currency"] == "ARS", "fx_rate_payment"])
        and df.loc[df["currency"] == "ARS", "fx_rate_payment"].min() > 1000
    )


def test_advances_never_exceed_advance_cap(res):
    adv = res.lines[res.lines["line_type"] == "ADVANCE"]
    assert (adv["payout_factor"] <= 1.0 + 1e-9).all()


def test_terminated_rep_settled_in_q2_with_forfeited_mbo(res):
    term = res.inputs.reps[res.inputs.reps["termination_date"].notna()]["rep_id"].iloc[0]
    rl = res.lines[res.lines["rep_id"] == term]
    assert rl["quarter"].max() == 2
    assert rl.loc[rl["line_type"] == "MBO", "amount_local"].sum() == 0


def test_point_in_time_q3_run_matches_paid_q1_to_q3(res):
    cut = run_engine(res.plans, res.inputs.cut(quarter_end(3)))
    full = res.lines[res.lines["quarter"] <= 3]
    full = full[~full["line_type"].isin(["TRUE_UP", "CLAWBACK", "MBO"]) | (full["quarter"] < 3)]
    assert cut["amount_usd"].sum() == pytest.approx(full["amount_usd"].sum(), rel=1e-6)


def test_headline_metrics_are_coherent(res):
    m = res.metrics
    c = m["cost_of_sales"]
    assert c["incentive_payout_usd"] == pytest.approx(res.lines["amount_usd"].sum(), abs=2)
    assert 0.5 < c["incentive_cos_pct"] < 10
    assert m["pay_for_performance"]["spearman_attainment_vs_payout"] > 0.8
    assert sum(m["attainment"]["buckets"].values()) == m["attainment"]["n_reps"]


def test_liability_forecast_is_close_to_actual(res):
    f = res.metrics["liability_forecast"]
    assert f["paid_to_date_usd"] + f["actual_remaining_liability_usd"] == pytest.approx(
        f["actual_annual_payout_usd"], abs=2
    )
    assert abs(f["forecast_error_pct_of_annual"]) < 15


def test_what_if_accelerators_monotonic_and_spiffs_delta(res):
    rows = what_if(
        res.plans,
        res.inputs,
        [
            Scenario("lo", accelerator_scale=0.5),
            Scenario("hi", accelerator_scale=1.5),
            Scenario("nospiff", spiffs_enabled=False),
        ],
        res.lines,
    )
    lo, hi, nospiff = rows
    assert lo["delta_vs_baseline_usd"] <= 0 <= hi["delta_vs_baseline_usd"]
    spiff = res.lines[res.lines["line_type"].isin(["SPIFF", "SPIFF_CLAWBACK"])]["amount_usd"].sum()
    assert nospiff["delta_vs_baseline_usd"] == pytest.approx(-spiff, abs=2)


def test_apply_scenario_only_raises_threshold(plans):
    new = apply_scenario(plans, Scenario(threshold=0.7))
    assert new.plans["AE_CORE"].components[0].curve[0][0] == 0.7
    assert new.plans["MGR_ROLLUP"].components[0].curve[0][0] == 0.8  # already higher: untouched
    capped = apply_scenario(plans, Scenario(payout_cap=1.5))
    assert max(f for _, f in capped.plans["AE_CORE"].components[0].curve) == 1.5


def test_quota_fairness_metrics(built, res):
    with connect(built["paths"], read_only=True) as con:
        qf = analytics.quota_fairness(res.summary, con)
    assert qf["n_territories"] == 37
    assert -1 <= qf["spearman_quota_index_vs_attainment"] <= 1
    assert qf["toughest_quotas"][0]["quota_index"] >= qf["easiest_quotas"][0]["quota_index"]
