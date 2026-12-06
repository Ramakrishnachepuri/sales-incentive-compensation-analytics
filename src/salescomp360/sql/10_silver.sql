-- SILVER: typed, conformed, de-duplicated and quarantined copies of the bronze landing zone.
CREATE SCHEMA IF NOT EXISTS silver;

CREATE OR REPLACE TABLE silver.org_units AS
SELECT trim(org_unit_id) AS org_unit_id, trim(org_unit_name) AS org_unit_name, upper(trim(level)) AS level,
       nullif(trim(parent_id), '') AS parent_id
FROM bronze.org_units;

CREATE OR REPLACE TABLE silver.territories AS
SELECT t.territory_id, t.territory_name, t.area_id, a.parent_id AS region_id, upper(trim(t.country)) AS country,
       upper(trim(t.territory_type)) AS territory_type
FROM bronze.territories t
LEFT JOIN silver.org_units a ON a.org_unit_id = t.area_id;

CREATE OR REPLACE TABLE silver.reps AS
SELECT rep_id, rep_name, upper(trim(role)) AS role, nullif(area_id, '') AS area_id, nullif(region_id, '') AS region_id,
       upper(trim(country)) AS country, CAST(hire_date AS DATE) AS hire_date,
       CAST(nullif(termination_date, '') AS DATE) AS termination_date, nullif(manager_rep_id, '') AS manager_rep_id
FROM bronze.reps;

CREATE OR REPLACE TABLE silver.rep_territory_assignments AS
SELECT assignment_id, rep_id, territory_id, CAST(effective_start AS DATE) AS effective_start,
       CAST(effective_end AS DATE) AS effective_end
FROM bronze.rep_territory_assignments;

CREATE OR REPLACE TABLE silver.overlay_coverage AS
SELECT rep_id, area_id, upper(product_family) AS product_family, CAST(effective_start AS DATE) AS effective_start,
       CAST(effective_end AS DATE) AS effective_end
FROM bronze.overlay_coverage;

CREATE OR REPLACE TABLE silver.products AS
SELECT product_id, product_name, upper(product_family) AS product_family, upper(product_category) AS product_category,
       CAST(list_price_usd AS DOUBLE) AS list_price_usd, CAST(gross_margin_pct AS DOUBLE) AS gross_margin_pct
FROM bronze.products;

CREATE OR REPLACE TABLE silver.accounts AS
SELECT account_id, account_name, upper(account_type) AS account_type, upper(country) AS country,
       upper(trim(currency)) AS currency, CAST(annual_potential_usd AS DOUBLE) AS annual_potential_usd,
       nullif(home_geo_territory_id, '') AS home_geo_territory_id
FROM bronze.accounts;

CREATE OR REPLACE TABLE silver.account_alignments AS
SELECT account_id, territory_id, CAST(effective_start AS DATE) AS effective_start,
       CAST(effective_end AS DATE) AS effective_end
FROM bronze.account_alignments;

CREATE OR REPLACE TABLE silver.split_rules AS
SELECT account_id, territory_id, CAST(split_pct AS DOUBLE) AS split_pct FROM bronze.split_rules;

CREATE OR REPLACE TABLE silver.fx_rates_monthly AS
SELECT upper(trim(currency)) AS currency, CAST(month AS DATE) AS month, CAST(rate_per_usd AS DOUBLE) AS rate_per_usd
FROM bronze.fx_rates_monthly;

CREATE OR REPLACE TABLE silver.fx_rates_plan AS
SELECT upper(trim(currency)) AS currency, CAST(plan_year AS INTEGER) AS plan_year,
       CAST(rate_per_usd AS DOUBLE) AS rate_per_usd
FROM bronze.fx_rates_plan;

CREATE OR REPLACE TABLE silver.quotas AS
SELECT quota_id, upper(quota_type) AS quota_type, nullif(territory_id, '') AS territory_id, nullif(rep_id, '') AS rep_id,
       CAST(quarter AS INTEGER) AS quarter, CAST(quota_usd AS DOUBLE) AS quota_usd
