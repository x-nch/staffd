"""Tests for the structured approval read/edit routes (P1-04)."""

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd import staff, supervisor
from staffd.api import create_app
from tests.test_api import _approval_graph, _config_dir
from tests.test_approval_banner_live import _config_dir as _live_config_dir
from tests.test_approval_banner_live import _park_job, _patch_invoke, _scripted


@pytest.fixture
def live_approval_client(monkeypatch, tmp_path):
    _patch_invoke(monkeypatch, supervisor, _scripted(["executor", "FINISH"]))
    _patch_invoke(
        monkeypatch,
        staff.executor,
        _scripted(['{"tool": "fake__echo", "args": {"text": "approval-banner-live"}}']),
    )
    app = create_app(config_dir=_live_config_dir(tmp_path), checkpointer=InMemorySaver())
    with TestClient(app) as client:
        yield client, tmp_path / "workspace"


@pytest.fixture
def approval_client(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "staffd.api.build_graph",
        lambda cfg, checkpointer: _approval_graph(checkpointer),
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    return TestClient(app), tmp_path / "workspace"


def _park(client: TestClient) -> str:
    r = client.post("/run", json={"thread_id": "ap-api-1", "message": "send the reply"})
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    for _ in range(10):
        client.app.state.pool.run_once()
        if client.get(f"/jobs/{job_id}").json()["job"]["status"] == "awaiting_approval":
            return job_id
    pytest.fail(f"job {job_id} did not park on an interrupt")


def test_get_approval_returns_interrupt_value_and_draft(approval_client):
    client, workspace = approval_client
    job_id = _park(client)

    r = client.get(f"/jobs/{job_id}/approval")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "job_id": job_id,
        "action": "Email reply",
        "draft": str(workspace / "drafts/reply-1.md"),
        "draft_slug": "reply-1",
        "content": (workspace / "drafts/reply-1.md").read_text(),
    }
    assert "Status: pending approval" in r.json()["content"]
    assert "Hi boss" in r.json()["content"]


def test_get_approval_404_and_409(approval_client):
    client, _ = approval_client

    assert client.get("/jobs/no-such-job/approval").status_code == 404

    r = client.post("/run", json={"thread_id": "ap-api-queued", "message": "send the reply"})
    queued_id = r.json()["job_id"]
    r = client.get(f"/jobs/{queued_id}/approval")
    assert r.status_code == 409
    assert r.json()["status"] == "queued"
    assert "is not awaiting approval" in r.json()["detail"]

    job_id = _park(client)
    resumed = client.post(f"/jobs/{job_id}/resume", json={"decision": "yes"})
    assert resumed.status_code == 200
    r = client.get(f"/jobs/{job_id}/approval")
    assert r.status_code == 409
    assert r.json()["status"] == "done"


def test_put_approval_draft_writes_only_the_draft(approval_client):
    client, workspace = approval_client
    job_id = _park(client)
    info = client.get(f"/jobs/{job_id}/approval").json()
    edited = info["content"].replace("Hi boss", "Hi boss, reviewed") + "\nExtra line.\n"

    r = client.put(f"/jobs/{job_id}/approval/draft", json={"content": edited})
    assert r.status_code == 200, r.text
    assert r.json() == {"content": edited}

    draft = workspace / "drafts/reply-1.md"
    assert draft.read_text() == edited
    assert client.get(f"/jobs/{job_id}/approval").json()["content"] == edited
    assert client.get(f"/jobs/{job_id}").json()["job"]["status"] == "awaiting_approval"
    assert not (workspace / "state/approvals/reply-1.executed").exists()


