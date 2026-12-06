-- GOLD: crediting ledger and comp-ready facts.
-- Parameters substituted by the pipeline: {{clawback_window_days}}
CREATE SCHEMA IF NOT EXISTS gold;

CREATE OR REPLACE TABLE gold.quarters AS
SELECT q AS quarter,
       make_date({{plan_year}}, 3 * (q - 1) + 1, 1) AS q_start,
       (make_date({{plan_year}}, 3 * (q - 1) + 1, 1) + INTERVAL 3 MONTH - INTERVAL 1 DAY)::DATE AS q_end
FROM range(1, 5) t(q);

CREATE OR REPLACE TABLE gold.dim_rep AS
SELECT r.*, coalesce(r.region_id, a.parent_id) AS region,
       pa.plan_id, pa.currency, pa.annual_target_incentive_local, pa.annual_base_salary_local,
       pa.effective_start AS plan_start, pa.effective_end AS plan_end
FROM silver.reps r
LEFT JOIN silver.org_units a ON a.org_unit_id = r.area_id
LEFT JOIN silver.plan_assignments pa USING (rep_id);

-- 1) crediting basis: credits follow the ORIGINAL sale when inside the clawback window
CREATE OR REPLACE TEMP TABLE _basis AS
SELECT l.*,
       o.invoice_date AS original_invoice_date,
       CASE WHEN l.line_type = 'CREDIT' AND o.invoice_line_id IS NOT NULL
                 AND datediff('day', o.invoice_date, l.invoice_date) <= {{clawback_window_days}}
            THEN o.invoice_date ELSE l.invoice_date END AS crediting_date,
       (l.line_type = 'CREDIT'
            AND (o.invoice_line_id IS NULL
                 OR datediff('day', o.invoice_date, l.invoice_date) > {{clawback_window_days}})) AS outside_clawback_window
FROM silver.invoice_lines l
LEFT JOIN silver.invoice_lines o ON o.invoice_line_id = l.original_invoice_line_id;

-- 2) account alignment as of the crediting date, then split rules
CREATE OR REPLACE TEMP TABLE _aligned AS
SELECT b.*, al.territory_id AS aligned_territory_id
FROM _basis b
LEFT JOIN silver.account_alignments al
  ON al.account_id = b.account_id AND b.crediting_date BETWEEN al.effective_start AND al.effective_end;

CREATE OR REPLACE TEMP TABLE _split AS
SELECT a.*, coalesce(s.territory_id, a.aligned_territory_id) AS territory_id, coalesce(s.split_pct, 1.0) AS split_pct
FROM _aligned a
LEFT JOIN silver.split_rules s ON s.account_id = a.account_id;

-- 3) territory -> rep as of the crediting date (vacant or outside-window credits go to HOUSE)
CREATE OR REPLACE TEMP TABLE _primary AS
SELECT s.*, t.area_id, t.region_id,
       CASE WHEN s.outside_clawback_window THEN 'HOUSE' ELSE coalesce(ra.rep_id, 'HOUSE') END AS rep_id
FROM _split s
LEFT JOIN silver.territories t ON t.territory_id = s.territory_id
LEFT JOIN silver.rep_territory_assignments ra
  ON ra.territory_id = s.territory_id AND s.crediting_date BETWEEN ra.effective_start AND ra.effective_end;

CREATE OR REPLACE TEMP TABLE _managers AS
SELECT rep_id AS manager_id, area_id FROM silver.reps WHERE role = 'MANAGER';
CREATE OR REPLACE TEMP TABLE _directors AS
SELECT rep_id AS director_id, region_id FROM silver.reps WHERE role = 'DIRECTOR';

