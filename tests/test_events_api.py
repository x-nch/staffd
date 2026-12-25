"""Event router: POST /events/{source} dedupes on ``(source, event_id)``.

Uses the same harness as ``tests/test_api.py``: a tmp config dir with the
workspace redirected, an ``InMemorySaver`` checkpointer, and a
``TestClient`` created without ``with`` so the lifespan (worker pool) does
not start - ``pool.submit`` only enqueues, which is all the route needs.
"""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app
from staffd.jobs import EventJobOutcome, JobStore


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def _make_app(tmp_path: Path, monkeypatch, token: str = "s3cret") -> TestClient:
    monkeypatch.setenv("STAFFD_API_TOKEN", token)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    return TestClient(app)


def _headers(token: str = "s3cret") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_event_create_then_duplicate(monkeypatch, tmp_path):
    client = _make_app(tmp_path, monkeypatch)
    store = client.app.state.store

    r = client.post("/events/gmail", json={"event_id": "e1", "message": "hi"},
                    headers=_headers())
    assert r.status_code == 202
    body = r.json()
    assert body["duplicate"] is False
    assert body["event_id"] == "e1"
    assert body["status"] == "queued"
    job_id = body["job_id"]
    thread_id = body["thread_id"]
    assert thread_id == "event-gmail-e1"

    job = store.get(job_id)
    assert job is not None
    assert job.status.value == "queued"
    assert job.prompt == "hi"
    assert job.origin == "event:gmail"

    r2 = client.post("/events/gmail", json={"event_id": "e1", "message": "hi"},
                     headers=_headers())
    assert r2.status_code == 202
    body2 = r2.json()
    assert body2["duplicate"] is True
    assert body2["job_id"] == job_id
    assert body2["thread_id"] == thread_id
    assert body2["status"] == "queued"

    jobs = [j for j in store.list() if j.thread_id == thread_id]
    assert len(jobs) == 1
    assert jobs[0].id == job_id


def test_same_event_id_different_source_is_new_job(monkeypatch, tmp_path):
    client = _make_app(tmp_path, monkeypatch)
    r1 = client.post("/events/gmail", json={"event_id": "shared", "message": "a"},
                     headers=_headers())
    r2 = client.post("/events/slack", json={"event_id": "shared", "message": "b"},
                     headers=_headers())
    assert r1.status_code == 202
    assert r2.status_code == 202
    assert r1.json()["duplicate"] is False
    assert r2.json()["duplicate"] is False
    assert r1.json()["job_id"] != r2.json()["job_id"]
    assert r1.json()["event_id"] == "shared"
    assert r2.json()["event_id"] == "shared"


def test_event_requires_valid_token(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.post("/events/gmail", json={"event_id": "e", "message": "hi"}).status_code == 401
    assert client.post("/events/gmail", json={"event_id": "e", "message": "hi"},
                       headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/events/gmail", json={"event_id": "e", "message": "hi"},
                       headers=_headers()).status_code == 202


def test_unknown_agent_rejected(monkeypatch, tmp_path):
    client = _make_app(tmp_path, monkeypatch)
    r = client.post("/events/gmail", json={"event_id": "e", "message": "hi", "agent": "nope"},
                    headers=_headers())
    assert r.status_code == 400
    assert r.json() == {"detail": "unknown agent 'nope'"}
    assert client.app.state.store.list() == []


def test_defaults_thread_id_and_origin(monkeypatch, tmp_path):
    client = _make_app(tmp_path, monkeypatch)
    store = client.app.state.store

    r = client.post("/events/gmail", json={"event_id": "e7", "message": "hi"},
                    headers=_headers())
    assert r.status_code == 202
    body = r.json()
    assert body["thread_id"] == "event-gmail-e7"
    assert body["duplicate"] is False
    job = store.get(body["job_id"])
    assert job is not None
    assert job.origin == "event:gmail"

    r2 = client.post("/events/gmail", json={"event_id": "e8", "message": "hi",
                                            "thread_id": "custom", "origin": "custom:origin"},
                     headers=_headers())
    assert r2.status_code == 202
    assert r2.json()["thread_id"] == "custom"
    assert store.get(r2.json()["job_id"]).origin == "custom:origin"


def test_whitespace_source_rejected(monkeypatch, tmp_path):
    client = _make_app(tmp_path, monkeypatch)
    r = client.post("/events/%20", json={"event_id": "e", "message": "hi"},
                    headers=_headers())
    assert r.status_code == 400
    assert r.json() == {"detail": "source must not be empty"}


def test_dedupe_survives_new_job_store(monkeypatch, tmp_path):
    client = _make_app(tmp_path, monkeypatch)
    store = client.app.state.store
    r = client.post("/events/gmail", json={"event_id": "e5", "message": "x"},
                    headers=_headers())
    assert r.status_code == 202
    job_id = r.json()["job_id"]

    store2 = JobStore(store.db_path)
    outcome, job = store2.create_event_job(source="gmail", event_id="e5", thread_id="t",
                                           agent="supervisor", prompt="x", origin="o")
    assert outcome is EventJobOutcome.duplicate
    assert job.id == job_id
