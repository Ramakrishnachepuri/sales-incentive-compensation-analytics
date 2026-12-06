"""Data quality checks on the warehouse: schema, nulls, uniqueness, referential integrity,
effective-dating, FX coverage and the crediting reconciliation.

Each check is a SQL query returning the number of offending rows (0 = pass). Checks with
``severity="warn"`` report data that was handled (e.g. quarantined) rather than a defect.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import duckdb

from salescomp360.pipeline import RAW_TABLES

REQUIRED_COLUMNS = {
    "invoice_lines": {"invoice_line_id", "account_id", "product_id", "invoice_date", "net_amount_local", "currency"},
    "reps": {"rep_id", "role", "hire_date"},
    "quotas": {"quota_id", "quota_type", "quarter", "quota_usd"},
    "plan_assignments": {"rep_id", "plan_id", "annual_target_incentive_local", "currency"},
    "fx_rates_monthly": {"currency", "month", "rate_per_usd"},
}

CHECKS: list[tuple[str, str, str]] = [
    (
        "silver.invoice_lines: unique invoice_line_id",
        "SELECT count(*) - count(DISTINCT invoice_line_id) FROM silver.invoice_lines",
        "fail",
    ),
    (
        "silver.invoice_lines: no null keys / amounts",
        "SELECT count(*) FROM silver.invoice_lines WHERE account_id IS NULL OR product_id IS NULL "
        "OR invoice_date IS NULL OR net_amount_local IS NULL",
        "fail",
    ),
    (
        "silver.invoice_lines: actual FX rate found for every line",
        "SELECT count(*) FROM silver.invoice_lines WHERE amount_usd_actual IS NULL",
        "fail",
    ),
    (
        "silver.invoice_lines: credits reference an existing original line",
        "SELECT count(*) FROM silver.invoice_lines c LEFT JOIN silver.invoice_lines o "
        "ON o.invoice_line_id = c.original_invoice_line_id WHERE c.line_type = 'CREDIT' AND o.invoice_line_id IS NULL",
        "fail",
    ),
    (
        "silver.invoice_lines: sign matches line type",
        "SELECT count(*) FROM silver.invoice_lines WHERE (line_type = 'INVOICE' AND net_amount_local < 0) "
        "OR (line_type = 'CREDIT' AND net_amount_local > 0)",
        "fail",
    ),
    (
        "silver.invoice_lines_quarantine: rows quarantined (orphan/incomplete)",
        "SELECT count(*) FROM silver.invoice_lines_quarantine",
        "warn",
    ),
    (
        "bronze.invoice_lines: duplicate rows collapsed in silver",
        "SELECT (SELECT count(*) FROM bronze.invoice_lines) - (SELECT count(*) FROM silver.invoice_lines) "
        "- (SELECT count(*) FROM silver.invoice_lines_quarantine)",
        "warn",
    ),
    (
        "fx: every currency has 12 monthly actual rates",
        "SELECT count(*) FROM (SELECT currency FROM silver.fx_rates_plan p LEFT JOIN silver.fx_rates_monthly m "
        "USING (currency) GROUP BY currency HAVING count(m.month) <> 12)",
        "fail",
    ),
    (
        "reps: manager_rep_id resolves",
        "SELECT count(*) FROM silver.reps r LEFT JOIN silver.reps m ON m.rep_id = r.manager_rep_id "
        "WHERE r.manager_rep_id IS NOT NULL AND m.rep_id IS NULL",
        "fail",
    ),
    (
        "reps: every rep has exactly one plan assignment",
        "SELECT count(*) FROM (SELECT r.rep_id FROM silver.reps r LEFT JOIN silver.plan_assignments p USING (rep_id) "
        "GROUP BY r.rep_id HAVING count(p.rep_id) <> 1)",
        "fail",
    ),
    (
        "assignments: territory exists",
        "SELECT count(*) FROM silver.rep_territory_assignments a LEFT JOIN silver.territories t USING (territory_id) "
        "WHERE t.territory_id IS NULL",
        "fail",
    ),
    (
        "assignments: no overlapping reps on a territory",
        "SELECT count(*) FROM silver.rep_territory_assignments a JOIN silver.rep_territory_assignments b "
        "ON a.territory_id = b.territory_id AND a.assignment_id < b.assignment_id "
        "AND a.effective_start <= b.effective_end AND b.effective_start <= a.effective_end",
        "fail",
    ),
    (
        "alignments: each account aligned to exactly one territory per day",
        "SELECT count(*) FROM silver.account_alignments a JOIN silver.account_alignments b "
        "ON a.account_id = b.account_id AND a.effective_start < b.effective_start "
        "AND b.effective_start <= a.effective_end",
        "fail",
    ),
    (
        "split rules: percentages sum to 100% per account",
        "SELECT count(*) FROM (SELECT account_id FROM silver.split_rules GROUP BY 1 HAVING abs(sum(split_pct) - 1) > 1e-9)",
        "fail",
    ),
    (
        "quotas: positive and complete (4 quarters per territory)",
        "SELECT count(*) FROM (SELECT territory_id FROM silver.quotas WHERE quota_type = 'TERRITORY' "
        "GROUP BY 1 HAVING count(*) <> 4 OR min(quota_usd) <= 0)",
        "fail",
    ),
    (
        "crediting: primary split credit sums to 100% per invoice line",
        "SELECT count(*) FROM (SELECT invoice_line_id FROM gold.credit_ledger WHERE credit_type = 'PRIMARY' "
        "GROUP BY 1 HAVING abs(sum(credit_pct) - 1) > 1e-9)",
        "fail",
    ),
    (
        "crediting: reconciliation primary credit (incl. HOUSE) = net revenue (USD @ plan)",
        "SELECT CASE WHEN abs((SELECT sum(amount_usd_plan) FROM gold.credit_ledger WHERE credit_type = 'PRIMARY') "
        "- (SELECT sum(amount_usd_plan) FROM silver.invoice_lines)) > 5 THEN 1 ELSE 0 END",
        "fail",
    ),
    (
        "crediting: every invoice line credited",
        "SELECT count(*) FROM silver.invoice_lines l LEFT JOIN gold.credit_ledger c "
        "ON c.invoice_line_id = l.invoice_line_id AND c.credit_type = 'PRIMARY' WHERE c.invoice_line_id IS NULL",
        "fail",
    ),
    (
        "crediting: revenue credited to HOUSE (vacancy / outside clawback window)",
        "SELECT count(*) FROM gold.credit_ledger WHERE credit_type = 'PRIMARY' AND rep_id = 'HOUSE'",
        "warn",
    ),
]


@dataclass
class CheckResult:
    name: str
    status: str
    offending_rows: int


def run_checks(con: duckdb.DuckDBPyConnection) -> dict:
    results: list[CheckResult] = []
    for table, cols in REQUIRED_COLUMNS.items():
        have = {r[0] for r in con.execute(f"DESCRIBE bronze.{table}").fetchall()}
        missing = cols - have
        results.append(
            CheckResult(f"schema: bronze.{table} has required columns", "fail" if missing else "pass", len(missing))
        )
    present = {
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'bronze'"
        ).fetchall()
    }
    missing_tables = set(RAW_TABLES) - present
    results.append(
        CheckResult(
            "schema: all raw extracts landed in bronze", "fail" if missing_tables else "pass", len(missing_tables)
        )
    )
    for name, sql, severity in CHECKS:
        n = int(con.execute(sql).fetchall()[0][0] or 0)
        status = "pass" if n == 0 else severity
        results.append(CheckResult(name, status, n))
    failed = [r for r in results if r.status == "fail"]
    return {
        "passed": not failed,
        "n_checks": len(results),
        "n_failed": len(failed),
        "n_warn": sum(r.status == "warn" for r in results),
        "checks": [asdict(r) for r in results],
    }
