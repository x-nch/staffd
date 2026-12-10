from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app


def test_health(monkeypatch):
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
