"""Medallion pipeline: raw CSV landing zone -> bronze -> silver -> gold in DuckDB.

* bronze: every raw file loaded as-is (all VARCHAR) with lineage columns
* silver: typed, conformed, de-duplicated; unusable rows quarantined with a reason
* gold:   crediting ledger (territory, split, overlay, manager/director rollup,
          clawback-window aware), rep-quarter credit and quota facts, revenue fact

SQL lives in ``salescomp360/sql`` and is executed in file-name order.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from salescomp360.config import PLAN_YEAR, SQL_DIR, Paths
from salescomp360.plans import PlanBook

RAW_TABLES = (
    "org_units",
    "territories",
    "reps",
    "rep_territory_assignments",
    "overlay_coverage",
    "products",
    "accounts",
    "account_alignments",
    "split_rules",
    "orders",
    "invoice_lines",
    "fx_rates_monthly",
    "fx_rates_plan",
    "quotas",
    "quota_change_log",
    "plan_assignments",
    "mbo_scores",
    "plan_acknowledgements",
)


def connect(paths: Paths, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(paths.warehouse), read_only=read_only)


def load_bronze(con: duckdb.DuckDBPyConnection, raw_dir: Path) -> dict[str, int]:
    con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
    counts = {}
    for name in RAW_TABLES:
        path = raw_dir / f"{name}.csv"
        if not path.exists():
            raise FileNotFoundError(f"raw extract missing: {path}")
        con.execute(
            f"""
            CREATE OR REPLACE TABLE bronze.{name} AS
            SELECT *, '{path.name}' AS _source_file, current_timestamp AS _ingested_at
            FROM read_csv('{path.as_posix()}', header = true, all_varchar = true)
            """
        )
        counts[name] = con.execute(f"SELECT count(*) FROM bronze.{name}").fetchall()[0][0]
    return counts


def render_sql(text: str, params: dict[str, object]) -> str:
    for key, value in params.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text


def run_sql_models(con: duckdb.DuckDBPyConnection, params: dict[str, object]) -> list[str]:
    ran = []
    for path in sorted(SQL_DIR.glob("*.sql")):
        con.execute(render_sql(path.read_text(encoding="utf-8"), params))
        ran.append(path.name)
    return ran


def build_warehouse(paths: Paths, plans: PlanBook) -> dict:
    paths.ensure()
    if paths.warehouse.exists():
        paths.warehouse.unlink()
    with connect(paths) as con:
        bronze = load_bronze(con, paths.raw_dir)
        models = run_sql_models(con, {"clawback_window_days": plans.clawback_window_days, "plan_year": PLAN_YEAR})
        layer_counts = {
            f"{schema}.{table}": con.execute(f"SELECT count(*) FROM {schema}.{table}").fetchall()[0][0]
            for schema, table in con.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('silver', 'gold') ORDER BY 1, 2"
            ).fetchall()
        }
    return {"bronze": bronze, "models": models, "tables": layer_counts}
