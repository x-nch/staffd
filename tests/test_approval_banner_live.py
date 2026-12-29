"""Local live test of the awaiting_approval path through staffd's HTTP API.

Creates real parked jobs via POST /run using an isolated staffd instance whose
only MCP tool is a harmless local echo server classified as approval-required.
Exercises GET /jobs?status=awaiting_approval, GET /jobs/{id}, and both
POST /jobs/{id}/resume decisions ("yes" and "no"). Nothing leaves the Mac and
the running daemon on :4700 is untouched.
"""

import sys
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app
from staffd import supervisor, staff

FAKE_MCP = [sys.executable, str(Path(__file__).parent / "fakes" / "mcp_server.py")]


class _Scripted(FakeMessagesListChatModel):
    """Repeats the scripted responses in order (last one sticks)."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _patch_invoke(monkeypatch, module, model):
    monkeypatch.setattr(
        module,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff_cfg = yaml.safe_load((src / "staff.yaml").read_text())
    staff_cfg["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff_cfg))
    (dst / "mcp.yaml").write_text(
        yaml.safe_dump(
            {
                "servers": [
                    {
                        "name": "fake",
                        "command": FAKE_MCP,
                        "approval_tools": ["echo"],
                    }
                ]
            }
        )
    )
    (dst / "toolsets.yaml").write_text(
        yaml.safe_dump(
            {
                "toolsets": {"fake-echo": {"mcp": ["fake__echo"]}},
                "agents": {"roles": {"executor": ["fake-echo"]}},
            }
        )
    )
    return dst


def _park_job(client: TestClient, thread_id: str, marker: str) -> str:
    """Create a real background job through POST /run and wait for its interrupt."""
    r = client.post(
        "/run",
        json={
            "thread_id": thread_id,
            "message": f"approval-banner-live: call fake__echo with {marker}",
        },
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = client.get(f"/jobs/{job_id}").json()["job"]
        if job["status"] == "awaiting_approval":
            return job_id
        if job["status"] not in {"queued", "running"}:
            pytest.fail(f"job {job_id} parked unexpectedly as {job['status']}: {job}")
        time.sleep(0.05)
    pytest.fail(f"job {job_id} did not reach awaiting_approval in time")


@pytest.fixture
def live_client(monkeypatch, tmp_path):
    _patch_invoke(monkeypatch, supervisor, _scripted(["executor", "FINISH"]))
    _patch_invoke(
        monkeypatch,
        staff.executor,
        _scripted(['{"tool": "fake__echo", "args": {"text": "approval-banner-live"}}']),
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    with TestClient(app) as client:
        yield client, tmp_path / "workspace"


def test_approval_banner_live_approve_and_reject(live_client):
    client, workspace = live_client

    assert client.get("/mcp").json()["tools"] == ["fake__echo"]

    # --- Approve path: /approve sends decision "yes" via POST /jobs/{id}/resume ---
    approved_id = _park_job(client, "ap-live-yes", "approve")
    parked = client.get("/jobs?status=awaiting_approval").json()["jobs"]
    assert [j["id"] for j in parked] == [approved_id]
    detail = client.get(f"/jobs/{approved_id}").json()["job"]
    slug = detail["draft_slug"]
    assert slug and slug.startswith("mcp-fake-echo-")
    assert detail["result"] is None
    draft = workspace / "drafts" / f"{slug}.md"
    assert "Status: pending approval" in draft.read_text()

    r = client.post(f"/jobs/{approved_id}/resume", json={"decision": "yes"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "done"
    assert r.json()["result"].startswith("approved: MCP tool fake__echo")
    assert "approval-banner-live" in r.json()["result"]
    assert "Status: approved " in draft.read_text()
    receipt = workspace / "state" / "approvals" / f"{slug}.executed"
    assert receipt.exists()
    assert "fake__echo" in receipt.read_text()

    # A second approval click on the same job must surface the 409 the banner shows.
    again = client.post(f"/jobs/{approved_id}/resume", json={"decision": "yes"})
    assert again.status_code == 409
    assert again.json()["status"] == "done"
    assert "is not awaiting approval" in again.json()["detail"]

    # --- Reject path: /reject sends decision "no" via POST /jobs/{id}/resume ---
    rejected_id = _park_job(client, "ap-live-no", "reject")
    rejected_slug = client.get(f"/jobs/{rejected_id}").json()["job"]["draft_slug"]
    rejected_draft = workspace / "drafts" / f"{rejected_slug}.md"
    assert "Status: pending approval" in rejected_draft.read_text()

    r = client.post(f"/jobs/{rejected_id}/resume", json={"decision": "no"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "done"
    assert r.json()["result"] == "rejected: MCP tool fake__echo"
    assert "Status: rejected" in rejected_draft.read_text()
    assert not (workspace / "state" / "approvals" / f"{rejected_slug}.executed").exists()

    # Cleanup: no parked jobs remain; all state lives in the temp workspace.
    assert client.get("/jobs?status=awaiting_approval").json()["jobs"] == []
    assert client.get(f"/jobs/{approved_id}").json()["job"]["status"] == "done"
    assert client.get(f"/jobs/{rejected_id}").json()["job"]["status"] == "done"
