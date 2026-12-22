import json
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from staffd.api import create_app
from staffd.approvals import approval_node
from staffd.mcp import McpRegistry
from staffd.models import ModelUnavailable
from staffd.state import StaffState


FAKE_MCP = [sys.executable, str(Path(__file__).parent / "fakes" / "mcp_server.py")]


def _config_dir(tmp_path, mcp: dict | None = None) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    if mcp is not None:
        (dst / "mcp.yaml").write_text(yaml.safe_dump(mcp))
    return dst


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _patch_invoke(monkeypatch, module, model):
    monkeypatch.setattr(
        module,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )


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
    _patch_invoke(monkeypatch, supervisor, sup)
    _patch_invoke(monkeypatch, staff.ops, ops)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run", json={"thread_id": "run-1", "message": "check services", "mode": "sync"})

    assert r.status_code == 200
    assert r.json() == {"thread_id": "run-1", "result": "all services up"}


def test_run_interrupts_then_resume_marks_draft_approved(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "staffd.api.build_graph",
        lambda cfg, checkpointer: _approval_graph(checkpointer),
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run", json={"thread_id": "ap-1", "message": "send the reply", "mode": "sync"})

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

    r = client.post("/run", json={"thread_id": "t-down", "message": "check services", "mode": "sync"})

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


def test_api_rejects_missing_or_wrong_token(monkeypatch):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.get("/jobs").status_code == 401
    assert client.get("/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/schedule").status_code == 401
    assert client.get("/mcp").status_code == 401
    assert client.get("/jobs", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.get("/health").status_code == 200  # exempt


def test_api_open_without_token_env(monkeypatch):
    monkeypatch.delenv("STAFFD_API_TOKEN", raising=False)
    app = create_app(checkpointer=InMemorySaver())
    assert TestClient(app).get("/jobs").status_code == 200


def test_create_app_configures_permission_globals(monkeypatch):
    from staffd.tools import shell, workspace

    monkeypatch.setattr(shell, "_permissions", None)
    monkeypatch.setattr(workspace, "_permissions", None)
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    assert shell._permissions is not None
    assert workspace._permissions is not None


def test_background_run_returns_job_and_completes(monkeypatch, tmp_path):
    from staffd import staff, supervisor

    sup = _scripted(["ops", "FINISH"])
    ops = _scripted(["all services up"])
    _patch_invoke(monkeypatch, supervisor, sup)
    _patch_invoke(monkeypatch, staff.ops, ops)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run", json={"thread_id": "bg-1", "message": "check services"})
    assert r.status_code == 202
    job_id = r.json()["job_id"]

    app.state.pool.run_once()  # process deterministically in-test

    body = client.get(f"/jobs/{job_id}").json()
    assert body["job"]["status"] == "done"
    assert body["job"]["result"] == "all services up"

    listed = client.get("/jobs", params={"undelivered": "true"}).json()["jobs"]
    assert [j["id"] for j in listed] == [job_id]
    assert client.post(f"/jobs/{job_id}/delivered").json() == {"delivered": True}
    assert client.get("/jobs", params={"undelivered": "true"}).json()["jobs"] == []


def test_sync_mode_preserves_old_contract(monkeypatch, tmp_path):
    from staffd import staff, supervisor

    sup = _scripted(["ops", "FINISH"])
    ops = _scripted(["ok"])
    _patch_invoke(monkeypatch, supervisor, sup)
    _patch_invoke(monkeypatch, staff.ops, ops)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.post("/run", json={"thread_id": "s-1", "message": "check", "mode": "sync"})
    assert r.status_code == 200
    assert r.json() == {"thread_id": "s-1", "result": "ok"}


class _StreamGraph:
    """Scripted graph double for /run/stream: replays raw astream_events events."""

    def __init__(self, events: list[dict]):
        self.events = events

    async def astream_events(self, input, config=None, version="v2"):
        for event in self.events:
            yield event


class _BoomGraph:
    """Graph double whose stream raises part-way, after one node start."""

    async def astream_events(self, input, config=None, version="v2"):
        yield {
            "event": "on_chain_start",
            "name": "supervisor",
            "parent_ids": ["root"],
            "metadata": {"langgraph_node": "supervisor"},
            "data": {},
        }
        raise RuntimeError("model exploded")


def _sse_events(body: str) -> list[dict]:
    return [
        json.loads(line[len("data: "):])
        for line in body.splitlines()
        if line.startswith("data: ")
    ]


def test_run_stream_emits_agent_tool_and_final_events(monkeypatch, tmp_path):
    events = [
        {"event": "on_chain_start", "name": "supervisor", "parent_ids": ["root"],
         "metadata": {"langgraph_node": "supervisor"}, "data": {}},
        {"event": "on_tool_start", "name": "fleet_status", "parent_ids": ["x"],
         "metadata": {"langgraph_node": "supervisor"},
         "data": {"input": {"host": "mac"}}},
        {"event": "on_tool_end", "name": "fleet_status", "parent_ids": ["x"],
         "metadata": {"langgraph_node": "supervisor"},
         "data": {"output": "SECRET TOOL OUTPUT"}},
        {"event": "on_chain_end", "name": "supervisor", "parent_ids": ["root"],
         "metadata": {"langgraph_node": "supervisor"}, "data": {"output": {}}},
        {"event": "on_chain_start", "name": "ops", "parent_ids": ["root"],
         "metadata": {"langgraph_node": "ops"}, "data": {}},
        {"event": "on_chain_end", "name": "ops", "parent_ids": ["root"],
         "metadata": {"langgraph_node": "ops"}, "data": {"output": {}}},
        {"event": "on_chain_end", "name": "LangGraph", "parent_ids": [],
         "metadata": {}, "data": {"output": {"result": "all services up"}}},
    ]
    monkeypatch.setattr(
        "staffd.api.build_graph", lambda cfg, checkpointer: _StreamGraph(events)
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run/stream", json={"thread_id": "st-1", "message": "check"})

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    parsed = _sse_events(r.text)
    assert {"event": "agent_started", "agent": "supervisor"} in parsed
    assert {"event": "agent_started", "agent": "ops"} in parsed
    assert {"event": "agent_finished", "agent": "ops"} in parsed
    assert {"event": "tool_called", "tool": "fleet_status"} in parsed
    assert parsed[-1] == {
        "event": "final", "result": "all services up", "thread_id": "st-1"
    }
    # tool output (and tool input) never leaves the process
    assert "SECRET TOOL OUTPUT" not in r.text
    assert "host" not in r.text


def test_run_stream_reports_error_event(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "staffd.api.build_graph", lambda cfg, checkpointer: _BoomGraph()
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run/stream", json={"thread_id": "st-err", "message": "check"})

    assert r.status_code == 200
    parsed = _sse_events(r.text)
    assert parsed[-1] == {"event": "error", "detail": "model exploded"}
    assert all(e["event"] != "final" for e in parsed)


def test_cancel_unknown_job_returns_false(tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.post("/jobs/nope/cancel").json() == {"cancelled": False}


def test_resume_rejects_job_not_awaiting(tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    job = app.state.store.create("t-queued", "supervisor", "hi")

    r = client.post(f"/jobs/{job.id}/resume", json={"decision": "yes"})

    assert r.status_code == 409
    assert r.json() == {
        "detail": f"job {job.id} is not awaiting approval",
        "status": "queued",
    }


def test_resume_rejects_second_resume_while_running(tmp_path):
    from staffd.jobs import JobStatus

    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    job = app.state.store.create("t-double", "supervisor", "hi")
    app.state.store.set_status(job.id, JobStatus.running)
    app.state.store.set_status(job.id, JobStatus.awaiting_approval, draft_slug="reply-1")
    # First resume has flipped the job to running but the graph is still executing.
    app.state.store.set_status(job.id, JobStatus.running)

    r = client.post(f"/jobs/{job.id}/resume", json={"decision": "yes"})

    assert r.status_code == 409
    assert r.json()["status"] == "running"


def _write_schedule(cfg_dir: Path, entries: list[dict]) -> None:
    (cfg_dir / "schedule.yaml").write_text(yaml.safe_dump({"schedules": entries}))


def test_schedule_endpoint_lists_entries(tmp_path):
    cfg_dir = _config_dir(tmp_path)
    _write_schedule(
        cfg_dir,
        [
            {"name": "morning", "cron": "0 7 * * *", "prompt": "check services"},
            {"name": "off", "cron": "0 8 * * *", "prompt": "nope", "enabled": False},
        ],
    )
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())
    client = TestClient(app)

    resp = client.get("/schedule")

    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body["entries"], list)
    assert [e["name"] for e in body["entries"]] == ["morning", "off"]
    assert body["entries"][0]["cron"] == "0 7 * * *"
    assert body["entries"][0]["enabled"] is True
    assert body["entries"][1]["enabled"] is False
    assert body["entries"][0]["last_run"] is not None


def test_schedule_endpoint_empty_without_config(tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    assert client.get("/schedule").json() == {"entries": []}


def test_scheduler_thread_starts_and_stops(tmp_path):
    cfg_dir = _config_dir(tmp_path)
    _write_schedule(cfg_dir, [{"name": "morning", "cron": "0 7 * * *", "prompt": "check"}])
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        thread = app.state.scheduler_thread
        assert thread is not None
        assert thread.is_alive()

    assert not thread.is_alive()


def test_no_scheduler_thread_without_enabled_entries(tmp_path):
    cfg_dir = _config_dir(tmp_path)
    _write_schedule(
        cfg_dir,
        [{"name": "off", "cron": "0 7 * * *", "prompt": "x", "enabled": False}],
    )
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert app.state.scheduler_thread is None


def test_mcp_endpoint_lists_started_server_tools(tmp_path):
    cfg_dir = _config_dir(tmp_path, mcp={"servers": [{"name": "fake", "command": FAKE_MCP}]})
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())

    with TestClient(app) as client:
        assert client.get("/mcp").json() == {"servers": ["fake"], "tools": ["fake__echo"]}

    # the lifespan shutdown stops the servers and clears their tools
    assert app.state.mcp_registry.tools() == {}


def test_mcp_endpoint_empty_without_mcp_config(tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())

    with TestClient(app) as client:
        assert client.get("/mcp").json() == {"servers": [], "tools": []}


def test_mcp_registry_not_started_when_no_server_enabled(tmp_path):
    cfg_dir = _config_dir(
        tmp_path,
        mcp={"servers": [{"name": "fake", "command": FAKE_MCP, "enabled": False}]},
    )
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())

    with TestClient(app) as client:
        assert client.get("/mcp").json() == {"servers": [], "tools": []}
        assert app.state.mcp_registry.tools() == {}


def test_failed_startup_still_stops_mcp_registry(monkeypatch, tmp_path):
    cfg_dir = _config_dir(tmp_path, mcp={"servers": [{"name": "fake", "command": FAKE_MCP}]})
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())

    def boom(self):
        raise RuntimeError("pool start failed")

    stops: list = []
    real_stop = McpRegistry.stop

    def recording_stop(self):
        stops.append(self)
        real_stop(self)

    monkeypatch.setattr("staffd.api.WorkerPool.start", boom)
    monkeypatch.setattr(McpRegistry, "stop", recording_stop)

    with pytest.raises(RuntimeError, match="pool start failed"):
        with TestClient(app):
            pass

    # registry.start() had already spawned the fake server before pool.start()
    # failed; the lifespan cleanup must still stop it.
    assert stops == [app.state.mcp_registry]
    assert app.state.mcp_registry.tools() == {}


def test_resume_approval_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "staffd.api.build_graph",
        lambda cfg, checkpointer: _approval_graph(checkpointer),
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/run", json={"thread_id": "ap-bg-1", "message": "send the reply"})
    assert r.status_code == 202
    job_id = r.json()["job_id"]

    for _ in range(10):
        app.state.pool.run_once()
        if client.get(f"/jobs/{job_id}").json()["job"]["status"] == "awaiting_approval":
            break
    assert client.get(f"/jobs/{job_id}").json()["job"]["status"] == "awaiting_approval"

    r2 = client.post(f"/jobs/{job_id}/resume", json={"decision": "yes"})

    assert r2.status_code == 200
    assert r2.json()["status"] == "done"
    assert r2.json()["result"] == "approved: Email reply"
    draft = tmp_path / "workspace/drafts/reply-1.md"
    assert "Status: approved" in draft.read_text()


def test_api_fails_closed_without_token_or_explicit_optin(tmp_path, monkeypatch):
    monkeypatch.delenv("STAFFD_API_TOKEN", raising=False)
    cfg_dir = _config_dir(tmp_path)
    staff = yaml.safe_load((cfg_dir / "staff.yaml").read_text())
    staff.pop("service", None)          # no allow_unauthenticated flag -> closed
    (cfg_dir / "staff.yaml").write_text(yaml.safe_dump(staff))
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())
    assert TestClient(app).get("/jobs").status_code == 401