def test_put_approval_draft_never_accepts_client_paths(approval_client):
    client, workspace = approval_client
    job_id = _park(client)
    outside = workspace.parent / "escape.md"

    r = client.put(
        f"/jobs/{job_id}/approval/draft",
        json={
            "content": "safe edit",
            "draft": "/tmp/should-not-be-written.md",
            "draft_slug": "../../escape",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"content": "safe edit"}
    assert (workspace / "drafts/reply-1.md").read_text() == "safe edit"
    assert not outside.exists()
    assert not (workspace / "escape.md").exists()


def test_put_approval_draft_404_and_409(approval_client):
    client, _ = approval_client

    assert client.put("/jobs/no-such-job/approval/draft", json={"content": "x"}).status_code == 404

    queued_id = client.post(
        "/run", json={"thread_id": "ap-api-queued-2", "message": "send the reply"}
    ).json()["job_id"]
    r = client.put(f"/jobs/{queued_id}/approval/draft", json={"content": "x"})
    assert r.status_code == 409
    assert r.json()["status"] == "queued"

    job_id = _park(client)
    assert client.post(f"/jobs/{job_id}/resume", json={"decision": "yes"}).status_code == 200
    r = client.put(f"/jobs/{job_id}/approval/draft", json={"content": "x"})
    assert r.status_code == 409
    assert r.json()["status"] == "done"


def test_put_draft_then_resume_compliance_scans_current_draft(approval_client):
    client, workspace = approval_client
    job_id = _park(client)
    secret = "sk-" + "a" * 24
    edited = (
        "# Email reply\nStatus: pending approval\nTarget: boss@example.com\n---\n"
        f"Please send {secret}\n"
    )

    r = client.put(f"/jobs/{job_id}/approval/draft", json={"content": edited})
    assert r.status_code == 200

    resumed = client.post(f"/jobs/{job_id}/resume", json={"decision": "yes"})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "done"
    assert resumed.json()["result"].startswith("blocked by compliance scan")
    assert "Status: blocked by compliance scan" in (workspace / "drafts/reply-1.md").read_text()


def test_approval_routes_require_operator_token(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_API_TOKEN", "op-secret")
    monkeypatch.setattr(
        "staffd.api.build_graph",
        lambda cfg, checkpointer: _approval_graph(checkpointer),
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    headers = {"Authorization": "Bearer op-secret"}

    r = client.post(
        "/run",
        json={"thread_id": "ap-token", "message": "send the reply"},
        headers=headers,
    )
    job_id = r.json()["job_id"]
    for _ in range(10):
        client.app.state.pool.run_once()
        if client.get(f"/jobs/{job_id}", headers=headers).json()["job"]["status"] == "awaiting_approval":
            break

    assert client.get(f"/jobs/{job_id}/approval").status_code == 401
    assert client.put(f"/jobs/{job_id}/approval/draft", json={"content": "x"}).status_code == 401
    assert client.get(f"/jobs/{job_id}/approval", headers=headers).status_code == 200
    assert client.put(
        f"/jobs/{job_id}/approval/draft", json={"content": "x"}, headers=headers
    ).status_code == 200


def test_live_approval_read_edit_resume(live_approval_client):
    client, workspace = live_approval_client
    job_id = _park_job(client, "ap-api-live", "edit")
    info = client.get(f"/jobs/{job_id}/approval")
    assert info.status_code == 200, info.text
    body = info.json()
    assert set(body) == {"job_id", "action", "draft", "draft_slug", "content"}
    assert body["job_id"] == job_id
    assert body["action"] == "MCP tool fake__echo"
    assert body["draft_slug"].startswith("mcp-fake-echo-")
    assert "approval-banner-live" in body["content"]

    edited = body["content"].replace("Status: pending approval", "Status: pending approval\nNote: reviewed by human")
    r = client.put(f"/jobs/{job_id}/approval/draft", json={"content": edited})
    assert r.status_code == 200, r.text
    assert r.json() == {"content": edited}
    draft = workspace / "drafts" / f"{body['draft_slug']}.md"
    assert draft.read_text() == edited
    assert client.get(f"/jobs/{job_id}/approval").json()["content"] == edited

    resumed = client.post(f"/jobs/{job_id}/resume", json={"decision": "yes"})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "done"
    assert "approval-banner-live" in resumed.json()["result"]
    assert "Note: reviewed by human" in draft.read_text()
    assert "Status: approved" in draft.read_text()
