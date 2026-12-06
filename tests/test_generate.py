import pandas as pd

from salescomp360.generate import CURRENCY, GeneratorConfig, generate

TINY = GeneratorConfig(seed=11, accounts_per_geo_territory=3, accounts_per_key_account_territory=2)


def test_generator_is_deterministic():
    a, b = generate(TINY), generate(TINY)
    for name in a:
        pd.testing.assert_frame_equal(a[name], b[name])


def test_different_seed_changes_transactions():
    a = generate(TINY)["invoice_lines"]
    b = generate(GeneratorConfig(seed=12, accounts_per_geo_territory=3, accounts_per_key_account_territory=2))[
        "invoice_lines"
    ]
    assert len(a) != len(b) or not a["net_amount_local"].equals(b["net_amount_local"])


def test_scripted_hr_events_and_multi_currency():
    t = generate(TINY)
    reps, rta = t["reps"], t["rep_territory_assignments"]
    assert reps["termination_date"].notna().sum() == 1
    movers = rta.groupby("rep_id")["territory_id"].nunique()
    assert (movers > 1).sum() == 1  # one territory transfer
    assert set(reps["role"]) == {"ACCOUNT_EXEC", "KAM", "SPECIALIST", "MANAGER", "DIRECTOR"}
    assert set(t["accounts"]["currency"]) == set(CURRENCY.values())
    inv = t["invoice_lines"]
    assert {"RETURN", "PRICE_ADJUSTMENT"} <= set(inv["credit_reason"].dropna())
    assert (t["account_alignments"].groupby("account_id").size() > 1).any()  # mid-year realignment


def test_hidden_drivers_not_written():
    t = generate(TINY)
    cols = {c for df in t.values() for c in df.columns}
    assert not {"skill", "terr_bias", "effort"} & cols
