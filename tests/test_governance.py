import pytest

from salescomp360.governance import DisputeError, DisputeStore, render_statement_html, run_controls, statement_data
from salescomp360.pipeline import connect
from salescomp360.workflow import load_results


@pytest.fixture(scope="module")
def res(built):
    return load_results(built["paths"])


def test_controls_flag_planted_exceptions(res):
    ctl = {c["control_id"]: c for c in res.controls["controls"]}
    assert ctl["C01"]["status"] == "EXCEPTION" and ctl["C01"]["n_exceptions"] == 2  # missing plan e-signatures
    assert ctl["C05"]["n_exceptions"] == 2  # self-approved quota changes
    for cid in ("C02", "C03", "C04", "C07", "C08", "C09", "C10"):
        assert ctl[cid]["status"] == "PASS", ctl[cid]


def test_control_detects_payout_after_termination(built, res, plans):
    lines = res.lines.copy()
    term = res.inputs.reps[res.inputs.reps["termination_date"].notna()]["rep_id"].iloc[0]
    idx = lines.index[lines["rep_id"] == term][0]
    lines.loc[idx, "quarter"] = 4
    with connect(built["paths"], read_only=True) as con:
        out = run_controls(lines, res.inputs, plans, con)
    ctl = {c["control_id"]: c for c in out["controls"]}
    assert ctl["C04"]["status"] == "EXCEPTION"
    assert ctl["C07"]["status"] == "EXCEPTION"  # tampered line no longer reproduces


def test_statement_totals_and_html_escaping(res):
    rep = res.summary["rep_id"].iloc[0]
    st = statement_data(rep, res.lines, res.summary)
    assert st["total_payout_local"] == pytest.approx(sum(st["by_quarter_local"].values()), abs=0.05)
    st["rep_name"] = "<script>alert(1)</script>"
    html = render_statement_html(st)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert st["calc_run_id"] in html


def test_statement_unknown_rep(res):
    with pytest.raises(KeyError):
        statement_data("R999", res.lines, res.summary)


def test_dispute_lifecycle(tmp_path):
    store = DisputeStore(tmp_path / "d.json")
    d = store.open("R001", "abc", "Missing credit for a returned instrument", "R001", 1200)
    store.transition(d["dispute_id"], "UNDER_REVIEW", "comp.analyst")
    d = store.transition(d["dispute_id"], "APPROVED", "comp.manager", "valid", adjustment_local=900)
    assert d["adjustment_local"] == 900
    d = store.transition(d["dispute_id"], "RESOLVED", "comp.admin")
    assert d["status"] == "RESOLVED" and [h["to"] for h in d["history"]] == [
        "OPEN",
        "UNDER_REVIEW",
        "APPROVED",
        "RESOLVED",
    ]
    assert store.list("R001")[0]["status"] == "RESOLVED"


def test_dispute_rules(tmp_path):
    store = DisputeStore(tmp_path / "d.json")
    d = store.open("R002", "x", "wrong split", "R002")
    with pytest.raises(DisputeError, match="cannot move"):
        store.transition(d["dispute_id"], "APPROVED", "mgr")
    store.transition(d["dispute_id"], "UNDER_REVIEW", "analyst")
    with pytest.raises(DisputeError, match="segregation"):
        store.transition(d["dispute_id"], "APPROVED", "R002")
    with pytest.raises(DisputeError):
        store.open("R002", "x", "   ", "R002")
    with pytest.raises(KeyError):
        store.transition("DSP-NOPE", "UNDER_REVIEW", "a")
