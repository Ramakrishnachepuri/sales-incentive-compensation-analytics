import pytest
import yaml
from pydantic import ValidationError

from salescomp360.config import DEFAULT_PLANS_FILE
from salescomp360.plans import PlanBook, load_plans


def _raw():
    return yaml.safe_load(DEFAULT_PLANS_FILE.read_text())


def test_plan_book_loads_and_maps_roles(plans):
    assert set(plans.plans) == {"AE_CORE", "KAM_STRATEGIC", "SPEC_OVERLAY", "MGR_ROLLUP"}
    assert plans.plan_for_role("DIRECTOR").id == "MGR_ROLLUP"
    assert plans.plans["AE_CORE"].draw.type == "recoverable"
    with pytest.raises(KeyError):
        plans.plan_for_role("CEO")


def test_version_is_stable_and_changes_with_content(plans):
    assert load_plans().version == plans.version
    raw = _raw()
    raw["plans"]["AE_CORE"]["components"][0]["curve"][-1][1] = 2.5
    assert PlanBook.model_validate(raw).version != plans.version


def test_weights_must_sum_to_one():
    raw = _raw()
    raw["plans"]["AE_CORE"]["components"][1]["weight"] = 0.3
    with pytest.raises(ValidationError, match="weights sum"):
        PlanBook.model_validate(raw)


def test_curve_must_be_monotonic():
    raw = _raw()
    raw["plans"]["AE_CORE"]["components"][0]["curve"] = [[0.5, 0.5], [1.0, 0.4]]
    with pytest.raises(ValidationError, match="non-decreasing"):
        PlanBook.model_validate(raw)


def test_unknown_product_category_rejected():
    raw = _raw()
    raw["plans"]["AE_CORE"]["components"][0]["product_mix"]["CONSUMABLE"] = 1.2
    with pytest.raises(ValidationError, match="unknown product categories"):
        PlanBook.model_validate(raw)


def test_spiff_must_reference_known_plan():
    raw = _raw()
    raw["spiffs"][0]["eligible_plans"] = ["NOPE"]
    with pytest.raises(ValidationError, match="unknown plans"):
        PlanBook.model_validate(raw)
