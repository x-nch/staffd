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


def test_chat_staff_backend_then_thread_messages(monkeypatch, tmp_path):
    from staffd import staff, supervisor

    _patch_invoke(monkeypatch, supervisor, _scripted(["ops", "FINISH"]))
    _patch_invoke(monkeypatch, staff.ops, _scripted(["all services up"]))
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/chat", json={"thread_id": "c-1", "message": "check services",
                                  "mode": "sync"})
    assert r.status_code == 200
    assert r.json() == {"thread_id": "c-1", "result": "all services up"}

    r = client.get("/threads/c-1/messages")
    assert r.status_code == 200
    msgs = r.json()["messages"]
    assert msgs[0] == {"role": "user", "content": "check services"}
    assert any(m["role"] == "assistant" and m["content"] == "ops" for m in msgs)


def test_chat_opencode_backend_runs_inline(monkeypatch, tmp_path):
    from langchain_core.tools import tool

    from staffd import api

    @tool
    def fake_opencode(agent: str, prompt: str) -> str:
        """Run a fake opencode agent."""
        return f"fake {agent}: {prompt}"

    monkeypatch.setattr(api, "opencode_dispatch_tool", lambda **kwargs: fake_opencode)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/chat", json={
        "thread_id": "c-2", "message": "draft it", "agent": "opencode:night-shift",
        "mode": "sync",
    })
    assert r.status_code == 200
    assert r.json()["reply"] == "fake night-shift: draft it"
    assert r.json()["backend"] == "opencode:night-shift"


def test_chat_opencode_backend_is_sync_only_and_allow_listed(monkeypatch, tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/chat", json={
        "thread_id": "c-3", "message": "x", "agent": "opencode:night-shift",
    })
    assert r.status_code == 400
    assert "sync-only" in r.json()["detail"]

    r = client.post("/chat", json={
        "thread_id": "c-3", "message": "x", "agent": "opencode:not-allowlisted",
        "mode": "sync",
    })
    assert r.status_code == 400
    assert "not allow-listed" in r.json()["detail"]


def test_chat_ephemeral_runs_without_persisting(monkeypatch, tmp_path):
    from staffd import staff, supervisor

    _patch_invoke(monkeypatch, supervisor, _scripted(["ops", "FINISH"]))
    _patch_invoke(monkeypatch, staff.ops, _scripted(["all services up"]))
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/chat", json={
        "thread_id": "eph-1", "message": "check services",
        "mode": "sync", "ephemeral": True,
    })
    assert r.status_code == 200
    assert r.json() == {
        "thread_id": "eph-1", "result": "all services up", "ephemeral": True,
    }
    assert client.get("/threads/eph-1/messages").json()["messages"] == []


def test_chat_ephemeral_forces_sync_and_rejects_background(monkeypatch, tmp_path):
    from staffd import staff, supervisor

    _patch_invoke(monkeypatch, supervisor, _scripted(["ops", "FINISH"]))
    _patch_invoke(monkeypatch, staff.ops, _scripted(["all services up"]))
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/chat", json={
        "thread_id": "eph-2", "message": "check services", "ephemeral": True,
    })
    assert r.status_code == 200
    assert r.json() == {
        "thread_id": "eph-2", "result": "all services up", "ephemeral": True,
    }
    assert client.get("/threads/eph-2/messages").json()["messages"] == []

    r = client.post("/chat", json={
        "thread_id": "eph-3", "message": "check services",
        "mode": "background", "ephemeral": True,
    })
    assert r.status_code == 400
    assert "sync" in r.json()["detail"]
    assert client.get("/threads/eph-3/messages").json()["messages"] == []


