# Data model

All tables live in one DuckDB file (`data/salescomp360.duckdb`). Fictional company, synthetic data.

## Bronze (as landed)

One table per raw extract, every column `VARCHAR`, plus `_source_file` and `_ingested_at`:
`org_units, territories, reps, rep_territory_assignments, overlay_coverage, products, accounts,
account_alignments, split_rules, orders, invoice_lines, fx_rates_monthly, fx_rates_plan, quotas,
quota_change_log, plan_assignments, mbo_scores, plan_acknowledgements`.

## Silver (typed, conformed)

| Table | Grain | Notes |
|---|---|---|
| `silver.invoice_lines` | invoice line | exact duplicates collapsed, currency codes normalised, `amount_usd_plan` (fixed plan FX) and `amount_usd_actual` (monthly FX), gross margin |
| `silver.invoice_lines_quarantine` | rejected line | orphan account, missing/unknown product, unknown currency, with `quarantine_reason` |
| `silver.rep_territory_assignments` | rep x territory x effective range | hires, transfers, terminations, vacancies |
| `silver.account_alignments` | account x territory x effective range | July realignment |
| `silver.split_rules` | account x territory | 70/30 KAM / geo splits on shared IDN accounts |
| `silver.quotas` | territory (or overlay rep) x quarter | USD at plan FX |
| other dimension tables | one row per entity | typed copies of bronze |

## Gold (comp-ready)

| Table | Grain | Notes |
|---|---|---|
| `gold.credit_ledger` | invoice line x credited rep x credit type | `PRIMARY` (split-aware, `HOUSE` for vacancies / late credits), `OVERLAY`, `ROLLUP` (manager + director); `crediting_date` follows the original sale inside the clawback window |
| `gold.rep_quarter_credit` | rep x quarter x credit type x product category | BI-friendly aggregate of the ledger |
| `gold.rep_quarter_quota` | rep x quarter | territory quota prorated by days held; overlay quota; leader quota = sum of area/region |
| `gold.fact_revenue` | month x area x country x product x account type | commercial analytics |
| `gold.dim_rep` | rep | hierarchy + plan assignment (TI, base, currency, plan dates) |
| `gold.payout_lines` | rep x component x line type x quarter | written by the engine; full audit trail (`calc_run_id`, `plan_version`, inputs JSON) |
| `gold.calc_runs` | calculation run | run id, plan version, input fingerprint, totals |
