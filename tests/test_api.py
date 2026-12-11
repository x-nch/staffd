from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from staffd.api import create_app
from staffd.approvals import approval_node
from staffd.models import ModelUnavailable
from staffd.state import StaffState


def _config_dir(tmp_path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _approval_graph(checkpointer):
    """Minimal graph for the interrupt path: seed a pending approval, then run the
    real approval_node. The production graph does not wire approval_node yet because
    phase-1 staff perform no external actions."""

    def seed(state):
        return {
            "pending_approval": {
                "slug": "reply-1",
                "action": "Email reply",
                "target": "boss@example.com",
                "body": "Hi boss",
            }
        }

    g = StateGraph(StaffState)
    g.add_node("seed", seed)
    g.add_node("approval", approval_node)
    g.add_edge(START, "seed")
    g.add_edge("seed", "approval")
    g.add_edge("approval", END)
    return g.compile(checkpointer=checkpointer)


def test_run_returns_thread_id_and_result(monkeypatch, tmp_path):
    from staffd import staff, supervisor

    sup = _scripted(["ops", "FINISH"])
    ops = _scripted(["all services up"])
    monkeypatch.setattr(supervisor, "build_chat_model", lambda role, cfg, env=None: sup)
    monkeypatch.setattr(staff.ops, "build_chat_model", lambda role, cfg, env=None: ops)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run", json={"thread_id": "run-1", "message": "check services"})

    assert r.status_code == 200
    assert r.json() == {"thread_id": "run-1", "result": "all services up"}


def test_run_interrupts_then_resume_marks_draft_approved(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "staffd.api.build_graph",
        lambda cfg, checkpointer: _approval_graph(checkpointer),
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run", json={"thread_id": "ap-1", "message": "send the reply"})

    assert r.status_code == 200
    body = r.json()
    assert body["thread_id"] == "ap-1"
    assert body["interrupt"]["action"] == "Email reply"
    draft = Path(body["interrupt"]["draft"])
    assert draft == tmp_path / "workspace/drafts/reply-1.md"
    assert "Status: pending approval" in draft.read_text()

    r2 = client.post("/resume", json={"thread_id": "ap-1", "decision": "yes"})

    assert r2.status_code == 200
    assert r2.json()["thread_id"] == "ap-1"
    assert r2.json()["result"] == "approved: Email reply"
    assert "Status: approved" in draft.read_text()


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
