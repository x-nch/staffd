"""At-most-once operation matrix for approval-gated MCP tools.

Every operation runs against the real staff graph (build_graph through
create_app) with a counting fake MCP tool in place of the MCP registry, so the
approval interrupt, the execution receipt and the cancellation check are all
exercised exactly as in production:

- approve:     run -> AUTH_REQUIRED -> resume yes -> executed once; a second
               resume yes is a no-op (already done, receipt exists);
- reject:      run -> AUTH_REQUIRED -> resume no -> never executed;
- cancel:      run -> AUTH_REQUIRED -> CancelTask -> resume yes -> never executed;
- restart:     a pre-written execution receipt (a crash between execution and
               checkpoint) makes a fresh resume skip execution.
"""

import json
from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver

from staffd import trust
from staffd.api import create_app
from staffd.approval_protocol import ApprovalRequired
from staffd.jobs import JobStatus

TOOL = "fake__echo"
TOOL_CALL = json.dumps({"tool": TOOL, "args": {"text": "hi"}})

A2A_HEADERS = {"A2A-Version": "1.0", "Authorization": "Bearer a2a-secret"}


class _ApprovalTool(BaseTool):
    """An approval-classified MCP tool: it never runs on its own."""

    name: str = TOOL
    description: str = "counted approval tool"

    def _run(self, **kwargs) -> str:
        trust.ensure_mcp_allowed(self.name)
        raise ApprovalRequired(self.name, kwargs)