FROM bronze.quotas;

CREATE OR REPLACE TABLE silver.quota_change_log AS
SELECT change_id, quota_id, territory_id, CAST(quarter AS INTEGER) AS quarter, CAST(old_quota_usd AS DOUBLE) AS old_quota_usd,
       CAST(new_quota_usd AS DOUBLE) AS new_quota_usd, reason, requested_by, approved_by,
       CAST(approved_on AS DATE) AS approved_on
FROM bronze.quota_change_log;

CREATE OR REPLACE TABLE silver.plan_assignments AS
SELECT plan_assignment_id, rep_id, plan_id, CAST(effective_start AS DATE) AS effective_start,
       CAST(effective_end AS DATE) AS effective_end, upper(trim(currency)) AS currency,
       CAST(annual_target_incentive_local AS DOUBLE) AS annual_target_incentive_local,
       CAST(annual_base_salary_local AS DOUBLE) AS annual_base_salary_local
FROM bronze.plan_assignments;

CREATE OR REPLACE TABLE silver.mbo_scores AS
SELECT rep_id, CAST(plan_year AS INTEGER) AS plan_year, CAST(mbo_score AS DOUBLE) AS mbo_score FROM bronze.mbo_scores;

CREATE OR REPLACE TABLE silver.plan_acknowledgements AS
SELECT rep_id, plan_id, CAST(acknowledged_on AS DATE) AS acknowledged_on FROM bronze.plan_acknowledgements;

CREATE OR REPLACE TABLE silver.orders AS
SELECT order_id, account_id, CAST(order_date AS DATE) AS order_date, upper(order_status) AS order_status
FROM bronze.orders;

-- invoice lines: exact duplicates collapsed, currency codes normalised, typed
CREATE OR REPLACE TEMP TABLE _invoice_typed AS
SELECT DISTINCT
    invoice_line_id, invoice_id, order_id, nullif(account_id, '') AS account_id, nullif(product_id, '') AS product_id,
    CAST(invoice_date AS DATE) AS invoice_date, CAST(quantity AS INTEGER) AS quantity,
    CAST(unit_list_price_local AS DOUBLE) AS unit_list_price_local, CAST(net_amount_local AS DOUBLE) AS net_amount_local,
    upper(trim(currency)) AS currency, upper(line_type) AS line_type,
    nullif(original_invoice_line_id, '') AS original_invoice_line_id, nullif(credit_reason, '') AS credit_reason
FROM bronze.invoice_lines;

CREATE OR REPLACE TABLE silver.invoice_lines_quarantine AS
SELECT i.*,
       CASE WHEN i.product_id IS NULL THEN 'missing product_id'
            WHEN p.product_id IS NULL THEN 'unknown product_id'
            WHEN a.account_id IS NULL THEN 'unknown account_id'
            ELSE 'unknown currency' END AS quarantine_reason
FROM _invoice_typed i
LEFT JOIN silver.products p USING (product_id)
LEFT JOIN silver.accounts a USING (account_id)
LEFT JOIN silver.fx_rates_plan f ON f.currency = i.currency
WHERE p.product_id IS NULL OR a.account_id IS NULL OR f.currency IS NULL;

CREATE OR REPLACE TABLE silver.invoice_lines AS
SELECT i.*, date_trunc('month', i.invoice_date)::DATE AS invoice_month,
       p.product_family, p.product_category, p.gross_margin_pct,
       round(i.net_amount_local / fp.rate_per_usd, 2) AS amount_usd_plan,
       round(i.net_amount_local / fm.rate_per_usd, 2) AS amount_usd_actual,
       round(i.net_amount_local * p.gross_margin_pct / fm.rate_per_usd, 2) AS gross_margin_usd_actual
FROM _invoice_typed i
JOIN silver.products p USING (product_id)
JOIN silver.accounts a USING (account_id)
JOIN silver.fx_rates_plan fp ON fp.currency = i.currency
LEFT JOIN silver.fx_rates_monthly fm ON fm.currency = i.currency AND fm.month = date_trunc('month', i.invoice_date)::DATE;
