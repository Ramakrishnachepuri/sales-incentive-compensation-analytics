# SalesComp360: Sales Incentive Compensation & Commercial Performance Analytics

[![CI](https://github.com/Ramakrishnachepuri/sales-incentive-compensation-analytics/actions/workflows/ci.yml/badge.svg)](https://github.com/Ramakrishnachepuri/sales-incentive-compensation-analytics/actions/workflows/ci.yml)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue)
![DuckDB](https://img.shields.io/badge/warehouse-DuckDB-yellow)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

An end-to-end **incentive compensation management (ICM / SPM)** platform for a life sciences & diagnostics
company selling across the Americas. It takes raw ERP, CRM and HR extracts through a **DuckDB medallion
pipeline**, credits every sale to the right people, calculates **auditable payouts** from YAML plan
definitions, and turns the result into **comp-effectiveness analytics**, **SOX-style controls**, rep
statements and an **AI comp-analyst copilot** that explains a statement in plain language.

> **Everything here is fictional.** "Veridia Diagnostics" does not exist. All people, accounts, products,
> quotas and transactions are produced by a seeded synthetic generator. No real company data is used.

---

## Why this exists

Sales comp is one of the largest controllable expenses in a commercial organization, and one of the most
error-prone. Comp teams are asked the same questions every quarter:

* *Did we pay the right people the right amount, and can we prove it?* (crediting, audit trail, controls)
* *Is the plan working?* (cost of sales, pay-for-performance, attainment distribution, leakage)
* *Were quotas fair?* (quota vs territory potential)
* *What will we owe at year end?* (accrual / liability forecast)
* *What if we change the plan?* (rate, cap and threshold modelling)
* *Why did I get paid this?* (the rep's question, answered by the copilot)

SalesComp360 answers all six on one reproducible pipeline.

## Results on the synthetic FY2026 run

Numbers below come straight from `artifacts/metrics.json` after `salescomp360 data && salescomp360 run`
(seed 42). They are produced by the code in this repo, not typed in by hand.

**Scale:** 18 raw extracts (38,938 rows), 52 sales people (account execs, key account managers, overlay
specialists, area managers, regional directors) across 2 regions, 7 areas, 37 territories, 1,030 accounts,
36 products, 7 currencies (USD, CAD, BRL, MXN, ARS, CLP, COP). The gold crediting ledger holds 59,795 credit
rows, and the engine writes 331 auditable payout lines. Full build + calculation: about 10 seconds on a laptop.

| Headline | Value |
|---|---|
| Net revenue (USD at actual FX) | **$106.4M** ($107.3M at plan FX) |
| Incentive payout | **$2.68M** |
| Incentive cost of sales | **2.52%** of revenue (4.07% of gross margin) |
| Total comp cost of sales (base + incentive) | 6.14% |
| Individual contributors at or above quota | 60.5% (median attainment 105.4%, P10 80.1%, P90 138.7%) |
| Pay-for-performance (Spearman, attainment vs payout % of target) | **0.969** |
| Avg payout % of target: reps below 100% vs at/above 100% | 84% vs 149% |
| Quota fairness: Spearman(quota-to-potential index, attainment) | **-0.61** |
| Year-end liability forecast made at Q3 close vs actual | **-1.6%** of annual payout (-3.0% of the remaining Q4 liability) |
| Data quality | 25 checks, 0 failed, 3 warnings (8 orphan rows quarantined, 73 duplicates collapsed, 260 vacancy credits sent to house) |
| Controls | 10 controls, 3 with exceptions (C01 unsigned plans x2, C05 self-approved quota changes x2, C06 windfall deals x7) |

**Incentive cost of sales by country**

| Country | Revenue (USD) | Incentive (USD) | Incentive CoS |
|---|---:|---:|---:|
| US | 75.39M | 1.82M | 2.42% |
| Canada | 11.51M | 0.34M | 2.97% |
| Brazil | 10.27M | 0.26M | 2.52% |
| Mexico | 4.56M | 0.13M | 2.93% |
| Chile | 2.05M | 0.04M | 2.15% |
| Argentina | 1.81M | 0.05M | 2.50% |
| Colombia | 0.82M | 0.03M | 3.77% |

**What-if plan modelling** (the full engine re-run against the actual year)

| Scenario | Payout change | Incentive CoS |
|---|---:|---:|
| Baseline | - | 2.52% |
| Accelerators +50% | +$256K (+9.6%) | 2.76% |
| Accelerators -50% | -$256K (-9.6%) | 2.28% |
| Cap payout factor at 1.8x | -$53K (-2.0%) | 2.47% |
| Raise threshold to 70% attainment | -$103K (-3.9%) | 2.42% |
| Flatten product-mix multipliers | -$175K (-6.6%) | 2.35% |
| No SPIFFs | -$87K (-3.3%) | 2.44% |

**What the analytics surfaced (by design, from hidden drivers the analytics never see):**

* **Quotas, not just performance, decided outcomes.** Territories with a high quota-to-potential index
  attain less (rho = -0.61). The toughest quota, US_WEST-G01 (index 1.26), finished at 59.6% while the
  easiest, CANADA-K01 (0.87), finished at 133.5%. That makes them candidates for quota relief or re-phasing.
* **The plan pays for performance.** Payout tracks attainment almost monotonically (rho = 0.97), the top
  attainment quartile takes 38% of IC payout, and no individual contributor fell below the 50% payout threshold.
* **Constant currency matters.** Measuring attainment at fixed plan FX shielded reps from a $0.89M
  revenue gap between plan and actual rates, mostly from BRL and the ARS devaluation.
* **Leakage is visible.** $2.46M of revenue was credited to the house during vacancies, overlay specialists
  cost $221K on top of primary credit, and one AE is a payout outlier (z = 2.2, 210% of target at 158%).

A sample rep statement is committed at [`artifacts/sample_statement.html`](artifacts/sample_statement.html).

---

## Architecture

```mermaid
flowchart LR
    subgraph Sources["Raw landing zone (CSV extracts)"]
        ERP["ERP: invoices, credit memos,<br/>orders, products, FX"]
        CRM["CRM / SPM: territories, alignments,<br/>split rules, overlay coverage, quotas"]
        HR["HR: reps, hierarchy, hires,<br/>transfers, terminations, plan assignments"]
    end

    subgraph DuckDB["DuckDB warehouse"]
        B["bronze.*<br/>as-landed, all VARCHAR,<br/>lineage columns"]
        S["silver.*<br/>typed, de-duplicated,<br/>FX-converted, quarantine"]
        G["gold.credit_ledger<br/>gold.rep_quarter_quota<br/>gold.fact_revenue<br/>gold.payout_lines"]
        B --> S --> G
    end

    DQ{{"Data quality gate<br/>25 checks + crediting reconciliation"}}
    PLANS[/"conf/plans.yaml<br/>plan book (versioned)"/]
    ENG["Comp engine<br/>curves, YTD advances, true-ups,<br/>draws, MBOs, SPIFFs, clawbacks"]
    AN["Analytics<br/>CoS, P4P, fairness, leakage,<br/>liability forecast, what-if"]
    GOV["Governance<br/>10 SOX-style controls,<br/>statements, disputes"]
    AI["Comp-analyst copilot<br/>LLM (optional) + grounded<br/>template fallback"]

    Sources --> B
    S --> DQ --> G
    G --> ENG
    PLANS --> ENG
    ENG -->|"payout lines + audit inputs"| G
    ENG --> AN
    ENG --> GOV
    GOV --> AI

    AN --> API["FastAPI"]
    GOV --> API
    AI --> API
    AN --> UI["Streamlit dashboard"]
    GOV --> UI
    AI --> UI
    ENG --> CLI["CLI: salescomp360"]
```

### Crediting (gold layer, SQL)

Every invoice line is credited **as of its crediting date** with effective-dated joins:

1. **Clawback window.** A credit memo (return, cancellation or price adjustment) inside the 180-day window
   is credited against the *original* sale's date, to the *original* reps. Outside the window it goes to
   the house and nobody is clawed back.
2. **Account alignment.** The account's territory on that date. The July realignment moves accounts
   between territories mid-year.
3. **Split credit.** Shared IDN accounts split 70/30 between the key account territory and the account's
   home geo territory.
4. **Territory to rep.** The rep holding the territory on that date. Vacancies credit `HOUSE`, and a mid-year
   transfer credits each rep only for their own days.
5. **Overlay.** Molecular specialists receive 100% overlay (double) credit on molecular products in their area.
6. **Rollups.** Area managers and regional directors receive rollup credit for their whole area or region.

The DQ gate proves the ledger reconciles: primary credit, house included, equals net invoiced revenue,
and every invoice line's primary split sums to 100%.

## Plan mechanics

Plans live in [`src/salescomp360/conf/plans.yaml`](src/salescomp360/conf/plans.yaml) and are validated
into typed models: weights sum to 1, curves are monotonic, and product categories and SPIFF plan
references are checked. The plan book's content hash (`plan_version`) is stamped on every payout line.

| Plan | Roles | Quota component | Curve (attainment -> factor) | Other |
|---|---|---|---|---|
| `AE_CORE` | Account exec | 80% revenue, product mix: reagents x1.15, software x1.10, instruments x0.85 | 50%->0.25, 100%->1.0, 125%->1.75 (accelerator), 150%->2.1, 200%->2.4 (decelerator, cap) | 20% MBO, recoverable 3-month draw |
| `KAM_STRATEGIC` | Key account manager | 70% revenue, reagents x1.20 | 60%->0.3, 100%->1.0, 120%->1.6, 160%->2.0 | 30% MBO, non-recoverable draw |
| `SPEC_OVERLAY` | Molecular specialist | 85% overlay revenue | 50%->0.2, 100%->1.0, 130%->1.9, 200%->2.5 | 15% MBO |
| `MGR_ROLLUP` | Area manager, regional director | 75% team rollup | 80%->0.5, 100%->1.0, 120%->1.5, 150%->1.8 | 25% MBO |

**How a payout is calculated**

* **Attainment** = product-mix-weighted credit / prorated quota, **year to date**, in USD at **fixed plan
  FX rates** (constant currency).
* **Quarterly advance**: `target_YTD x min(curve(attainment_YTD), advance_cap) - paid_to_date`.
  Accelerators are deferred to the year end.
* **Annual true-up** (Q4, or final settlement in the termination quarter) applies the full curve and nets
  everything paid. A negative quarter is carried forward, and a negative settlement is booked as a clawback.
* **Period-close semantics**: each quarter only sees transactions posted by its close date. A return posted
  in May against a March sale lowers Q1 credit, and the Q2 payment nets it.
* **Proration**: targets prorate by days in plan, and quotas by days the rep held each territory.
* **Draws**: new hires get a guaranteed minimum for their first months. Recoverable draws are netted later,
  non-recoverable draws are not.
* **MBOs** pay at year end on an approved score (capped at 1.2) and are forfeited on termination.
* **SPIFFs**: a per-unit Q2 molecular placement SPIFF (capped at 4 units, clawed back on cancellation) and
  an H2 software-attach SPIFF (4% of software revenue).
* Payouts are made in the rep's **local currency**. Cost reporting converts at the actual rate of the
  payment month.

Every payout line stores `calc_run_id`, `plan_version`, YTD credit, quota, attainment, factor, earned,
paid-to-date, FX rate, a human-readable explanation and a JSON snapshot of its inputs. For example:

```
TRUE_UP revenue: YTD attainment 103.3% -> factor 1.099; earned YTD 51,887 minus paid 35,303 = 16,584 USD
```

## Governance

| Control | Objective |
|---|---|
| C01 | Every paid rep has e-signed the plan they are paid on |
| C02 | Quota earnings <= 2.6x prorated target incentive |
| C03 | Primary credit (house included) reconciles to net invoiced revenue |
| C04 | No payout dated after a rep's final settlement quarter |
| C05 | Quota changes approved by someone other than the requester (segregation of duties) |
| C06 | Any single sale > 15% of annual quota is routed for windfall review |
| C07 | An independent re-run reproduces every line (id, period, amount) |
| C08 | Every line carries run id, plan version, inputs snapshot and a valid plan assignment |
| C09 | Monthly FX rates exist for every pay currency |
| C10 | The data quality gate passed before calculation |

The generator plants a few governance problems on purpose (two unsigned plans, two self-approved quota
changes), and the controls catch them. **Rep statements** are printable HTML (or CSV) with every line,
its explanation and its line id. A **dispute workflow** (`OPEN -> UNDER_REVIEW -> APPROVED/REJECTED ->
RESOLVED`, or `WITHDRAWN`) enforces segregation of duties (submitters cannot approve their own dispute) and
records the adjustment to book.

## Comp-analyst copilot (AI)

`Copilot.ask(statement, question)` answers questions like *"Explain my statement"*, *"Why is my payout
low?"*, *"How much more do I need for the next tier?"*, *"When are accelerators paid?"* or *"Was anything
clawed back?"*

* **Without an API key** (the default, and what CI runs): a deterministic template provider routes the
  question to an intent and answers from the statement facts.
* **With `OPENAI_API_KEY`**: any OpenAI-compatible endpoint (OpenAI, Azure proxies, Ollama, vLLM) answers
  instead. The model only sees a compact facts JSON for that one rep.
* **Guardrails**: every number in an LLM answer must match a number in the facts (within rounding), the
  answer is length-bounded and must not mention other reps. On any violation or error the copilot falls
  back to the template and records why (`fallback_reason`).

```
$ salescomp360 ask --rep R027 "How much more do I need to reach the next tier?"
[template | intent=next_tier]
At 103.3% attainment the next curve point is 125% (factor 1.75). That needs about 644,039 USD more
credited revenue at plan FX. Product mix matters: credit is weighted reagent x1.15, instrument x0.85,
service x1.0, software x1.1 before attainment is measured. Ten more points of attainment would move
the factor to 1.399.
```

## Liability forecast and what-if

* **Forecast**: at a quarter close, each rep's remaining quarters are projected at their YTD attainment
  pace times the remaining phased quota (keeping their YTD product mix). The **full plan mechanics** are
  then re-run (curves, caps, true-up, MBO, SPIFFs). The result is back-tested against the actual year end:
  -1.6% error on the annual payout.
* **What-if**: `Scenario(accelerator_scale, payout_cap, threshold, mix_overrides, spiffs_enabled)` rewrites
  the plan book and re-runs the engine on the actual year, reporting the cost change by role and the new
  cost of sales. It is available from the CLI, the API (`POST /whatif`) and the dashboard sliders.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,dashboard]"

salescomp360 data        # generate raw extracts -> bronze/silver/gold -> DQ gate
salescomp360 run         # payouts, analytics, forecast, what-if, controls, statements
salescomp360 demo        # headline metrics + copilot explanation for a sample rep

salescomp360 report --rep R027             # write an HTML statement (or --format csv)
salescomp360 whatif --accel 1.5 --cap 2.0  # model a plan change
salescomp360 ask --rep R027 "Why is my payout low?"
salescomp360 controls

make serve       # FastAPI on :8000  (docs at /docs)
make dashboard   # Streamlit on :8501
make docker      # both, via docker compose
```

`make test` runs the test suite, and `make lint` runs ruff check plus ruff format --check. CI runs the same
commands and then an end-to-end smoke (data -> run -> report -> controls -> what-if -> demo).

### API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness + whether the LLM is enabled |
| GET | `/reps?role=` | Reps with attainment and payout |
| GET | `/reps/{id}/statement` (`.html`, `.csv`) | Rep statement with every payout line |
| GET | `/reps/{id}/explain?question=` | Copilot answer |
| GET | `/analytics/summary` | All metrics |
| GET | `/controls` | Control results with exceptions |
| POST | `/whatif` | Plan-change scenario |
| GET/POST | `/disputes`, `/disputes/{id}/transition` | Dispute workflow |

## Design decisions

* **DuckDB + plain SQL files, run in order by Python.** It is a real warehouse with zero infrastructure:
  the medallion layers are inspectable (`duckdb data/salescomp360.duckdb`), and each model is a SQL file
  that could move to dbt without rewriting.
* **Crediting in SQL, comp math in Python.** Crediting is set-based joining over effective dates, which
  SQL does best. Payout math is stateful (YTD netting, draws, caps), which reads and tests better as small
  pure functions (`curve_factor`, `settle_component`).
* **YTD cumulative settlement.** It is the industry-standard way to make true-ups, returns, late credits
  and mid-period changes self-correcting without special cases.
* **Constant-currency attainment, local-currency pay.** Reps are not rewarded or punished for FX moves
  (the ARS devaluation alone moves revenue by hundreds of thousands of dollars), while finance still sees
  true USD cost.
* **Point-in-time reproducibility.** `EngineInputs.cut(as_of)` replays what was known at any close. The
  same mechanism powers the forecast back-test, and control C07 re-runs the engine to prove every stored
  line.
* **Hidden drivers.** Rep skill and quota bias shape the synthetic data but are never written out, so the
  analytics have to discover them, as they would in real life.
* **AI that cannot invent numbers.** The copilot is useful without a key, and the LLM path has a numeric
  grounding guardrail, because a comp explanation with a wrong number is worse than none.

## Project layout

```
src/salescomp360/
  generate.py      seeded synthetic data (org, HR events, accounts, invoices, FX, quotas, plans)
  sql/10_silver.sql, sql/20_gold.sql   medallion models (crediting ledger, quotas, revenue fact)
  pipeline.py      bronze load + SQL model runner      quality.py   DQ gate
  conf/plans.yaml  plan book                           plans.py     validated plan models
  engine.py        comp engine (curves, settlement, draws, MBO, SPIFF, audit lines)
  analytics.py     CoS, P4P, attainment, leakage, fairness, forecast, what-if
  governance.py    SOX-style controls, statements (HTML/CSV), dispute workflow
  copilot.py       comp-analyst copilot (LLM optional, grounded template fallback)
  workflow.py      orchestration     cli.py   CLI     api.py   FastAPI
app/dashboard.py   Streamlit dashboard
tests/             85 tests: comp math edge cases, engine scenarios, pipeline/crediting, controls,
                   copilot guardrails, API, CLI, dashboard smoke
artifacts/         committed sample outputs: metrics.json, dq_report.json, controls_report.json,
                   sample_statement.html
```

## Limitations and next steps

* One plan year, with quarterly settlement. Monthly periods and multi-year clawbacks would extend the
  same YTD model.
* Disputes persist to a JSON file. A real deployment would keep them in the warehouse behind auth.
* Statements are HTML (print to PDF from the browser). Native PDF rendering was left out to keep
  dependencies free.
* Natural next steps: dbt port of the SQL models, Airflow/Dagster scheduling per period close, and
  row-level security for manager views.

## License

MIT. See [LICENSE](LICENSE). Built by Ramakrishna Chepuri as a portfolio project. The company and data are fictional.
