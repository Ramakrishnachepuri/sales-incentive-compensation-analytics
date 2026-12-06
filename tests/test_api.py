import pytest
from fastapi.testclient import TestClient

from salescomp360 import api


@pytest.fixture(scope="module")
def client(built, tmp_path_factory):
    paths = built["paths"]
    api.app.dependency_overrides[api.get_paths] = lambda: paths
    with TestClient(api.app) as c:
        yield c
    api.app.dependency_overrides.clear()


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_reps_and_statement(client):
    reps = client.get("/reps", params={"role": "account_exec"}).json()
    assert reps and all(r["role"] == "ACCOUNT_EXEC" for r in reps)
    rep = reps[0]["rep_id"]
    st = client.get(f"/reps/{rep}/statement").json()
    assert st["rep_id"] == rep and st["lines"]
    assert client.get(f"/reps/{rep}/statement.html").text.startswith("<!doctype html>")
    assert "line_id" in client.get(f"/reps/{rep}/statement.csv").text
    assert client.get("/reps/R999/statement").status_code == 404


def test_explain_uses_template_without_key(client, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    rep = client.get("/reps").json()[0]["rep_id"]
    r = client.get(f"/reps/{rep}/explain", params={"question": "why is it low?"}).json()
    assert r["generated_by"] == "template" and r["intent"] == "why" and r["answer"]


def test_analytics_controls_and_whatif(client):
    assert "cost_of_sales" in client.get("/analytics/summary").json()
    assert client.get("/controls").json()["n_controls"] == 10
    r = client.post("/whatif", json={"accelerator_scale": 1.5})
    assert r.status_code == 200 and r.json()["delta_vs_baseline_usd"] >= 0
    assert client.post("/whatif", json={"accelerator_scale": 9}).status_code == 422


def test_dispute_flow(client):
    st = client.get("/reps").json()[0]
    line = client.get(f"/reps/{st['rep_id']}/statement").json()["lines"][0]["line_id"]
    r = client.post(
        "/disputes",
        json={"rep_id": st["rep_id"], "line_id": line, "reason": "split looks wrong", "submitted_by": st["rep_id"]},
    )
    assert r.status_code == 201
    did = r.json()["dispute_id"]
    bad = client.post(f"/disputes/{did}/transition", json={"to": "approved", "actor": "mgr"})
    assert bad.status_code == 409
    ok = client.post(f"/disputes/{did}/transition", json={"to": "under_review", "actor": "analyst"})
    assert ok.json()["status"] == "UNDER_REVIEW"
    assert (
        client.post(
            "/disputes", json={"rep_id": st["rep_id"], "line_id": "nope", "reason": "xyz", "submitted_by": "a"}
        ).status_code
        == 404
    )
