from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app
from staffd.models import ModelUnavailable


def test_run_maps_model_failure_to_structured_503(monkeypatch):
    class _DownGraph:
        def invoke(self, *args, **kwargs):
            raise ModelUnavailable("model backend unavailable for role 'supervisor'")

    monkeypatch.setattr("staffd.api.build_graph", lambda cfg, checkpointer: _DownGraph())
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run", json={"thread_id": "t-down", "message": "check services"})

    assert r.status_code == 503
    assert r.json() == {
        "detail": "model backend unavailable for role 'supervisor'",
        "code": "model_unavailable",
    }


def test_health(monkeypatch):
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_create_app_configures_permission_globals(monkeypatch):
    from staffd.tools import shell, workspace

    monkeypatch.setattr(shell, "_permissions", None)
    monkeypatch.setattr(workspace, "_permissions", None)
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    assert shell._permissions is not None
    assert workspace._permissions is not None
