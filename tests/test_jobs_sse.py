"""SSE tail of durable job events: GET /jobs/{job_id}/events."""

import json
import threading
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd import api as api_module
from staffd.api import create_app
from staffd.jobs import JobStatus

_HEADERS = {"Authorization": "Bearer op-secret"}


@pytest.fixture
def fast_poll(monkeypatch):
    """Short poll/keepalive/max-wait so TestClient streams finish promptly."""
    monkeypatch.setattr(api_module, "_JOB_EVENTS_POLL_S", 0.01)
    monkeypatch.setattr(api_module, "_JOB_EVENTS_HEARTBEAT_S", 0.05)
    monkeypatch.setattr(api_module, "_JOB_EVENTS_MAX_WAIT_S", 1.0)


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


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("STAFFD_API_TOKEN", "op-secret")
    return create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())


def _frames(text: str) -> list[dict]:
    """Parse ``data:`` JSON frames (ignoring SSE comments like keepalives)."""
    frames = []
    for block in text.split("\n\n"):
        data = "\n".join(
            line[len("data: "):]
            for line in block.splitlines()
            if line.startswith("data: ")
        )
        if data:
            frames.append(json.loads(data))
    return frames


def _job(store, status: JobStatus = JobStatus.queued):
    job = store.create("thread-1", "researcher", "do work")
    if status is not JobStatus.queued:
        store.set_status(job.id, JobStatus.running)
    if status in {JobStatus.done, JobStatus.failed, JobStatus.cancelled}:
        store.set_status(job.id, status)
    return store.get(job.id)


def test_job_events_streams_events_and_done(app, fast_poll):
    store = app.state.store
    job = _job(store, JobStatus.done)
    events = store.events_since(job.id)
    assert len(events) == 2

    with TestClient(app).stream(
        "GET", f"/jobs/{job.id}/events", headers=_HEADERS
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-store"
        frames = _frames(response.read().decode())

    assert frames[:-1] == [
        {
            "event": event.kind,
            "seq": event.seq,
            "job_id": job.id,
            "kind": event.kind,
            "payload": json.loads(event.payload),
            "created_at": event.created_at,
        }
        for event in events
    ]
    assert frames[-1] == {"event": "done", "seq": store.latest_seq(job.id)}
    assert frames[0]["payload"]["status"] == "running"
    assert frames[1]["payload"]["status"] == "done"


@pytest.mark.parametrize("status", [JobStatus.done, JobStatus.failed, JobStatus.cancelled])
def test_job_events_closes_on_every_terminal_status(app, fast_poll, status):
    store = app.state.store
    job = _job(store, status)

    frames = _frames(
        TestClient(app).get(f"/jobs/{job.id}/events", headers=_HEADERS).text
    )

    assert frames[-1] == {"event": "done", "seq": store.latest_seq(job.id)}


def test_job_events_resumes_after_seq_and_respects_limit(app, fast_poll):
    store = app.state.store
    job = store.create("thread-1", "researcher", "do work")
    store.set_status(job.id, JobStatus.running)
    store.set_status(job.id, JobStatus.awaiting_approval)
    store.set_status(job.id, JobStatus.running)
    store.set_status(job.id, JobStatus.done)
    events = store.events_since(job.id)
    after = events[0].seq

    with TestClient(app).stream(
        "GET",
        f"/jobs/{job.id}/events",
        params={"after_seq": after, "limit": 1},
        headers=_HEADERS,
    ) as response:
        frames = _frames(response.read().decode())

    seqs = [frame["seq"] for frame in frames if "seq" in frame and "kind" in frame]
    assert seqs == [event.seq for event in events[1:]]
    assert frames[-1] == {"event": "done", "seq": store.latest_seq(job.id)}


def test_job_events_waits_for_live_status_transition(app, fast_poll):
    store = app.state.store
    job = _job(store, JobStatus.running)
    expected = json.loads(store.events_since(job.id)[0].payload)

    def finish() -> None:
        time.sleep(0.05)
        store.set_status(job.id, JobStatus.done)

    threading.Thread(target=finish, daemon=True).start()

    with TestClient(app).stream(
        "GET", f"/jobs/{job.id}/events", headers=_HEADERS
    ) as response:
        frames = _frames(response.read().decode())

    assert frames[0]["payload"] == expected
    assert frames[1]["payload"]["status"] == "done"
    assert frames[-1] == {"event": "done", "seq": store.latest_seq(job.id)}


def test_job_events_bounded_wait_on_non_terminal_job(app, fast_poll):
    store = app.state.store
    job = _job(store, JobStatus.running)
    latest = store.latest_seq(job.id)

    response = TestClient(app).get(f"/jobs/{job.id}/events", headers=_HEADERS)

    assert response.status_code == 200
    frames = _frames(response.text)
    assert frames[0]["kind"] == "status"
    assert frames[-1] == {"event": "done", "seq": latest}


def test_job_events_emits_keepalive_while_idle(app, monkeypatch):
    monkeypatch.setattr(api_module, "_JOB_EVENTS_POLL_S", 0.01)
    monkeypatch.setattr(api_module, "_JOB_EVENTS_HEARTBEAT_S", 0.02)
    monkeypatch.setattr(api_module, "_JOB_EVENTS_MAX_WAIT_S", 0.1)
    store = app.state.store
    job = _job(store, JobStatus.running)

    response = TestClient(app).get(f"/jobs/{job.id}/events", headers=_HEADERS)

    assert ": keepalive\n\n" in response.text
    assert _frames(response.text)[-1] == {
        "event": "done",
        "seq": store.latest_seq(job.id),
    }


def test_job_events_early_disconnect_does_not_cancel_job(app, fast_poll):
    store = app.state.store
    job = _job(store, JobStatus.running)

    with TestClient(app).stream(
        "GET", f"/jobs/{job.id}/events", headers=_HEADERS
    ) as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        first = next(line for line in lines if line.startswith(("data: ", ": ")))
        assert first.startswith(("data: ", ": keepalive"))

    assert store.get(job.id).status is JobStatus.running


def test_job_events_unknown_job_and_auth(app, fast_poll):
    client = TestClient(app)
    assert client.get("/jobs/no-such-job/events").status_code == 401
    assert client.get("/jobs/no-such-job/events", headers=_HEADERS).status_code == 404
    assert client.get(
        "/jobs/no-such-job/events",
        headers={"Authorization": "Bearer a2a-secret"},
    ).status_code == 401


def test_job_events_rejects_invalid_query(app, fast_poll):
    store = app.state.store
    job = _job(store, JobStatus.done)
    client = TestClient(app)
    for params in ({"after_seq": -1}, {"limit": 0}, {"limit": 201}):
        assert client.get(
            f"/jobs/{job.id}/events", params=params, headers=_HEADERS
        ).status_code == 422


def test_job_events_documented_as_sse_in_openapi(app):
    spec = app.openapi()
    operation = spec["paths"]["/jobs/{job_id}/events"]["get"]
    assert "text/event-stream" in operation["responses"]["200"]["content"]
