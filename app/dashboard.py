"""SalesComp360 Streamlit dashboard (synthetic data, fictional company).

Run: ``streamlit run app/dashboard.py`` after ``salescomp360 data && salescomp360 run``.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from salescomp360.analytics import Scenario, what_if
from salescomp360.config import Paths
from salescomp360.copilot import Copilot, provider_from_env
from salescomp360.governance import render_statement_html, statement_data
from salescomp360.workflow import ensure_built, load_results

st.set_page_config(page_title="SalesComp360", layout="wide")


@st.cache_resource(show_spinner="Loading calculation...")
def results():
    paths = Paths()
    ensure_built(paths)
    return load_results(paths)


res = results()
m = res.metrics
st.title("SalesComp360 - Sales Incentive Compensation & Commercial Performance")
st.caption(
    f"FY{m['plan_year']} | calc run {m['calc_run_id']} | plan version {m['plan_version']} | "
    "Veridia Diagnostics is fictional and all data is synthetic."
)

overview, explorer, whatif_tab, fairness, governance = st.tabs(
    ["Overview", "Rep statements + copilot", "What-if modelling", "Quota fairness", "Controls & data quality"]
)

with overview:
    c = m["cost_of_sales"]
    k = st.columns(5)
    k[0].metric("Net revenue (USD)", f"{c['net_revenue_usd'] / 1e6:,.1f}M")
    k[1].metric("Incentive payout (USD)", f"{c['incentive_payout_usd'] / 1e6:,.2f}M")
    k[2].metric("Incentive cost of sales", f"{c['incentive_cos_pct']:.2f}%")
    k[3].metric("ICs at/above quota", f"{m['attainment']['pct_reps_at_or_above_quota']:.0%}")
    k[4].metric("Pay-for-performance (rho)", f"{m['pay_for_performance']['spearman_attainment_vs_payout']:.2f}")
    left, right = st.columns(2)
    with left:
        st.subheader("Attainment distribution (individual contributors)")
        st.bar_chart(pd.Series(m["attainment"]["buckets"]), height=280)
    with right:
        st.subheader("Attainment vs payout % of target")
        ic = res.summary[res.summary["role"].isin(["ACCOUNT_EXEC", "KAM", "SPECIALIST"])]
        st.scatter_chart(ic, x="attainment_ytd", y="payout_pct_of_target", color="role", height=280)
    st.subheader("Cost of sales by country")
    st.dataframe(pd.DataFrame(c["by_country"]), hide_index=True, use_container_width=True)
    f = m["liability_forecast"]
    st.subheader("Year-end payout liability forecast (as of Q3 close)")
    st.write(
        f"Projected remaining liability **{f['projected_remaining_liability_usd']:,.0f} USD** vs actual "
        f"{f['actual_remaining_liability_usd']:,.0f} USD (error {f['forecast_error_pct_of_annual']:+.2f}% of "
        "annual payout)."
    )

with explorer:
    s = res.summary.sort_values("rep_id")
    labels = {r.rep_id: f"{r.rep_id} - {r.rep_name} ({r.role}, {r.area_id or r.region})" for r in s.itertuples()}
    rep = st.selectbox("Rep", list(labels), format_func=labels.get)
    stmt = statement_data(rep, res.lines, s)
    q = st.text_input("Ask the comp-analyst copilot", "Explain my statement")
    ans = Copilot(res.plans, provider_from_env()).ask(stmt, q)
    st.info(ans.answer)
    st.caption(f"answered by: {ans.generated_by} | intent: {ans.intent}")
    st.components.v1.html(render_statement_html(stmt), height=650, scrolling=True)

with whatif_tab:
    st.write("Re-run the full plan mechanics on the actual year with a different plan design.")
    a, b, c3, d = st.columns(4)
    accel = a.slider("Accelerator scale", 0.0, 2.0, 1.0, 0.1)
    cap = b.slider("Payout factor cap", 1.0, 3.0, 3.0, 0.1)
    thr = c3.slider("Minimum threshold", 0.0, 0.9, 0.0, 0.05)
    spiffs = d.checkbox("Keep SPIFFs", True)
    sc = Scenario(
        "dashboard",
        accelerator_scale=accel,
        payout_cap=None if cap >= 3.0 else cap,
        threshold=thr or None,
        spiffs_enabled=spiffs,
    )
    out = what_if(res.plans, res.inputs, [sc], res.lines, revenue_usd=m["cost_of_sales"]["net_revenue_usd"])[0]
    k = st.columns(3)
    k[0].metric("Total payout (USD)", f"{out['total_payout_usd']:,.0f}", f"{out['delta_vs_baseline_usd']:+,.0f}")
    k[1].metric("Change", f"{out['delta_pct']:+.2f}%")
    k[2].metric("Incentive cost of sales", f"{out['incentive_cos_pct']:.2f}%")
    st.bar_chart(pd.Series(out["delta_by_role_usd"]), height=260)
    st.subheader("Pre-computed scenarios")
    st.dataframe(pd.DataFrame(m["what_if"]).drop(columns=["delta_by_role_usd"]), hide_index=True)

with fairness:
    qf = m["quota_fairness"]
    st.metric(
        "Spearman(quota-to-potential index, territory attainment)", f"{qf['spearman_quota_index_vs_attainment']:.2f}"
    )
    st.write(
        "A strongly negative value means attainment is explained by how quotas were set rather than by "
        "performance alone: candidates for quota relief or re-phasing."
    )
    cols = st.columns(2)
    cols[0].subheader("Toughest quotas")
    cols[0].dataframe(pd.DataFrame(qf["toughest_quotas"]), hide_index=True)
    cols[1].subheader("Easiest quotas")
    cols[1].dataframe(pd.DataFrame(qf["easiest_quotas"]), hide_index=True)
    st.subheader("Payout leakage & outliers")
    st.json(m["leakage"], expanded=False)

with governance:
    ctl = pd.DataFrame(res.controls["controls"])[["control_id", "name", "status", "n_exceptions", "objective"]]
    st.dataframe(ctl, hide_index=True, use_container_width=True)
    for c4 in res.controls["controls"]:
        if c4["status"] != "PASS":
            with st.expander(f"{c4['control_id']} {c4['name']} - {c4['n_exceptions']} exception(s)"):
                st.dataframe(pd.DataFrame(c4["exceptions"]), hide_index=True)
