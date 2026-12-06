"""Seeded synthetic data generator for Veridia Diagnostics (a fictional company).

Produces the raw landing zone (CSV files, as they would arrive from ERP, CRM and HR
extracts) for one plan year across the Americas:

* sales org: region > area > territory > rep, with account execs, key account managers,
  molecular overlay specialists, area managers and regional directors
* HR events: mid-year hires (with draws), a termination, a territory transfer, vacancies
* products with margins: instruments, reagents/consumables, service contracts, software
* accounts (hospitals, reference labs, IDNs, GPOs), effective-dated account alignments
  with a July realignment, and split-credit rules for shared IDN accounts
* invoice lines in local currency (USD, CAD, BRL, MXN, ARS, CLP, COP) with returns,
  cancellations and price adjustments, plus monthly actual and fixed plan FX rates
* territory and overlay quotas, quota change log, plan assignments, MBO scores and plan
  acknowledgements (with a few deliberate governance exceptions)
* light, realistic dirt: duplicate rows, messy currency codes, orphan and incomplete lines

Hidden drivers (rep skill, territory potential bias) shape outcomes but are never written
out, so analytics have to discover them from the data like they would in real life.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from salescomp360.config import PLAN_YEAR, YEAR_END, YEAR_START

CURRENCY = {"US": "USD", "CA": "CAD", "BR": "BRL", "MX": "MXN", "AR": "ARS", "CL": "CLP", "CO": "COP"}
PLAN_FX = {"USD": 1.0, "CAD": 1.36, "BRL": 5.40, "MXN": 18.50, "ARS": 1050.0, "CLP": 930.0, "COP": 4100.0}
# monthly drift of the actual rate vs plan (ARS devalues fast, others wander)
FX_DRIFT = {"USD": 0.0, "CAD": 0.002, "BRL": 0.006, "MXN": -0.003, "ARS": 0.028, "CLP": 0.004, "COP": 0.003}
COST_INDEX = {"US": 1.0, "CA": 0.85, "BR": 0.45, "MX": 0.40, "AR": 0.35, "CL": 0.45, "CO": 0.38}
MARKET_INDEX = {"US": 1.0, "CA": 0.80, "BR": 0.50, "MX": 0.45, "AR": 0.40, "CL": 0.50, "CO": 0.40}

# area_id, area name, region, [(country, n_geo_territories)], has key-account territory, has specialist
AREAS = [
    ("US_EAST", "US East", "NA", [("US", 6)], True, True),
    ("US_CENTRAL", "US Central", "NA", [("US", 6)], True, True),
    ("US_WEST", "US West", "NA", [("US", 6)], True, True),
    ("CANADA", "Canada", "NA", [("CA", 3)], True, True),
    ("BRAZIL", "Brazil", "LATAM", [("BR", 4)], True, True),
    ("MEXICO", "Mexico", "LATAM", [("MX", 3)], False, False),
    ("SOUTH_CONE", "Southern Cone & Andean", "LATAM", [("AR", 2), ("CL", 1), ("CO", 1)], False, False),
]
REGIONS = {"NA": "North America", "LATAM": "Latin America"}

ROLE_TI_USD = {"ACCOUNT_EXEC": 55_000, "KAM": 70_000, "SPECIALIST": 45_000, "MANAGER": 60_000, "DIRECTOR": 85_000}
ROLE_BASE_RATIO = {"ACCOUNT_EXEC": 1.5, "KAM": 1.85, "SPECIALIST": 2.3, "MANAGER": 1.9, "DIRECTOR": 1.9}

SEASONALITY = np.array([0.92, 0.95, 1.02, 0.97, 1.00, 1.03, 0.95, 0.93, 1.02, 1.03, 1.05, 1.13])
CATEGORY_MIX = {"REAGENT": 0.55, "INSTRUMENT": 0.23, "SERVICE": 0.15, "SOFTWARE": 0.07}
FAMILY_WEIGHTS = {"CHEMISTRY": 0.30, "IMMUNOASSAY": 0.30, "HEMATOLOGY": 0.20, "MOLECULAR": 0.20}

FIRST = (
    "Ana Bruno Carla Diego Elena Felipe Gabriela Hector Isabel Javier Karen Lucas Mariana Nicolas Olivia "
    "Pablo Quinn Rafael Sofia Tomas Valeria William Ximena Yusuf Zoe Aiden Beatriz Camila Daniel Emma Fernando "
    "Grace Hannah Ivan Julia Kevin Laura Marco Natalia Owen Priya Ricardo Sara Thiago Uma Victor Wendy"
).split()
LAST = (
    "Almeida Barros Castillo Duarte Esposito Fontaine Guerrero Hughes Ibarra Jensen Kowalski Lindqvist Moreau "
    "Navarro Okafor Pereira Quintero Rossi Salazar Tanaka Ueda Vargas Whitfield Xavier Yamamoto Zuniga Becker "
    "Carvalho Delgado Ferreira Gallagher Hoffman Iglesias Moreno Novak Ortega Paredes Ramos Silva Torres"
).split()
PLACE = (
    "Maplewood Riverside Lakeshore Cedar Summit Harbor Pinecrest Granite Willow Northgate Bayview Oakridge "
    "Highland Brookfield Fairview Silverlake Redstone Clearwater Ashford Kingsbridge Meadowbrook Stonegate "
    "Westfield Eastview Sunnyvale Bellmont Crescent Elmhurst Foxhill Glenwood"
).split()


@dataclass(frozen=True)
class GeneratorConfig:
    seed: int = 42
    accounts_per_geo_territory: int = 30
    accounts_per_key_account_territory: int = 14
    dirty: bool = True


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _month_index(d: date) -> int:
    return d.month - 1


def _fx_tables(rng: np.random.Generator) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = []
    for ccy, plan in PLAN_FX.items():
        level = plan
        for m in range(12):
            if ccy != "USD":
                level = level * (1 + FX_DRIFT[ccy] + rng.normal(0, 0.012))
            rows.append({"currency": ccy, "month": date(PLAN_YEAR, m + 1, 1), "rate_per_usd": round(level, 6)})
    actual = pd.DataFrame(rows)
    plan_df = pd.DataFrame([{"currency": c, "plan_year": PLAN_YEAR, "rate_per_usd": r} for c, r in PLAN_FX.items()])
    return actual, plan_df


def _products(rng: np.random.Generator) -> pd.DataFrame:
    spec = {
        "INSTRUMENT": ((60_000, 320_000), (0.33, 0.43), ["Analyzer", "System", "Workcell"]),
        "REAGENT": ((350, 2_800), (0.66, 0.75), ["Reagent Kit", "Assay Panel", "Calibrator Pack"]),
        "SERVICE": ((8_000, 38_000), (0.50, 0.60), ["Service Plan"]),
        "SOFTWARE": ((5_000, 28_000), (0.82, 0.88), ["Middleware License", "Analytics Suite"]),
    }
    codes = {"CHEMISTRY": "CH", "IMMUNOASSAY": "IA", "HEMATOLOGY": "HE", "MOLECULAR": "MX"}
    rows = []
    i = 0
    for family, code in codes.items():
        for category, ((lo, hi), (mlo, mhi), names) in spec.items():
            for name in names:
                i += 1
                rows.append(
                    {
                        "product_id": f"P{i:03d}",
                        "product_name": f"{family.title()} {name} {code}-{100 + 7 * i}",
                        "product_family": family,
                        "product_category": category,
                        "list_price_usd": round(float(rng.uniform(lo, hi)), -1 if category != "REAGENT" else 0),
                        "gross_margin_pct": round(float(rng.uniform(mlo, mhi)), 3),
                    }
                )
    return pd.DataFrame(rows)


def _name(rng: np.random.Generator, used: set[str]) -> str:
    while True:
        n = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        if n not in used:
            used.add(n)
            return n


def generate(cfg: GeneratorConfig = GeneratorConfig()) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(cfg.seed)
    fx_actual, fx_plan = _fx_tables(rng)
    products = _products(rng)

    # ---------------------------------------------------------------- org + territories
    org_rows, terr_rows = [], []
    for rid, rname in REGIONS.items():
        org_rows.append({"org_unit_id": rid, "org_unit_name": rname, "level": "REGION", "parent_id": None})
    for area_id, area_name, region, countries, has_ka, _has_spec in AREAS:
        org_rows.append({"org_unit_id": area_id, "org_unit_name": area_name, "level": "AREA", "parent_id": region})
        n = 0
        for country, k in countries:
            for _ in range(k):
                n += 1
                terr_rows.append(
                    {
                        "territory_id": f"{area_id}-G{n:02d}",
                        "territory_name": f"{area_name} Geo {n}",
                        "area_id": area_id,
                        "country": country,
                        "territory_type": "GEO",
                    }
                )
        if has_ka:
            terr_rows.append(
                {
                    "territory_id": f"{area_id}-K01",
                    "territory_name": f"{area_name} Key Accounts",
                    "area_id": area_id,
                    "country": countries[0][0],
                    "territory_type": "KEY_ACCOUNT",
                }
            )
    org = pd.DataFrame(org_rows)
    territories = pd.DataFrame(terr_rows)
    area_region = {a[0]: a[2] for a in AREAS}
    area_country = {a[0]: a[3][0][0] for a in AREAS}

    # ---------------------------------------------------------------- reps + HR events
    used: set[str] = set()
    reps, assignments, skill = [], [], {}
    rep_seq = iter(range(1, 1000))

    def new_rep(role: str, area: str | None, country: str, hire: date, term: date | None = None) -> str:
        rid = f"R{next(rep_seq):03d}"
        reps.append(
            {
                "rep_id": rid,
                "rep_name": _name(rng, used),
                "role": role,
                "area_id": area,
                "region_id": area_region.get(area, area) if area else None,
                "country": country,
                "hire_date": hire,
                "termination_date": term,
            }
        )
        skill[rid] = float(np.exp(rng.normal(0, 0.14)))
        return rid

    def tenure_hire() -> date:
        return YEAR_START - timedelta(days=int(rng.integers(200, 3600)))

    directors = {}
    for region in REGIONS:
        directors[region] = new_rep("DIRECTOR", None, "US" if region == "NA" else "BR", tenure_hire())
        reps[-1]["region_id"] = region
    managers = {a[0]: new_rep("MANAGER", a[0], area_country[a[0]], tenure_hire()) for a in AREAS}
    specialists = {a[0]: new_rep("SPECIALIST", a[0], area_country[a[0]], tenure_hire()) for a in AREAS if a[5]}

    special = {
        "CANADA-G02": {"vacant_until": _d("2026-02-15")},
        "BRAZIL-G04": {"vacant_until": _d("2026-03-31")},
        "US_CENTRAL-K01": {"vacant_until": _d("2026-02-28")},
    }
    terr_rep: dict[str, str] = {}
    for t in territories.itertuples():
        role = "KAM" if t.territory_type == "KEY_ACCOUNT" else "ACCOUNT_EXEC"
        if t.territory_id in special:
            start = special[t.territory_id]["vacant_until"] + timedelta(days=1)
            rid = new_rep(role, t.area_id, t.country, start)
            skill[rid] *= 0.95
            assignments.append((rid, t.territory_id, start, YEAR_END))
        else:
            rid = new_rep(role, t.area_id, t.country, tenure_hire())
            terr_rep[t.territory_id] = rid
    # termination, transfer and backfill in US West
    leaver, mover = terr_rep["US_WEST-G03"], terr_rep["US_WEST-G05"]
    next(r for r in reps if r["rep_id"] == leaver)["termination_date"] = _d("2026-06-30")
    backfill = new_rep("ACCOUNT_EXEC", "US_WEST", "US", _d("2026-07-15"))
    for tid, rid in terr_rep.items():
        if rid == leaver:
            assignments.append((rid, tid, YEAR_START, _d("2026-06-30")))
        elif rid == mover:
            assignments.append((rid, tid, YEAR_START, _d("2026-06-30")))
            assignments.append((rid, "US_WEST-G03", _d("2026-07-01"), YEAR_END))
        else:
            assignments.append((rid, tid, YEAR_START, YEAR_END))
    assignments.append((backfill, "US_WEST-G05", _d("2026-07-15"), YEAR_END))

    reps_df = pd.DataFrame(reps)
    mgr_of = {}
    for r in reps:
        if r["role"] in ("ACCOUNT_EXEC", "KAM", "SPECIALIST"):
            mgr_of[r["rep_id"]] = managers[r["area_id"]]
        elif r["role"] == "MANAGER":
            mgr_of[r["rep_id"]] = directors[area_region[r["area_id"]]]
        else:
            mgr_of[r["rep_id"]] = None
    reps_df["manager_rep_id"] = reps_df["rep_id"].map(mgr_of)
    rta = pd.DataFrame(assignments, columns=["rep_id", "territory_id", "effective_start", "effective_end"])
    rta.insert(0, "assignment_id", [f"TA{i:04d}" for i in range(1, len(rta) + 1)])

    overlay = pd.DataFrame(
        [
            {
                "rep_id": rid,
                "area_id": area,
                "product_family": "MOLECULAR",
                "effective_start": YEAR_START,
                "effective_end": YEAR_END,
            }
            for area, rid in specialists.items()
        ]
    )

    # ---------------------------------------------------------------- accounts + alignment
    acct_rows, align_rows, split_rows = [], [], []
    a_seq = iter(range(1, 100000))
    terr_bias = {t: float(np.exp(rng.normal(0, 0.22))) for t in territories["territory_id"]}
    geo_by_area = territories[territories.territory_type == "GEO"].groupby("area_id")["territory_id"].apply(list)
    for t in territories.itertuples():
        mkt = MARKET_INDEX[t.country]
        if t.territory_type == "GEO":
            n, types = cfg.accounts_per_geo_territory, (["HOSPITAL"] * 7 + ["REFERENCE_LAB"] * 3)
        else:
            n, types = cfg.accounts_per_key_account_territory, ["IDN", "GPO"]
        for _ in range(n):
            atype = str(rng.choice(types))
            base = {"HOSPITAL": 450_000, "REFERENCE_LAB": 950_000, "IDN": 2_800_000, "GPO": 2_000_000}[atype]
            potential = base * mkt * terr_bias[t.territory_id] * float(np.exp(rng.normal(0, 0.55)))
            aid = f"A{next(a_seq):05d}"
            place = str(rng.choice(PLACE))
            name = {
                "HOSPITAL": f"{place} General Hospital",
                "REFERENCE_LAB": f"{place} Reference Laboratory",
                "IDN": f"{place} Health System",
                "GPO": f"{place} Purchasing Alliance",
            }[atype] + f" #{aid[1:]}"
            home_geo = str(rng.choice(geo_by_area[t.area_id])) if t.territory_type == "KEY_ACCOUNT" else None
            acct_rows.append(
                {
                    "account_id": aid,
                    "account_name": name,
                    "account_type": atype,
                    "country": t.country,
                    "currency": CURRENCY[t.country],
                    "annual_potential_usd": round(potential, 0),
                    "home_geo_territory_id": home_geo,
                }
            )
            align_rows.append([aid, t.territory_id, YEAR_START, YEAR_END])
            if home_geo and rng.random() < 0.4:
                split_rows += [[aid, t.territory_id, 0.7], [aid, home_geo, 0.3]]
    accounts = pd.DataFrame(acct_rows)
    align = pd.DataFrame(align_rows, columns=["account_id", "territory_id", "effective_start", "effective_end"])
    splits = pd.DataFrame(split_rows, columns=["account_id", "territory_id", "split_pct"])

    # July 1 realignment: move a few accounts between geo territories inside an area
    realign_date = _d("2026-07-01")
    moved: list[tuple[str, str, str]] = []
    for area in ("US_EAST", "US_CENTRAL", "US_WEST", "BRAZIL"):
        geos = geo_by_area[area]
        candidates = align[align.territory_id.isin(geos)]
        pick = candidates.sample(n=4 if area != "BRAZIL" else 2, random_state=int(rng.integers(1e9)))
        for row in pick.itertuples():
            dest = str(rng.choice([g for g in geos if g != row.territory_id]))
            moved.append((row.account_id, row.territory_id, dest))
    for aid, _src, dest in moved:
        idx = align.index[(align.account_id == aid)][0]
        align.loc[idx, "effective_end"] = realign_date - timedelta(days=1)
        align.loc[len(align)] = [aid, dest, realign_date, YEAR_END]
    align = align.sort_values(["account_id", "effective_start"]).reset_index(drop=True)

    # ---------------------------------------------------------------- demand simulation
    acct_ccy = dict(zip(accounts.account_id, accounts.currency, strict=True))

    rta_by_terr: dict[str, list[tuple[date, date, str]]] = {}
    for r in rta.itertuples():
        rta_by_terr.setdefault(r.territory_id, []).append((r.effective_start, r.effective_end, r.rep_id))
    align_by_acct: dict[str, list[tuple[date, date, str]]] = {}
    for r in align.itertuples():
        align_by_acct.setdefault(r.account_id, []).append((r.effective_start, r.effective_end, r.territory_id))

    def rep_at(territory: str, d: date) -> str | None:
        return next((rid for s, e, rid in rta_by_terr.get(territory, []) if s <= d <= e), None)

    hire_of = dict(zip(reps_df.rep_id, reps_df.hire_date, strict=True))

    def effort(territory: str, d: date) -> float:
        rid = rep_at(territory, d)
        if rid is None:
            return 0.80  # vacant territory: base business only
        months_in = (d - hire_of[rid]).days / 30.4
        ramp = 1.0 if months_in >= 4 else 0.65 + 0.0875 * max(months_in, 0)
        return skill[rid] * ramp

    prod_pool: dict[tuple[str, str], list[dict]] = {}
    for rec in products.to_dict("records"):
        prod_pool.setdefault((rec["product_category"], rec["product_family"]), []).append(rec)
    fam_names, fam_p = list(FAMILY_WEIGHTS), list(FAMILY_WEIGHTS.values())

    def pick_product(category: str) -> dict:
        fam = fam_names[int(rng.choice(len(fam_names), p=fam_p))]
        sub = prod_pool[(category, fam)]
        return sub[int(rng.integers(len(sub)))]

    lines = []
    l_seq = iter(range(1, 10_000_000))

    def add_line(aid: str, prod: dict, d: date, amount_usd: float, qty: int | None = None) -> None:
        ccy = acct_ccy[aid]
        unit_local = float(prod["list_price_usd"]) * PLAN_FX[ccy]
        disc = float(rng.uniform(0.0, 0.18))
        if qty is None:
            # unbiased stochastic rounding so small accounts are not inflated by a 1-unit minimum
            units = amount_usd / float(prod["list_price_usd"]) / (1 - disc)
            qty = int(units) + int(rng.random() < units - int(units))
            if qty == 0:
                return
        net_local = round(qty * unit_local * (1 - disc), 2)
        lid = next(l_seq)
        lines.append(
            {
                "invoice_line_id": f"IL{lid:07d}",
                "invoice_id": f"INV{aid[1:]}{d:%m%d}",
                "order_id": f"SO{aid[1:]}{d:%m%d}{prod['product_id'][1:]}",
                "account_id": aid,
                "product_id": prod["product_id"],
                "invoice_date": d,
                "quantity": qty,
                "unit_list_price_local": round(unit_local, 2),
                "net_amount_local": net_local,
                "currency": ccy,
                "line_type": "INVOICE",
                "original_invoice_line_id": None,
                "credit_reason": None,
            }
        )

    def territory_on(aid: str, d: date) -> str:
        return next(tid for s, e, tid in align_by_acct[aid] if s <= d <= e)

    for a in accounts.itertuples():
        annual = a.annual_potential_usd * float(rng.uniform(0.10, 0.22))
        has_service = rng.random() < 0.7
        has_software = rng.random() < 0.45
        for m in range(12):
            d_mid = date(PLAN_YEAR, m + 1, 15)
            e = effort(territory_on(a.account_id, d_mid), d_mid)
            month_budget = annual * SEASONALITY[m] / 12 * e
            # reagents: steady consumable pull-through
            n_reag = int(rng.integers(1, 4))
            for w in rng.dirichlet(np.ones(n_reag)):
                d = date(PLAN_YEAR, m + 1, int(rng.integers(1, 28)))
                amt = month_budget * CATEGORY_MIX["REAGENT"] * float(w) * float(np.exp(rng.normal(0, 0.25)))
                add_line(a.account_id, pick_product("REAGENT"), d, amt)
            # instruments: lumpy capital purchases
            avg_instr = 190_000.0
            lam = annual * CATEGORY_MIX["INSTRUMENT"] * SEASONALITY[m] * e / 12 / avg_instr
            for _ in range(int(rng.poisson(lam))):
                d = date(PLAN_YEAR, m + 1, int(rng.integers(1, 28)))
                qty = 1 if a.account_type not in ("IDN", "GPO") or rng.random() < 0.7 else int(rng.integers(2, 5))
                add_line(a.account_id, pick_product("INSTRUMENT"), d, 0, qty=qty)
        if has_service:
            m = int(rng.integers(0, 12))
            add_line(a.account_id, pick_product("SERVICE"), date(PLAN_YEAR, m + 1, 10), annual * 0.15)
        if has_software:
            m = int(rng.integers(0, 12))
            add_line(a.account_id, pick_product("SOFTWARE"), date(PLAN_YEAR, m + 1, 20), annual * 0.07)

    inv = pd.DataFrame(lines)
    cat_of = dict(zip(products.product_id, products.product_category, strict=True))
    inv_cat = inv.product_id.map(cat_of)

    # credits: returns, cancellations, price adjustments (referencing the original line)
    credits = []
    orders_cancelled = set()
    for row, cat in zip(inv.itertuples(), inv_cat, strict=True):
        r, r_adj = rng.random(), rng.random()
        if cat == "INSTRUMENT" and r < 0.08:
            lag, pct, reason = int(rng.integers(15, 260)), 1.0, "CANCELLATION"
        elif cat == "REAGENT" and r < 0.03:
            lag, pct, reason = int(rng.integers(5, 90)), float(rng.uniform(0.2, 1.0)), "RETURN"
        elif r_adj < 0.01:
            lag, pct, reason = int(rng.integers(5, 40)), float(rng.uniform(0.02, 0.10)), "PRICE_ADJUSTMENT"
        else:
            continue
        cd = row.invoice_date + timedelta(days=lag)
        if cd > YEAR_END:
            continue
        lid = next(l_seq)
        qty = -row.quantity if reason != "PRICE_ADJUSTMENT" else 0
        credits.append(
            {
                "invoice_line_id": f"IL{lid:07d}",
                "invoice_id": f"CM{lid:07d}",
                "order_id": row.order_id,
                "account_id": row.account_id,
                "product_id": row.product_id,
                "invoice_date": cd,
                "quantity": qty,
                "unit_list_price_local": row.unit_list_price_local,
                "net_amount_local": -round(row.net_amount_local * pct, 2),
                "currency": row.currency,
                "line_type": "CREDIT",
                "original_invoice_line_id": row.invoice_line_id,
                "credit_reason": reason,
            }
        )
        if reason == "CANCELLATION":
            orders_cancelled.add(row.order_id)
    inv = pd.concat([inv, pd.DataFrame(credits)], ignore_index=True)
    orders = (
        inv[inv.line_type == "INVOICE"]
        .groupby("order_id", as_index=False)
        .agg(account_id=("account_id", "first"), invoice_date=("invoice_date", "min"))
    )
    orders["order_date"] = [d - timedelta(days=int(rng.integers(0, 12))) for d in orders.invoice_date]
    orders["order_status"] = np.where(orders.order_id.isin(orders_cancelled), "CANCELLED", "BOOKED")
    orders = orders[["order_id", "account_id", "order_date", "order_status"]]

    # ---------------------------------------------------------------- quotas
    phasing = SEASONALITY.reshape(4, 3).mean(axis=1)
    phasing = phasing / phasing.sum()
    split_map = splits.groupby("account_id").apply(lambda g: dict(zip(g.territory_id, g.split_pct, strict=True)))
    exp_rev = accounts.set_index("account_id")["annual_potential_usd"] * 0.138  # prior-year run rate

    def territory_expected(asof: date) -> dict[str, float]:
        out: dict[str, float] = {}
        cur = align[(align.effective_start <= asof) & (align.effective_end >= asof)]
        for aid, tid in zip(cur.account_id, cur.territory_id, strict=True):
            shares = split_map.get(aid, {tid: 1.0})
            for t2, pct in shares.items():
                out[t2] = out.get(t2, 0.0) + exp_rev[aid] * pct
        return out

    exp_h1, exp_h2 = territory_expected(YEAR_START), territory_expected(realign_date)
    quota_rows, change_rows = [], []
    q_noise = {t: float(np.exp(rng.normal(0, 0.12))) for t in territories.territory_id}
    approvers = ["fin.ops.lead", "sales.ops.dir", "comp.admin.1"]
    for t in territories.territory_id:
        for q in range(1, 5):
            base = exp_h1.get(t, 0.0) * 1.05 * q_noise[t] * phasing[q - 1]
            quota_rows.append([f"QT-{t}-Q{q}", "TERRITORY", t, None, q, round(base, -2)])
            if q >= 3 and abs(exp_h2.get(t, 0.0) - exp_h1.get(t, 0.0)) > 1:
                new = exp_h2.get(t, 0.0) * 1.05 * q_noise[t] * phasing[q - 1]
                req = str(rng.choice(approvers))
                change_rows.append(
                    {
                        "change_id": f"QC{len(change_rows) + 1:03d}",
                        "quota_id": f"QT-{t}-Q{q}",
                        "territory_id": t,
                        "quarter": q,
                        "old_quota_usd": round(base, -2),
                        "new_quota_usd": round(new, -2),
                        "reason": "July account realignment",
                        "requested_by": req,
                        "approved_by": str(rng.choice([a for a in approvers if a != req])),
                        "approved_on": _d("2026-06-24"),
                    }
                )
                quota_rows[-1][5] = round(new, -2)
    # two segregation-of-duties exceptions (self-approved quota changes)
    for i in (0, 3):
        if i < len(change_rows):
            change_rows[i]["approved_by"] = change_rows[i]["requested_by"]
    mol_share = FAMILY_WEIGHTS["MOLECULAR"]
    for area, rid in specialists.items():
        area_terr = territories[territories.area_id == area].territory_id
        exp_area = sum(exp_h1.get(t, 0.0) for t in area_terr) * mol_share
        for q in range(1, 5):
            val = exp_area * 1.05 * float(np.exp(rng.normal(0, 0.06))) * phasing[q - 1]
            quota_rows.append([f"QO-{rid}-Q{q}", "OVERLAY", None, rid, q, round(val, -2)])
    quotas = pd.DataFrame(
        quota_rows, columns=["quota_id", "quota_type", "territory_id", "rep_id", "quarter", "quota_usd"]
    )
    quota_changes = pd.DataFrame(change_rows)

    # ---------------------------------------------------------------- plans, MBOs, acks
    role_plan = {
        "ACCOUNT_EXEC": "AE_CORE",
        "KAM": "KAM_STRATEGIC",
        "SPECIALIST": "SPEC_OVERLAY",
        "MANAGER": "MGR_ROLLUP",
        "DIRECTOR": "MGR_ROLLUP",
    }
    pa_rows, mbo_rows, ack_rows = [], [], []
    for r in reps_df.itertuples():
        ccy = CURRENCY[r.country]
        ti_local = round(ROLE_TI_USD[r.role] * COST_INDEX[r.country] * PLAN_FX[ccy] * rng.uniform(0.92, 1.08), -2)
        start = max(r.hire_date, YEAR_START)
        end = min(r.termination_date, YEAR_END) if isinstance(r.termination_date, date) else YEAR_END
        pa_rows.append(
            {
                "plan_assignment_id": f"PA{len(pa_rows) + 1:04d}",
                "rep_id": r.rep_id,
                "plan_id": role_plan[r.role],
                "effective_start": start,
                "effective_end": end,
                "currency": ccy,
                "annual_target_incentive_local": ti_local,
                "annual_base_salary_local": round(ti_local * ROLE_BASE_RATIO[r.role], -2),
            }
        )
        score = float(np.clip(rng.normal(0.95 + 0.4 * (skill[r.rep_id] - 1), 0.12), 0.4, 1.25))
        mbo_rows.append({"rep_id": r.rep_id, "plan_year": PLAN_YEAR, "mbo_score": round(score, 3)})
        ack_rows.append(
            {
                "rep_id": r.rep_id,
                "plan_id": role_plan[r.role],
                "acknowledged_on": start + timedelta(days=int(rng.integers(0, 20))),
            }
        )
    plan_assignments = pd.DataFrame(pa_rows)
    mbo = pd.DataFrame(mbo_rows)
    acks = pd.DataFrame(ack_rows)
    # two reps never e-signed their plan (SOX control exception)
    acks = acks.drop(acks.sample(n=2, random_state=cfg.seed).index).reset_index(drop=True)

    # ---------------------------------------------------------------- dirty data
    if cfg.dirty:
        n = len(inv)
        dup = inv.sample(n=max(1, int(n * 0.004)), random_state=cfg.seed)
        messy_idx = inv.sample(n=max(1, int(n * 0.02)), random_state=cfg.seed + 1).index
        inv.loc[messy_idx, "currency"] = inv.loc[messy_idx, "currency"].map(lambda c: f" {c.lower()} ")
        orphans = inv.sample(n=5, random_state=cfg.seed + 2).copy()
        orphans["invoice_line_id"] = [f"ILX{i:06d}" for i in range(len(orphans))]
        orphans["account_id"] = "A99999"
        orphans["line_type"] = "INVOICE"
        orphans["original_invoice_line_id"] = None
        orphans["credit_reason"] = None
        nulls = inv[inv.line_type == "INVOICE"].sample(n=3, random_state=cfg.seed + 3).copy()
        nulls["invoice_line_id"] = [f"ILN{i:06d}" for i in range(len(nulls))]
        nulls["product_id"] = None
        inv = pd.concat([inv, dup, orphans, nulls], ignore_index=True)
    inv = inv.sample(frac=1.0, random_state=cfg.seed).reset_index(drop=True)

    return {
        "org_units": org,
        "territories": territories,
        "reps": reps_df,
        "rep_territory_assignments": rta,
        "overlay_coverage": overlay,
        "products": products,
        "accounts": accounts,
        "account_alignments": align,
        "split_rules": splits,
        "orders": orders,
        "invoice_lines": inv,
        "fx_rates_monthly": fx_actual,
        "fx_rates_plan": fx_plan,
        "quotas": quotas,
        "quota_change_log": quota_changes,
        "plan_assignments": plan_assignments,
        "mbo_scores": mbo,
        "plan_acknowledgements": acks,
    }


def write_raw(tables: dict[str, pd.DataFrame], raw_dir: Path) -> dict[str, int]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, df in tables.items():
        df.to_csv(raw_dir / f"{name}.csv", index=False)
        counts[name] = len(df)
    return counts
