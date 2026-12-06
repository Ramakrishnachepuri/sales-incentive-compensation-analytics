from salescomp360.cli import main


def _args(built):
    p = built["paths"]
    return ["--data-dir", str(p.data_dir), "--artifacts-dir", str(p.artifacts_dir)]


def test_cli_report_ask_controls_whatif(built, capsys, tmp_path):
    assert main(_args(built) + ["report"]) == 0
    assert "Incentive cost of sales" in capsys.readouterr().out
    rep = built["summary"]["rep_id"].iloc[0]
    out = tmp_path / "s.html"
    assert main(_args(built) + ["report", "--rep", rep, "--out", str(out)]) == 0
    assert out.read_text().startswith("<!doctype html>")
    assert main(_args(built) + ["ask", "--rep", rep, "What is my next tier?"]) == 0
    assert "intent=next_tier" in capsys.readouterr().out
    assert main(_args(built) + ["controls"]) == 0
    assert "C01" in capsys.readouterr().out
    assert main(_args(built) + ["whatif", "--cap", "1.5"]) == 0
    assert "delta_vs_baseline_usd" in capsys.readouterr().out
