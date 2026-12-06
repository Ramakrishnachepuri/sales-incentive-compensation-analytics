"""Command line interface: ``salescomp360 data|run|report|whatif|ask|controls|demo``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from salescomp360.config import Paths
from salescomp360.generate import GeneratorConfig


def _paths(args: argparse.Namespace) -> Paths:
    kw = {}
    if args.data_dir:
        kw["data_dir"] = Path(args.data_dir)
    if args.artifacts_dir:
        kw["artifacts_dir"] = Path(args.artifacts_dir)
    return Paths(**kw)


def _headline(metrics: dict) -> str:
    c, p, a = metrics["cost_of_sales"], metrics["pay_for_performance"], metrics["attainment"]
    f, q, ctl = metrics["liability_forecast"], metrics["quota_fairness"], metrics["controls"]
    return "\n".join(
        [
            f"Net revenue (USD actual FX)      {c['net_revenue_usd']:>16,.0f}",
            f"Incentive payout (USD)           {c['incentive_payout_usd']:>16,.0f}",
            f"Incentive cost of sales          {c['incentive_cos_pct']:>15.2f}%",
            f"Reps at/above quota (ICs)        {a['pct_reps_at_or_above_quota']:>15.1%}",
            f"Median IC attainment             {a['median_attainment']:>15.1%}",
            f"Pay-for-performance (Spearman)   {p['spearman_attainment_vs_payout']:>16.3f}",
            f"Quota index vs attainment (rho)  {q['spearman_quota_index_vs_attainment']:>16.3f}",
            f"Q3 liability forecast error      {f['forecast_error_pct_of_annual']:>15.2f}% of annual payout",
            f"Controls with exceptions         {ctl['n_exceptions']:>13} / {ctl['n_controls']} "
            f"({', '.join(ctl['exceptions'])})",
        ]
    )


def cmd_data(args: argparse.Namespace) -> int:
    from salescomp360.workflow import build_data

    out = build_data(_paths(args), GeneratorConfig(seed=args.seed))
    dq = out["dq"]
    print(f"raw extracts: {sum(out['raw'].values()):,} rows across {len(out['raw'])} files")
    print(f"warehouse tables: {len(out['tables'])}; credit ledger rows: {out['tables']['gold.credit_ledger']:,}")
    print(f"data quality: {dq['n_checks']} checks, {dq['n_failed']} failed, {dq['n_warn']} warnings (handled)")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from salescomp360.workflow import run_comp

    res = run_comp(_paths(args))
    print(f"calculated {len(res['lines'])} payout lines for {len(res['summary'])} reps")
    print(_headline(res["metrics"]))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from salescomp360.governance import render_statement_html, statement_csv, statement_data
    from salescomp360.workflow import load_results

    paths = _paths(args)
    res = load_results(paths)
    if not args.rep:
        print(_headline(res.metrics))
        return 0
    st = statement_data(args.rep, res.lines, res.summary)
    out = Path(args.out or paths.artifacts_dir / f"statement_{args.rep}.{args.format}")
    out.write_text(render_statement_html(st) if args.format == "html" else statement_csv(st), encoding="utf-8")
    print(f"wrote {out}")
    return 0


def cmd_whatif(args: argparse.Namespace) -> int:
    from salescomp360.analytics import Scenario, what_if
    from salescomp360.workflow import load_results

    res = load_results(_paths(args))
    sc = Scenario(
        name="cli",
        accelerator_scale=args.accel,
        payout_cap=args.cap,
        threshold=args.threshold,
        spiffs_enabled=not args.no_spiffs,
    )
    rev = res.metrics["cost_of_sales"]["net_revenue_usd"]
    print(json.dumps(what_if(res.plans, res.inputs, [sc], res.lines, revenue_usd=rev)[0], indent=2))
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    from salescomp360.copilot import Copilot, provider_from_env
    from salescomp360.governance import statement_data
    from salescomp360.workflow import load_results

    res = load_results(_paths(args))
    st = statement_data(args.rep, res.lines, res.summary)
    ans = Copilot(res.plans, provider_from_env()).ask(st, args.question)
    print(f"[{ans.generated_by} | intent={ans.intent}]\n{ans.answer}")
    return 0


def cmd_controls(args: argparse.Namespace) -> int:
    from salescomp360.workflow import load_results

    res = load_results(_paths(args))
    for c in res.controls["controls"]:
        print(f"{c['control_id']}  {c['status']:<9}  {c['n_exceptions']:>3}  {c['name']}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from salescomp360.copilot import Copilot, provider_from_env
    from salescomp360.governance import statement_data
    from salescomp360.workflow import build_data, load_results, run_comp, sample_rep

    paths = _paths(args)
    if args.rebuild or not paths.warehouse.exists():
        build_data(paths, GeneratorConfig(seed=args.seed))
        run_comp(paths)
    elif not (paths.artifacts_dir / "metrics.json").exists():
        run_comp(paths)
    res = load_results(paths)
    print("== SalesComp360 FY headline (synthetic data, fictional company) ==")
    print(_headline(res.metrics))
    rep = args.rep or sample_rep(res.summary)
    st = statement_data(rep, res.lines, res.summary)
    copilot = Copilot(res.plans, provider_from_env())
    for q in ("Explain my statement", "How much more do I need to reach the next tier?"):
        ans = copilot.ask(st, q)
        print(f"\n== Copilot ({ans.generated_by}) for {st['rep_name']} ({rep}): {q}\n{ans.answer}")
    return 0


def cmd_ensure(args: argparse.Namespace) -> int:
    from salescomp360.workflow import ensure_built

    ensure_built(_paths(args))
    print("artifacts ready")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="salescomp360", description=__doc__)
    parser.add_argument("--data-dir")
    parser.add_argument("--artifacts-dir")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("data", help="generate synthetic data, build bronze/silver/gold, run DQ checks")
    p.add_argument("--seed", type=int, default=42)
    p.set_defaults(func=cmd_data)
    sub.add_parser("run", help="calculate payouts, analytics, controls, statements").set_defaults(func=cmd_run)
    p = sub.add_parser("report", help="print headline metrics, or write one rep's statement")
    p.add_argument("--rep")
    p.add_argument("--format", choices=["html", "csv"], default="html")
    p.add_argument("--out")
    p.set_defaults(func=cmd_report)
    p = sub.add_parser("whatif", help="model a plan change against the actual year")
    p.add_argument("--accel", type=float, default=1.0, help="scale accelerators above 100%% (1.0 = as is)")
    p.add_argument("--cap", type=float, default=None, help="cap the payout factor")
    p.add_argument("--threshold", type=float, default=None, help="raise the payout threshold")
    p.add_argument("--no-spiffs", action="store_true")
    p.set_defaults(func=cmd_whatif)
    p = sub.add_parser("ask", help="ask the comp-analyst copilot about a rep's statement")
    p.add_argument("--rep", required=True)
    p.add_argument("question", nargs="?", default="Explain my statement")
    p.set_defaults(func=cmd_ask)
    sub.add_parser("controls", help="list SOX-style control results").set_defaults(func=cmd_controls)
    p = sub.add_parser("demo", help="end-to-end demo with copilot explanations")
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--rep")
    p.set_defaults(func=cmd_demo)
    sub.add_parser("ensure-artifacts", help="build everything if missing (used by Docker)").set_defaults(
        func=cmd_ensure
    )
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
