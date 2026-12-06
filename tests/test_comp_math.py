from datetime import date

import pandas as pd
import pytest

from salescomp360.config import overlap_days
from salescomp360.engine import QuarterInput, curve_factor, mix_weighted_credit, proration, settle_component
from salescomp360.plans import Component

CURVE = [(0.5, 0.25), (1.0, 1.0), (1.25, 1.75), (1.5, 2.1), (2.0, 2.4)]


@pytest.mark.parametrize(
    ("attainment", "expected"),
    [
        (None, 0.0),
        (0.0, 0.0),
        (0.4999, 0.0),  # below threshold
        (0.5, 0.25),  # exactly at threshold
        (0.75, 0.625),  # linear between threshold and target
        (1.0, 1.0),  # at target
        (1.125, 1.375),  # accelerator slope 3.0
        (1.375, 1.925),  # decelerator slope 1.4
        (2.0, 2.4),  # last point
        (3.5, 2.4),  # capped beyond last point
    ],
)
def test_curve_factor(attainment, expected):
    assert curve_factor(attainment, CURVE) == pytest.approx(expected)


def test_curve_slopes_accelerate_then_decelerate():
    s1 = (curve_factor(1.0, CURVE) - curve_factor(0.9, CURVE)) / 0.1
    s2 = (curve_factor(1.2, CURVE) - curve_factor(1.1, CURVE)) / 0.1
    s3 = (curve_factor(1.9, CURVE) - curve_factor(1.8, CURVE)) / 0.1
    assert s2 > s1 > s3 > 0


def test_proration_and_overlap():
    y0, y1 = date(2026, 1, 1), date(2026, 12, 31)
    assert proration(y0, y1, y0, y1) == pytest.approx(1.0)
    assert proration(date(2026, 7, 2), y1, y0, y1) == pytest.approx(183 / 365)
    assert overlap_days(date(2026, 1, 1), date(2026, 1, 31), date(2026, 2, 1), date(2026, 2, 28)) == 0
    assert overlap_days(date(2026, 1, 15), date(2026, 2, 15), date(2026, 2, 1), date(2026, 2, 28)) == 15


def test_mix_weighted_credit():
    comp = Component(
        id="r",
        type="quota",
        weight=1.0,
        measure="PRIMARY",
        curve=[(0.5, 0.2), (1.0, 1.0)],
        product_mix={"REAGENT": 1.2, "INSTRUMENT": 0.8},
    )
    df = pd.DataFrame({"product_category": ["REAGENT", "INSTRUMENT", "SERVICE"], "amount_usd_plan": [100, 100, 100]})
    assert mix_weighted_credit(df, comp) == pytest.approx(120 + 80 + 100)


def _q(q, target, att, settle=False, draw=0.0):
    return QuarterInput(q, target, att, draw, settle)


def test_advance_cap_defers_accelerator_to_true_up():
    res = settle_component(
        [_q(1, 10_000, 1.4), _q(2, 20_000, 1.4), _q(3, 30_000, 1.4), _q(4, 40_000, 1.4, True)], CURVE, advance_cap=1.0
    )
    assert [r.factor for r in res[:3]] == [1.0, 1.0, 1.0]
    assert sum(r.commission for r in res[:3]) == pytest.approx(30_000)
    full = curve_factor(1.4, CURVE)
    assert res[3].factor == pytest.approx(full)
    assert sum(r.commission for r in res) == pytest.approx(40_000 * full)  # nothing paid twice


def test_negative_quarter_carried_forward_then_recovered():
    res = settle_component([_q(1, 10_000, 1.0), _q(2, 20_000, 0.4), _q(3, 30_000, 1.0)], CURVE)
    assert res[1].commission == 0.0 and res[1].carry_forward == pytest.approx(10_000)
    assert res[2].commission == pytest.approx(20_000)  # 30k earned - 10k already paid


def test_negative_settlement_is_a_clawback():
    res = settle_component([_q(1, 10_000, 1.0), _q(2, 20_000, 0.55, settle=True)], CURVE)
    assert res[1].commission < 0
    assert res[0].commission + res[1].commission == pytest.approx(20_000 * curve_factor(0.55, CURVE))


def test_settlement_stops_processing_later_quarters():
    res = settle_component([_q(1, 10_000, 1.0), _q(2, 20_000, 1.0, settle=True), _q(3, 30_000, 1.0)], CURVE)
    assert [r.quarter for r in res] == [1, 2]


def test_recoverable_draw_is_netted_against_later_earnings():
    res = settle_component([_q(1, 10_000, 0.3, draw=5_000), _q(2, 20_000, 1.0)], CURVE, draw_type="recoverable")
    assert res[0].commission == 0 and res[0].draw_topup == pytest.approx(5_000)
    assert res[1].commission == pytest.approx(15_000)  # 20k earned - 5k draw recovered


def test_non_recoverable_draw_is_not_netted():
    res = settle_component([_q(1, 10_000, 0.3, draw=5_000), _q(2, 20_000, 1.0)], CURVE, draw_type="non_recoverable")
    assert res[0].draw_topup == pytest.approx(5_000)
    assert res[1].commission == pytest.approx(20_000)


def test_draw_does_not_reduce_pay_when_commission_exceeds_guarantee():
    res = settle_component([_q(1, 10_000, 1.2, draw=5_000)], CURVE, draw_type="recoverable")
    assert res[0].commission == pytest.approx(10_000) and res[0].draw_topup == 0
