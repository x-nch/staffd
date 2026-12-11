from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app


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
