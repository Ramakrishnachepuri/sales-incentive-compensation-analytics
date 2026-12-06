from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

DASHBOARD = Path(__file__).resolve().parents[1] / "app" / "dashboard.py"


def test_dashboard_renders_without_errors(built, monkeypatch):
    monkeypatch.setenv("SALESCOMP_DATA_DIR", str(built["paths"].data_dir))
    monkeypatch.setenv("SALESCOMP_ARTIFACTS_DIR", str(built["paths"].artifacts_dir))
    at = AppTest.from_file(str(DASHBOARD), default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.title[0].value.startswith("SalesComp360")
    assert len(at.metric) >= 5
    assert at.info and "plan" in at.info[0].value