CREATE OR REPLACE TABLE gold.credit_ledger AS
WITH primary_credit AS (
    SELECT *, 'PRIMARY' AS credit_type, split_pct AS credit_pct FROM _primary
),
overlay_credit AS (
    -- specialists get 100% overlay credit on covered product families in their area
    SELECT p.* EXCLUDE (rep_id), oc.rep_id, 'OVERLAY' AS credit_type, 1.0 AS credit_pct
    FROM _primary p
    JOIN silver.territories atr ON atr.territory_id = p.aligned_territory_id
    JOIN silver.overlay_coverage oc
      ON oc.area_id = atr.area_id AND oc.product_family = p.product_family
     AND p.crediting_date BETWEEN oc.effective_start AND oc.effective_end
    WHERE NOT p.outside_clawback_window AND p.territory_id = p.aligned_territory_id
),
manager_rollup AS (
    SELECT p.* EXCLUDE (rep_id), m.manager_id AS rep_id, 'ROLLUP' AS credit_type, p.split_pct AS credit_pct
    FROM _primary p JOIN _managers m ON m.area_id = p.area_id
    WHERE NOT p.outside_clawback_window
),
director_rollup AS (
    SELECT p.* EXCLUDE (rep_id), d.director_id AS rep_id, 'ROLLUP' AS credit_type, p.split_pct AS credit_pct
    FROM _primary p JOIN _directors d ON d.region_id = p.region_id
    WHERE NOT p.outside_clawback_window
),
unioned AS (
    SELECT * FROM primary_credit
    UNION ALL BY NAME SELECT * FROM overlay_credit
    UNION ALL BY NAME SELECT * FROM manager_rollup
    UNION ALL BY NAME SELECT * FROM director_rollup
)
SELECT md5(invoice_line_id || '|' || credit_type || '|' || rep_id || '|' || coalesce(territory_id, 'NONE')) AS credit_id,
       invoice_line_id, original_invoice_line_id, line_type, credit_reason, account_id, product_id,
       product_family, product_category, aligned_territory_id, territory_id, area_id, region_id, rep_id,
       credit_type, credit_pct, invoice_date, crediting_date, quarter(crediting_date) AS quarter,
       quarter(invoice_date) AS posting_quarter, outside_clawback_window, currency,
       round(net_amount_local * credit_pct, 2) AS amount_local,
       round(amount_usd_plan * credit_pct, 2) AS amount_usd_plan,
       round(amount_usd_actual * credit_pct, 2) AS amount_usd_actual
FROM unioned;

-- rep x quarter x credit type x product category (input to the comp engine)
CREATE OR REPLACE TABLE gold.rep_quarter_credit AS
SELECT rep_id, quarter, credit_type, product_category,
       round(sum(amount_usd_plan), 2) AS amount_usd_plan, round(sum(amount_usd_actual), 2) AS amount_usd_actual,
       count(*) AS n_lines
FROM gold.credit_ledger
WHERE rep_id <> 'HOUSE'
GROUP BY ALL;

-- quotas: territory quota prorated by days the rep held the territory; overlay by rep;
-- leaders carry the sum of their area / region territory quotas
CREATE OR REPLACE TABLE gold.rep_quarter_quota AS
WITH tq AS (
    SELECT q.territory_id, q.quarter, q.quota_usd, qq.q_start, qq.q_end,
           datediff('day', qq.q_start, qq.q_end) + 1 AS q_days
    FROM silver.quotas q JOIN gold.quarters qq USING (quarter)
    WHERE q.quota_type = 'TERRITORY'
),
territory_reps AS (
    SELECT ra.rep_id, tq.quarter,
           sum(tq.quota_usd * greatest(0, datediff('day', greatest(ra.effective_start, tq.q_start),
                                                   least(ra.effective_end, tq.q_end)) + 1) / tq.q_days) AS quota_usd
    FROM tq JOIN silver.rep_territory_assignments ra ON ra.territory_id = tq.territory_id
    GROUP BY ALL
),
overlay AS (
    SELECT rep_id, quarter, sum(quota_usd) AS quota_usd FROM silver.quotas WHERE quota_type = 'OVERLAY' GROUP BY ALL
),
managers AS (
    SELECT m.manager_id AS rep_id, tq.quarter, sum(tq.quota_usd) AS quota_usd
    FROM tq JOIN silver.territories t USING (territory_id) JOIN _managers m ON m.area_id = t.area_id
    GROUP BY ALL
),
directors AS (
    SELECT d.director_id AS rep_id, tq.quarter, sum(tq.quota_usd) AS quota_usd
    FROM tq JOIN silver.territories t USING (territory_id) JOIN _directors d ON d.region_id = t.region_id
    GROUP BY ALL
)
SELECT rep_id, quarter, round(quota_usd, 2) AS quota_usd
FROM (SELECT * FROM territory_reps UNION ALL SELECT * FROM overlay
      UNION ALL SELECT * FROM managers UNION ALL SELECT * FROM directors)
WHERE quota_usd > 0;

-- revenue fact for commercial analytics (net of credits, by posting date)
CREATE OR REPLACE TABLE gold.fact_revenue AS
SELECT l.invoice_month, quarter(l.invoice_date) AS quarter, t.area_id, t.region_id, a.country, l.currency,
       l.product_family, l.product_category, a.account_type,
       round(sum(l.amount_usd_plan), 2) AS revenue_usd_plan, round(sum(l.amount_usd_actual), 2) AS revenue_usd_actual,
       round(sum(l.gross_margin_usd_actual), 2) AS gross_margin_usd_actual, count(*) AS n_lines
FROM silver.invoice_lines l
JOIN silver.accounts a USING (account_id)
LEFT JOIN silver.account_alignments al
  ON al.account_id = l.account_id AND l.invoice_date BETWEEN al.effective_start AND al.effective_end
LEFT JOIN silver.territories t ON t.territory_id = al.territory_id
GROUP BY ALL;
