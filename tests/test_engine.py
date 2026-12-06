from datetime import date

import pytest
from conftest import credit, make_inputs

from salescomp360.engine import curve_factor, run_engine


def _by(lines, line_type, component=None):
    df = lines[lines["line_type"] == line_type]
    return df if component is None else df[df["component"] == component]


def test_full_year_at_target_pays_target(plans):
    creds = [credit("R1", date(2026, m, 15), 100_000 / 3) for m in range(1, 13)]
    lines = run_engine(plans, make_inputs(creds, quota_per_q=100_000 * 1.15))  # reagent mix 1.15 -> 100%
    rev = lines[lines["component"] == "revenue"]
    assert rev["amount_local"].sum() == pytest.approx(40_000 * 0.8, rel=1e-6)
    assert _by(lines, "MBO")["amount_local"].sum() == pytest.approx(40_000 * 0.2)


def test_product_mix_changes_attainment(plans):
    reag = run_engine(plans, make_inputs([credit("R1", date(2026, 3, 1), 400_000, "REAGENT")]))
    inst = run_engine(plans, make_inputs([credit("R1", date(2026, 3, 1), 400_000, "INSTRUMENT")]))
    assert reag["attainment_ytd"].dropna().iloc[-1] == pytest.approx(1.15)
    assert inst["attainment_ytd"].dropna().iloc[-1] == pytest.approx(0.85)


def test_return_inside_window_reduces_attainment_at_next_close(plans):
    sale = credit("R1", date(2026, 3, 10), 120_000, line_id="S1")
    ret = credit(
        "R1",
        date(2026, 3, 10),
        -60_000,
        line_type="CREDIT",
        original="S1",
        reason="RETURN",
        posted=date(2026, 5, 2),
        line_id="CR1",
    )
    lines = run_engine(plans, make_inputs([sale, ret]))
    q1 = _by(lines, "ADVANCE", "revenue").set_index("quarter")
    assert q1.loc[1, "credit_ytd_usd"] == pytest.approx(120_000 * 1.15)  # Q1 close did not see the return
    assert q1.loc[2, "credit_ytd_usd"] == pytest.approx(60_000 * 1.15)  # Q2 close nets it


def test_spiff_per_unit_cap_and_cancellation_clawback(plans):
    mol = {"category": "INSTRUMENT", "family": "MOLECULAR"}
    sales = [credit("R1", date(2026, 4, d), 50_000, line_id=f"M{d}", **mol) for d in range(1, 7)]  # 6 units
    cancel = credit(
        "R1",
        date(2026, 4, 1),
        -50_000,
        line_type="CREDIT",
        original="M1",
        reason="CANCELLATION",
        posted=date(2026, 8, 1),
        line_id="X1",
        **mol,
    )
    lines = run_engine(plans, make_inputs(sales + [cancel]))
    spiff = lines[lines["component"] == "Q2_MOLECULAR_PLACEMENT"]
    assert _by(spiff, "SPIFF")["amount_local"].sum() == pytest.approx(4 * 1500)  # capped at 4 units
    claw = _by(spiff, "SPIFF_CLAWBACK")
    assert claw["amount_local"].sum() == pytest.approx(-1500) and claw["quarter"].tolist() == [3]


def test_termination_settles_early_and_forfeits_mbo(plans):
    creds = [credit("R1", date(2026, m, 10), 60_000) for m in range(1, 9)]
    lines = run_engine(plans, make_inputs(creds, end=date(2026, 6, 30), termination=date(2026, 6, 30)))
    assert lines["quarter"].max() == 2
    assert set(lines.loc[lines["quarter"] == 2, "line_type"]) >= {"TRUE_UP", "MBO"}
    assert _by(lines, "MBO")["amount_local"].sum() == 0


def test_mid_year_hire_is_prorated_and_gets_recoverable_draw(plans):
    start = date(2026, 7, 1)
    lines = run_engine(plans, make_inputs([credit("R1", date(2026, 8, 1), 10_000)], start=start, hire=start))
    assert lines["quarter"].min() == 3
    draw = _by(lines, "DRAW")
    assert not draw.empty and (draw["amount_local"] > 0).all()
    target = lines[lines["component"] == "revenue"]["target_ytd_local"].max()
    assert target == pytest.approx(40_000 * 0.8 * 184 / 365)


def test_below_threshold_pays_no_quota_commission(plans):
    lines = run_engine(plans, make_inputs([credit("R1", date(2026, 2, 1), 50_000)]))
    rev = lines[lines["component"] == "revenue"]
    assert rev["amount_local"].sum() == 0
    assert curve_factor(rev["attainment_ytd"].iloc[-1], plans.plans["AE_CORE"].components[0].curve) == 0


def test_line_ids_unique_and_deterministic(plans):
    inputs = make_inputs([credit("R1", date(2026, m, 1), 50_000) for m in range(1, 13)])
    a, b = run_engine(plans, inputs), run_engine(plans, inputs)
    assert a["line_id"].is_unique
    assert a["line_id"].tolist() == b["line_id"].tolist()