def test_chat_ephemeral_approval_returns_clean_error(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "staffd.api.build_graph", lambda cfg, checkpointer: _approval_graph(checkpointer)
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/chat", json={
        "thread_id": "eph-4", "message": "send reply",
        "mode": "sync", "ephemeral": True,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["thread_id"] == "eph-4"
    assert body["ephemeral"] is True
    assert "approval not available in ephemeral mode" in body["result"]
    assert "interrupt" not in body
    drafts = tmp_path / "workspace" / "drafts"
    assert not drafts.exists() or list(drafts.iterdir()) == []
    assert client.get("/threads/eph-4/messages").json()["messages"] == []


def test_chat_non_ephemeral_unchanged(monkeypatch, tmp_path):
    from staffd import staff, supervisor

    _patch_invoke(monkeypatch, supervisor, _scripted(["ops", "FINISH"]))
    _patch_invoke(monkeypatch, staff.ops, _scripted(["all services up"]))
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    plain = client.post("/chat", json={
        "thread_id": "c-plain", "message": "check services", "mode": "sync",
    })
    explicit = client.post("/chat", json={
        "thread_id": "c-explicit", "message": "check services",
        "mode": "sync", "ephemeral": False,
    })
    assert plain.status_code == explicit.status_code == 200
    assert plain.json() == {"thread_id": "c-plain", "result": "all services up"}
    assert explicit.json() == {"thread_id": "c-explicit", "result": "all services up"}
    assert client.get("/threads/c-explicit/messages").json()["messages"]


def test_chat_stream_emits_token_events(monkeypatch, tmp_path):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    import staffd.models as models

    fake = GenericFakeChatModel(messages=iter([AIMessage(content="hello streaming world")]))
    monkeypatch.setattr(models, "build_chat_model", lambda *a, **k: fake)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/chat/stream", json={"thread_id": "cs-1", "message": "hi", "agent": "qwen"})

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    parsed = _sse_events(r.text)
    text = "".join(e["text"] for e in parsed if e["event"] == "token")
    assert text == "hello streaming world"
    assert parsed[-1] == {
        "event": "final", "result": "hello streaming world", "thread_id": "cs-1",
    }


def test_chat_stream_rejects_staff_backends(tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.post("/chat/stream", json={"thread_id": "cs-2", "message": "hi", "agent": "ops"})
    assert r.status_code == 400
    assert "local chat models" in r.json()["detail"]


def test_voice_state_and_control_roundtrip(tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    state_dir = Path(app.state.config.staff["ops"].workspace) / "state"

    assert client.get("/voice/state").json() == {"state": "stopped", "control": {}}

    r = client.post("/voice/control", json={"muted": True})
    assert r.json() == {"muted": True}
    r = client.post("/voice/control", json={"vad": False, "wake": "hey staffd"})
    assert r.json() == {"muted": True, "vad": False, "wake": "hey staffd"}
    assert json.loads((state_dir / "voice-control.json").read_text()) == {
        "muted": True, "vad": False, "wake": "hey staffd",
    }

    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "voice-state.json").write_text(
        json.dumps({"state": "listening", "last_transcript": "hi"})
    )
    body = client.get("/voice/state").json()
    assert body["state"] == "listening"
    assert body["last_transcript"] == "hi"
    assert body["control"] == {"muted": True, "vad": False, "wake": "hey staffd"}


def test_cors_preflight_only_for_configured_origins(monkeypatch, tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    ok = client.options(
        "/agents",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    bad = client.options(
        "/agents",
        headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in bad.headers


def test_chat_qwen_backend_uses_assistant_node(monkeypatch, tmp_path):
    from staffd import staff

    _patch_invoke(monkeypatch, staff.assistant, _scripted(["hi from qwen"]))
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/chat", json={"thread_id": "c-4", "message": "hello",
                                  "agent": "qwen", "mode": "sync"})
    assert r.status_code == 200
    assert r.json() == {"thread_id": "c-4", "result": "hi from qwen"}

    msgs = client.get("/threads/c-4/messages").json()["messages"]
    assert msgs[0] == {"role": "user", "content": "hello"}
    assert any(m["role"] == "assistant" and m["content"] == "hi from qwen" for m in msgs)


def test_audio_synthesize_returns_wav(monkeypatch, tmp_path):
    from staffd import audio

    async def fake_synth(base_url, *, text, voice, speed, timeout):
        assert text == "hello"
        return b"RIFFwav", "audio/wav"

    monkeypatch.setattr(audio, "synthesize", fake_synth)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    r = TestClient(app).post("/audio/synthesize", json={"text": "hello"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")
    assert r.content == b"RIFFwav"


def test_audio_transcribe_returns_text(monkeypatch, tmp_path):
    from staffd import audio

    async def fake_transcribe(base_url, *, filename, data, content_type, timeout):
        assert data == b"RIFFdata"
        return {"text": "hi there", "model": "whisper-large-v3"}

    monkeypatch.setattr(audio, "transcribe", fake_transcribe)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    r = TestClient(app).post(
        "/audio/transcribe", files={"file": ("a.wav", b"RIFFdata", "audio/wav")}
    )
    assert r.status_code == 200
    assert r.json()["text"] == "hi there"


def test_audio_backend_failure_is_502(monkeypatch, tmp_path):
    from staffd import audio

    async def fake_synth(*args, **kwargs):
        raise audio.AudioError("tts down")

    monkeypatch.setattr(audio, "synthesize", fake_synth)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    r = TestClient(app).post("/audio/synthesize", json={"text": "hello"})
    assert r.status_code == 502
    assert "audio backend" in r.json()["detail"]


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


def test_agents_lists_staff_and_opencode(monkeypatch):
    monkeypatch.delenv("STAFFD_API_TOKEN", raising=False)
    app = create_app(checkpointer=InMemorySaver())
    r = TestClient(app).get("/agents")
    assert r.status_code == 200
    body = r.json()
    assert "supervisor" in body["staff"]
    assert body["opencode"] == ["chief-of-staff", "night-shift", "builder"]
    assert {"qwen", "ornith"} <= set(body["chat_models"])


def test_api_rejects_missing_or_wrong_token(monkeypatch):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    app = create_app(checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.get("/jobs").status_code == 401
    assert client.get("/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/schedule").status_code == 401
    assert client.get("/mcp").status_code == 401
    assert client.get("/agents").status_code == 401
    assert client.get("/jobs", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.get("/health").status_code == 200  # exempt


def test_api_open_without_token_env(monkeypatch):
    monkeypatch.delenv("STAFFD_API_TOKEN", raising=False)
    app = create_app(checkpointer=InMemorySaver())
    assert TestClient(app).get("/jobs").status_code == 200


def test_a2a_token_cannot_authorize_operator_routes(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_A2A_TOKEN", "a2a-secret")
    monkeypatch.delenv("STAFFD_API_TOKEN", raising=False)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    # open mode is on in the repo config, but the A2A credential still must not pass
    assert client.get("/jobs", headers={"Authorization": "Bearer a2a-secret"}).status_code == 401
    assert client.post("/resume", json={"thread_id": "x", "decision": "yes"},
                       headers={"Authorization": "Bearer a2a-secret"}).status_code == 401


def test_operator_token_is_not_an_a2a_token(monkeypatch, tmp_path):
    from staffd.api import require_a2a_token
    from fastapi import HTTPException
    monkeypatch.setenv("STAFFD_A2A_TOKEN", "a2a-secret")
    monkeypatch.setenv("STAFFD_API_TOKEN", "op-secret")
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    class _Req:  # minimal request stand-in
        class app: state = type("S", (), {"config": app.state.config})()
    import pytest
    with pytest.raises(HTTPException) as exc:
        require_a2a_token(_Req(), "Bearer op-secret")
    assert exc.value.status_code == 401
    require_a2a_token(_Req(), "Bearer a2a-secret")  # no raise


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


class _BoomGraph:
    """Graph double whose stream raises."""

    def stream(self, input, config=None, stream_mode=None):
        raise RuntimeError("model exploded")


def _sse_events(body: str) -> list[dict]:
    return [
        json.loads(line[len("data: "):])
        for line in body.splitlines()
        if line.startswith("data: ")
    ]


def test_run_stream_emits_agent_tool_and_final_events(monkeypatch, tmp_path):
    from langgraph.checkpoint.sqlite import SqliteSaver

    from staffd import staff, supervisor

    # Regression: the deployed checkpointer is the sync SqliteSaver, which has
    # no async methods - the stream must work on it, not only on InMemorySaver.
    _patch_invoke(monkeypatch, supervisor, _scripted(["ops", "FINISH"]))
    _patch_invoke(
        monkeypatch,
        staff.ops,
        _scripted([
            '{"tool": "run_shell", "args": {"command": "git status", "role": "ops"}}',
            "all services up",
        ]),
    )
    with SqliteSaver.from_conn_string(str(tmp_path / "cp.db")) as saver:
        app = create_app(config_dir=_config_dir(tmp_path), checkpointer=saver)
        client = TestClient(app)

        r = client.post("/run/stream", json={"thread_id": "st-1", "message": "check"})

        # a streamed run is still a run: it appears in the jobs list, delivered
        streamed = [j for j in client.get("/jobs").json()["jobs"] if j["thread_id"] == "st-1"]
        assert len(streamed) == 1
        assert streamed[0]["status"] == "done"
        assert streamed[0]["delivered"] is True
        detail = client.get(f"/jobs/{streamed[0]['id']}").json()["job"]
        assert detail["result"] == "all services up"

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    parsed = _sse_events(r.text)
    assert {"event": "agent_started", "agent": "supervisor"} in parsed
    assert {"event": "agent_started", "agent": "ops"} in parsed
    assert {"event": "agent_finished", "agent": "ops"} in parsed
    assert {"event": "tool_called", "tool": "run_shell"} in parsed
    assert parsed[-1] == {
        "event": "final", "result": "all services up", "thread_id": "st-1"
    }
    # tool input and output never leave the process
    assert "git status" not in r.text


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


class _OriginProbe:
    """Stand-in graph that applies the MCP ceiling and records the origin it saw."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def invoke(self, state, config=None):
        from staffd import trust
        from staffd.permissions import PermissionDenied

        trust.ensure_mcp_allowed("gmail__read_email")  # denied for A2A origins
        self.seen.append(trust.current_origin())
        return {"result": "ok"}


def test_resume_job_keeps_a2a_origin_ceiling(monkeypatch, tmp_path):
    from staffd import trust
    from staffd.jobs import JobStatus
    from staffd.permissions import PermissionDenied

    probe = _OriginProbe()
    monkeypatch.setattr("staffd.api.build_graph", lambda cfg, checkpointer: probe)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    a2a = app.state.store.create("t-a2a", "supervisor", "hi", origin="a2a:alpha")
    app.state.store.set_status(a2a.id, JobStatus.running)
    app.state.store.set_status(a2a.id, JobStatus.awaiting_approval)
    with pytest.raises(PermissionDenied):
        client.post(f"/jobs/{a2a.id}/resume", json={"decision": "yes"})
    assert trust.current_origin() == ""

    local = app.state.store.create("t-local", "supervisor", "hi")
    app.state.store.set_status(local.id, JobStatus.running)
    app.state.store.set_status(local.id, JobStatus.awaiting_approval)
    r = client.post(f"/jobs/{local.id}/resume", json={"decision": "yes"})
    assert r.status_code == 200
    assert probe.seen == [""]
    assert trust.current_origin() == ""


def test_resume_thread_uses_latest_job_origin(monkeypatch, tmp_path):
    from staffd import trust
    from staffd.permissions import PermissionDenied

    probe = _OriginProbe()
    monkeypatch.setattr("staffd.api.build_graph", lambda cfg, checkpointer: probe)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    app.state.store.create("t-thread-a2a", "supervisor", "hi", origin="a2a:alpha")

    with pytest.raises(PermissionDenied):
        client.post("/resume", json={"thread_id": "t-thread-a2a", "decision": "yes"})
    assert trust.current_origin() == ""

    r = client.post("/resume", json={"thread_id": "t-unknown", "decision": "yes"})
    assert r.status_code == 200
    assert probe.seen == [""]
    assert trust.current_origin() == ""


def test_resume_thread_prefers_parked_job_origin(monkeypatch, tmp_path):
    from staffd import trust
    from staffd.jobs import JobStatus
    from staffd.permissions import PermissionDenied

    probe = _OriginProbe()
    monkeypatch.setattr("staffd.api.build_graph", lambda cfg, checkpointer: probe)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    parked = app.state.store.create("t-thread-mixed", "supervisor", "hi", origin="a2a:alpha")
    app.state.store.set_status(parked.id, JobStatus.running)
    app.state.store.set_status(parked.id, JobStatus.awaiting_approval)
    # Newer local job: the thread's newest row, but not the one being resumed.
    app.state.store.create("t-thread-mixed", "supervisor", "hi")

    with pytest.raises(PermissionDenied):
        client.post("/resume", json={"thread_id": "t-thread-mixed", "decision": "yes"})
    assert trust.current_origin() == ""


class _CancelMidResumeProbe:
    """Cancels the job mid-resume, then asks whether the work may continue."""

    pool = None

    def invoke(self, state, config=None):
        from staffd import trust

        thread = config["configurable"]["thread_id"]
        job = self.pool.store.latest_for_thread(thread)
        self.pool.cancel(job.id)
        trust.ensure_active()  # must raise JobCancelled
        return {"result": "should not finish"}


def test_resume_job_installs_cancel_check(monkeypatch, tmp_path):
    from staffd.jobs import JobStatus

    probe = _CancelMidResumeProbe()
    monkeypatch.setattr("staffd.api.build_graph", lambda cfg, checkpointer: probe)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    probe.pool = app.state.pool
    job = app.state.store.create("t-cancel-resume", "supervisor", "hi")
    app.state.store.set_status(job.id, JobStatus.running)
    app.state.store.set_status(job.id, JobStatus.awaiting_approval)

    r = client.post(f"/jobs/{job.id}/resume", json={"decision": "yes"})

    assert r.status_code == 200
    assert r.json()["status"] == "cancelled"
    assert app.state.store.get(job.id).status is JobStatus.cancelled


def test_resume_thread_installs_cancel_check(monkeypatch, tmp_path):
    from staffd.jobs import JobStatus

    probe = _CancelMidResumeProbe()
    monkeypatch.setattr("staffd.api.build_graph", lambda cfg, checkpointer: probe)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    probe.pool = app.state.pool
    job = app.state.store.create("t-thread-cancel", "supervisor", "hi")
    app.state.store.set_status(job.id, JobStatus.running)

    r = client.post("/resume", json={"thread_id": "t-thread-cancel", "decision": "yes"})

    assert r.status_code == 200
    assert r.json() == {"thread_id": "t-thread-cancel", "result": "cancelled"}
    assert app.state.store.get(job.id).status is JobStatus.cancelled


class _TraceProbe:
    """Stand-in graph that records the trace job id visible during invoke."""

    def __init__(self) -> None:
        self.seen: list[str | None] = []

    def invoke(self, state, config=None):
        from staffd import traces

        self.seen.append(traces.current_job())
        return {"result": "ok"}


def test_resume_job_sets_trace_job(monkeypatch, tmp_path):
    from staffd import traces
    from staffd.jobs import JobStatus

    probe = _TraceProbe()
    monkeypatch.setattr("staffd.api.build_graph", lambda cfg, checkpointer: probe)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    job = app.state.store.create("t-trace-resume", "supervisor", "hi")
    app.state.store.set_status(job.id, JobStatus.running)
    app.state.store.set_status(job.id, JobStatus.awaiting_approval)

    r = client.post(f"/jobs/{job.id}/resume", json={"decision": "yes"})

    assert r.status_code == 200
    assert probe.seen == [job.id]
    assert traces.current_job() is None


def test_resume_thread_sets_trace_job(monkeypatch, tmp_path):
    from staffd import traces

    probe = _TraceProbe()
    monkeypatch.setattr("staffd.api.build_graph", lambda cfg, checkpointer: probe)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post("/resume", json={"thread_id": "t-trace-thread", "decision": "yes"})

    assert r.status_code == 200
    assert probe.seen == ["api-t-trace-thread"]
    assert traces.current_job() is None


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


def test_task_text_marks_remote_interrupted_states_as_remote():
    from staffd.api import _task_text

    task = {
        "id": "t1",
        "status": {
            "state": "TASK_STATE_AUTH_REQUIRED",
            "message": {"parts": [{"text": "Approval required for web_search"}]},
        },
    }
    text = _task_text(task)
    assert "PEER" in text
    assert "NOT a staffd approval" in text
    assert "Approval required for web_search" in text


def test_jobs_pagination_and_filters(tmp_path):
    from staffd.jobs import JobStatus

    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    store = app.state.store

    jobs = [
        store.create(f"t-{i}", "ops" if i % 2 else "researcher", f"prompt {i}",
                     origin="web" if i < 4 else "a2a:alpha")
        for i in range(5)
    ]
    for job in jobs[:2]:
        store.set_status(job.id, JobStatus.running)
        store.set_status(job.id, JobStatus.done, result_path="/tmp/r.md")
    store.mark_delivered(jobs[0].id)

    plain = client.get("/jobs")
    assert plain.status_code == 200
    body = plain.json()
    assert set(body) == {"jobs", "total", "limit", "offset"}
    assert body["total"] == 5
    assert body["limit"] == 200
    assert body["offset"] == 0
    assert len(body["jobs"]) == 5
    assert set(body["jobs"][0]) == {
        "id", "thread_id", "agent", "origin", "status", "draft_slug",
        "delivered", "created_at", "prompt",
    }
    all_ids = [j["id"] for j in body["jobs"]]

    page = client.get("/jobs", params={"limit": 2, "offset": 1}).json()
    assert page["total"] == 5
    assert page["limit"] == 2
    assert page["offset"] == 1
    assert [j["id"] for j in page["jobs"]] == all_ids[1:3]

    assert client.get("/jobs", params={"limit": 200}).status_code == 200
    for bad in ({"limit": 0}, {"limit": 201}, {"limit": "abc"},
                {"offset": -1}, {"offset": "abc"}):
        assert client.get("/jobs", params=bad).status_code == 422

    composed = client.get("/jobs", params={
        "origin": "web", "agent": "ops", "status": "done", "undelivered": "true",
    }).json()
    assert composed["total"] == 1
    assert [j["id"] for j in composed["jobs"]] == [jobs[1].id]
    assert client.get("/jobs", params={"undelivered": "true", "limit": 1}).json()["total"] == 1
    assert client.get("/jobs", params={"origin": "a2a:alpha"}).json()["total"] == 1
    assert client.get("/jobs", params={"agent": "researcher"}).json()["total"] == 3


def test_jobs_invalid_status_returns_400(tmp_path):
    from staffd.jobs import JobStatus

    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    app.state.store.create("t-1", "ops", "p")

    r = client.get("/jobs", params={"status": "bogus"})
    assert r.status_code == 400
    for status in JobStatus:
        assert status.value in r.json()["detail"]

    for status in JobStatus:
        ok = client.get("/jobs", params={"status": status.value})
        assert ok.status_code == 200
        assert ok.json()["total"] == (1 if status is JobStatus.queued else 0)


def test_jobs_pagination_page_navigation(tmp_path):
    """Test pagination: page 1 then page 2 via offset returns different results."""
    from staffd.jobs import JobStatus

    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    store = app.state.store

    jobs = [
        store.create(f"t-{i}", "ops" if i % 2 else "researcher", f"prompt {i}",
                     origin="web" if i < 4 else "a2a:alpha")
        for i in range(5)
    ]
    for job in jobs[:2]:
        store.set_status(job.id, JobStatus.running)
        store.set_status(job.id, JobStatus.done, result_path="/tmp/r.md")
    store.mark_delivered(jobs[0].id)

    # Page 1: limit=2, offset=0
    page1 = client.get("/jobs", params={"limit": 2, "offset": 0}).json()
    assert page1["total"] == 5
    assert page1["limit"] == 2
    assert page1["offset"] == 0
    page1_ids = [j["id"] for j in page1["jobs"]]

    # Page 2: limit=2, offset=2
    page2 = client.get("/jobs", params={"limit": 2, "offset": 2}).json()
    assert page2["total"] == 5
    assert page2["limit"] == 2
    assert page2["offset"] == 2
    page2_ids = [j["id"] for j in page2["jobs"]]

    # Pages should have different results
    assert page1_ids != page2_ids, "Page 1 and Page 2 should have different jobs"

    # Page 3: limit=2, offset=4
    page3 = client.get("/jobs", params={"limit": 2, "offset": 4}).json()
    assert page3["total"] == 5
    assert page3["limit"] == 2
    assert page3["offset"] == 4
    page3_ids = [j["id"] for j in page3["jobs"]]
    assert page3_ids != page1_ids and page3_ids != page2_ids


def test_jobs_filter_by_status_done(tmp_path):
    """Test single filter: filter by status=done matches store count."""
    from staffd.jobs import JobStatus

    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    store = app.state.store

    jobs = [
        store.create(f"t-{i}", "ops" if i % 2 else "researcher", f"prompt {i}",
                     origin="web" if i < 4 else "a2a:alpha")
        for i in range(5)
    ]
    for job in jobs[:2]:
        store.set_status(job.id, JobStatus.running)
        store.set_status(job.id, JobStatus.done, result_path="/tmp/r.md")
    store.mark_delivered(jobs[0].id)

    # Filter by status=done
    filtered = client.get("/jobs", params={"status": "done"}).json()
    assert filtered["total"] == 2  # only the 2 done jobs
    done_ids = [j["id"] for j in filtered["jobs"]]
    # Verify both done jobs are in the result
    assert len(done_ids) == 2


def test_jobs_combined_filters_status_agent(tmp_path):
    """Test combined filters: status + agent gives subset result."""
    from staffd.jobs import JobStatus

    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    store = app.state.store

    jobs = [
        store.create(f"t-{i}", "ops" if i % 2 else "researcher", f"prompt {i}",
                     origin="web" if i < 4 else "a2a:alpha")
        for i in range(5)
    ]
    for job in jobs[:2]:
        store.set_status(job.id, JobStatus.running)
        store.set_status(job.id, JobStatus.done, result_path="/tmp/r.md")

    # Combined filter: status=done + agent=researcher
    combined = client.get("/jobs", params={"status": "done", "agent": "researcher"}).json()
    assert combined["total"] == 1  # only researcher job that is done
    combined_ids = [j["id"] for j in combined["jobs"]]
    assert len(combined_ids) == 1

    # Also verify origin filter works
    origin_filter = client.get("/jobs", params={"origin": "web"}).json()
    assert origin_filter["total"] == 4  # 4 jobs with origin=web
    origin_ids = [j["id"] for j in origin_filter["jobs"]]
    assert len(origin_ids) == 4
