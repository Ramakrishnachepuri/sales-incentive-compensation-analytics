import pytest

from salescomp360.pipeline import connect, render_sql


def q(built, sql):
    with connect(built["paths"], read_only=True) as con:
        return con.execute(sql).df()


def test_dq_gate_passes_and_reports_handled_dirt(built):
    dq = built["data"]["dq"]
    assert dq["passed"], [c for c in dq["checks"] if c["status"] == "fail"]
    warn = {c["name"]: c["offending_rows"] for c in dq["checks"] if c["status"] == "warn"}
    assert warn["silver.invoice_lines_quarantine: rows quarantined (orphan/incomplete)"] == 8
    assert warn["bronze.invoice_lines: duplicate rows collapsed in silver"] > 0


def test_currency_codes_normalised(built):
    cur = set(q(built, "SELECT DISTINCT currency FROM silver.invoice_lines")["currency"])
    assert cur == {"USD", "CAD", "BRL", "MXN", "ARS", "CLP", "COP"}


def test_primary_credit_reconciles_to_revenue(built):
    df = q(
        built,
        "SELECT (SELECT sum(amount_usd_plan) FROM gold.credit_ledger WHERE credit_type='PRIMARY') AS c, "
        "(SELECT sum(amount_usd_plan) FROM silver.invoice_lines) AS r",
    )
    assert df["c"][0] == pytest.approx(df["r"][0], abs=5)


def test_split_credit_70_30_on_shared_idn_accounts(built):
    df = q(
        built,
        "SELECT invoice_line_id, list(credit_pct ORDER BY credit_pct) AS p FROM gold.credit_ledger "
        "WHERE credit_type='PRIMARY' AND account_id IN (SELECT account_id FROM silver.split_rules) GROUP BY 1",
    )
    assert len(df) > 0
    assert all(list(p) == [0.3, 0.7] for p in df["p"])


def test_overlay_credit_only_molecular_in_covered_areas(built):
    df = q(
        built,
        "SELECT DISTINCT c.product_family, r.role FROM gold.credit_ledger c JOIN silver.reps r USING (rep_id) "
        "WHERE credit_type='OVERLAY'",
    )
    assert set(df["product_family"]) == {"MOLECULAR"} and set(df["role"]) == {"SPECIALIST"}


def test_manager_rollup_equals_area_primary_credit(built):
    df = q(
        built,
        """
        SELECT m.rep_id,
               (SELECT sum(amount_usd_plan) FROM gold.credit_ledger c WHERE c.rep_id = m.rep_id AND credit_type='ROLLUP') AS rollup,
               (SELECT sum(amount_usd_plan) FROM gold.credit_ledger c WHERE c.area_id = m.area_id AND credit_type='PRIMARY'
                  AND NOT outside_clawback_window) AS area_primary
        FROM silver.reps m WHERE m.role = 'MANAGER'""",
    )
    for r in df.itertuples():
        assert r.rollup == pytest.approx(r.area_primary, abs=1)


def test_territory_transfer_credits_follow_effective_dates(built):
    df = q(
        built,
        """
        WITH mover AS (SELECT rep_id FROM silver.rep_territory_assignments GROUP BY 1 HAVING count(*) > 1)
        SELECT c.territory_id, min(c.crediting_date) AS first_d, max(c.crediting_date) AS last_d
        FROM gold.credit_ledger c JOIN mover USING (rep_id) WHERE credit_type='PRIMARY' GROUP BY 1""",
    )
    by = {r.territory_id: r for r in df.itertuples()}
    assert str(by["US_WEST-G05"].last_d)[:10] <= "2026-06-30"
    assert str(by["US_WEST-G03"].first_d)[:10] >= "2026-07-01"


def test_returns_credited_to_original_sale_rep_and_quarter(built):
    df = q(
        built,
        """
        SELECT c.rep_id AS credit_rep, o.rep_id AS orig_rep, c.quarter AS cq, o.quarter AS oq
        FROM gold.credit_ledger c JOIN gold.credit_ledger o
          ON o.invoice_line_id = c.original_invoice_line_id AND o.credit_type = c.credit_type AND o.territory_id = c.territory_id
        WHERE c.credit_type = 'PRIMARY' AND c.line_type = 'CREDIT' AND NOT c.outside_clawback_window""",
    )
    assert len(df) > 0
    assert (df["credit_rep"] == df["orig_rep"]).all() and (df["cq"] == df["oq"]).all()


def test_vacant_territory_revenue_goes_to_house(built):
    df = q(
        built,
        "SELECT count(*) AS n FROM gold.credit_ledger WHERE credit_type='PRIMARY' AND rep_id='HOUSE' "
        "AND territory_id='BRAZIL-G04' AND crediting_date < DATE '2026-04-01'",
    )
    assert df["n"][0] > 0


def test_quota_prorated_for_mid_quarter_hire(built):
    df = q(
        built,
        """
        SELECT rq.quota_usd, tq.quota_usd AS territory_quota FROM gold.rep_quarter_quota rq
        JOIN silver.rep_territory_assignments ra ON ra.rep_id = rq.rep_id AND ra.territory_id = 'CANADA-G02'
        JOIN silver.quotas tq ON tq.territory_id = 'CANADA-G02' AND tq.quarter = rq.quarter WHERE rq.quarter = 1""",
    )
    assert df["quota_usd"][0] == pytest.approx(df["territory_quota"][0] * 44 / 90, rel=1e-3)  # Feb 16 - Mar 31


def test_render_sql_substitutes_parameters():
    assert render_sql("x <= {{clawback_window_days}}", {"clawback_window_days": 180}) == "x <= 180"