class _CountingRegistry:
    """MCP registry stand-in whose execute_approved records every execution."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._tool = _ApprovalTool()

    def tools(self) -> dict[str, BaseTool]:
        return {TOOL: self._tool}

    def execute_approved(self, tool_name: str, arguments: dict) -> str:
        trust.ensure_mcp_allowed(tool_name)
        self.calls.append((tool_name, arguments))
        return f"executed {tool_name}"


class _ScriptedModel:
    """Stands in for invoke_with_resilience: replies in order, then repeats."""

    def __init__(self, *replies: str) -> None:
        self._replies = list(replies)
        self.calls = 0

    def __call__(self, role, cfg, messages, **kwargs) -> AIMessage:
        reply = self._replies[min(self.calls, len(self._replies) - 1)]
        self.calls += 1
        return AIMessage(content=reply)


def _script(monkeypatch) -> None:
    executor = _ScriptedModel(TOOL_CALL, "tool finished")
    supervisor = _ScriptedModel("FINISH")
    monkeypatch.setattr(
        "staffd.staff.executor.invoke_with_resilience",
        lambda role, cfg, messages, **kw: executor(role, cfg, messages),
    )
    monkeypatch.setattr(
        "staffd.supervisor.invoke_with_resilience",
        lambda role, cfg, messages, **kw: supervisor(role, cfg, messages),
    )


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    staff["a2a"] = {
        "allowed_mcp_tools": ["fake__*"],
        "card": {"exposed_skills": ["executor"]},
    }
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def _app(
    monkeypatch,
    registry: _CountingRegistry,
    *,
    config_dir: Path,
    checkpointer=None,
):
    monkeypatch.setenv("STAFFD_A2A_TOKEN", "a2a-secret")
    monkeypatch.setattr("staffd.api.McpRegistry", lambda servers: registry)
    return create_app(
        config_dir=config_dir,
        checkpointer=checkpointer if checkpointer is not None else InMemorySaver(),
    )


def _rpc(client: TestClient, method: str, params: dict) -> dict:
    body = {"jsonrpc": "2.0", "id": "req-1", "method": method, "params": params}
    return client.post("/a2a", json=body, headers=A2A_HEADERS).json()


def _send(client: TestClient) -> dict:
    reply = _rpc(
        client,
        "SendMessage",
        {
            "message": {
                "messageId": "m-1",
                "role": "user",
                "parts": [{"text": "run the counted tool"}],
                "metadata": {"skill": "executor"},
            },
            "configuration": {"returnImmediately": True},
            "metadata": {"clientId": "alpha"},
        },
    )
    return reply["result"]["task"]


def _park(tmp_path, monkeypatch, registry, *, config_dir=None, checkpointer=None):
    """Run one A2A task until its approval interrupt parks the job."""
    app = _app(
        monkeypatch,
        registry,
        config_dir=config_dir or _config_dir(tmp_path),
        checkpointer=checkpointer,
    )
    client = TestClient(app)
    task = _send(client)
    app.state.pool.run_once()  # process the submitted job deterministically
    job = app.state.store.get(task["id"])
    assert job.status is JobStatus.awaiting_approval
    parked = _rpc(client, "GetTask", {"id": job.id, "metadata": {"clientId": "alpha"}})
    assert parked["result"]["task"]["status"]["state"] == "TASK_STATE_AUTH_REQUIRED"
    return app, client, job


def _receipt(app, job) -> Path:
    workspace = Path(app.state.config.staff["ops"].workspace)
    return workspace / "state" / "approvals" / f"{job.draft_slug}.executed"


def test_approve_executes_once_and_a_second_resume_is_a_noop(tmp_path, monkeypatch):
    registry = _CountingRegistry()
    _script(monkeypatch)
    app, client, job = _park(tmp_path, monkeypatch, registry)

    first = client.post(f"/jobs/{job.id}/resume", json={"decision": "yes"})

    assert first.status_code == 200
    assert first.json()["status"] == "done"
    assert registry.calls == [(TOOL, {"text": "hi"})]
    receipt = _receipt(app, job)
    assert receipt.exists()

    # A second operator resume: the job route refuses it and the thread-level
    # resume reaches a finished graph, so neither executes the tool again.
    assert client.post(f"/jobs/{job.id}/resume", json={"decision": "yes"}).status_code == 409
    again = client.post("/resume", json={"thread_id": job.thread_id, "decision": "yes"})
    assert again.status_code == 200
    assert registry.calls == [(TOOL, {"text": "hi"})]


def test_reject_never_executes(tmp_path, monkeypatch):
    registry = _CountingRegistry()
    _script(monkeypatch)
    app, client, job = _park(tmp_path, monkeypatch, registry)

    reply = client.post(f"/jobs/{job.id}/resume", json={"decision": "no"})

    assert reply.status_code == 200
    assert "rejected" in reply.json()["result"]
    assert registry.calls == []
    assert not _receipt(app, job).exists()


def test_cancel_then_resume_never_executes(tmp_path, monkeypatch):
    registry = _CountingRegistry()
    _script(monkeypatch)
    app, client, job = _park(tmp_path, monkeypatch, registry)

    cancelled = _rpc(client, "CancelTask", {"id": job.id, "metadata": {"clientId": "alpha"}})
    assert cancelled["result"]["task"]["status"]["state"] == "TASK_STATE_CANCELED"

    # The operator resume after the cancel must be refused, not execute.
    resumed = client.post("/resume", json={"thread_id": job.thread_id, "decision": "yes"})

    assert resumed.status_code == 200
    assert resumed.json()["result"] == "cancelled"
    assert registry.calls == []
    # The job route refuses outright, and a further thread resume stays refused.
    assert client.post(f"/jobs/{job.id}/resume", json={"decision": "yes"}).status_code == 409
    client.post("/resume", json={"thread_id": job.thread_id, "decision": "yes"})
    assert registry.calls == []
    assert app.state.store.get(job.id).status is JobStatus.cancelled


def test_restart_with_a_receipt_never_reexecutes(tmp_path, monkeypatch):
    registry = _CountingRegistry()
    _script(monkeypatch)
    config_dir = _config_dir(tmp_path)
    db = tmp_path / "checkpoints.db"
    with SqliteSaver.from_conn_string(str(db)) as saver:
        app, client, job = _park(
            tmp_path, monkeypatch, registry, config_dir=config_dir, checkpointer=saver
        )
        # A crash between executing the call and checkpointing it leaves the
        # receipt on disk and the graph still interrupted: pre-write it.
        receipt = _receipt(app, job)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(f"{TOOL} {{}}")

        # Restart: a fresh app (and graph) over the same checkpoint db + workspace.
        restarted = _app(
            monkeypatch, registry, config_dir=config_dir, checkpointer=saver
        )
        reply = TestClient(restarted).post(
            f"/jobs/{job.id}/resume", json={"decision": "yes"}
        )

    assert reply.status_code == 200
    assert "already executed" in reply.json()["result"]
    assert registry.calls == []
