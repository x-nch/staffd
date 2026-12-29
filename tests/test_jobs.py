"""Job ledger: lifecycle transitions, persistence, undelivered queries, restart recovery."""
import json
from pathlib import Path

import pytest

from staffd.jobs import JobStatus, JobStore


def _store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs.db")


def test_create_persists_queued_job(tmp_path):
    store = _store(tmp_path)
    job = store.create(thread_id="t-1", agent="general", prompt="research X", origin="telegram-1")
    assert job.status is JobStatus.queued
    assert job.delivered is False
    again = JobStore(tmp_path / "jobs.db").get(job.id)   # new instance, same file
    assert again is not None and again.prompt == "research X"


def test_full_lifecycle(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-2", "explore", "where is auth")
    store.set_status(job.id, JobStatus.running)
    store.set_status(job.id, JobStatus.done, result_path="/tmp/r.md")
    got = store.get(job.id)
    assert got.status is JobStatus.done and got.result_path == "/tmp/r.md"


def test_invalid_transition_raises(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-3", "general", "x")
    with pytest.raises(ValueError):
        store.set_status(job.id, JobStatus.done)   # queued -> done not allowed


def test_list_filters_by_status_and_undelivered(tmp_path):
    store = _store(tmp_path)
    a = store.create("t-4", "general", "a")
    b = store.create("t-5", "general", "b")
    store.set_status(a.id, JobStatus.running)
    store.set_status(a.id, JobStatus.done, result_path="/tmp/a.md")
    assert [j.id for j in store.list(status=JobStatus.queued)] == [b.id]
    assert [j.id for j in store.list(undelivered=True)] == [a.id]
    store.mark_delivered(a.id)
    assert store.list(undelivered=True) == []


def test_list_filters_by_origin(tmp_path):
    from staffd.jobs import JobStore
    store = JobStore(tmp_path / "j.db")
    a = store.create(thread_id="t1", agent="researcher", prompt="p", origin="a2a:alpha")
    store.create(thread_id="t2", agent="researcher", prompt="p", origin="a2a:beta")
    assert [j.id for j in store.list(origin="a2a:alpha")] == [a.id]


def test_list_filters_by_agent(tmp_path):
    store = _store(tmp_path)
    a = store.create("t-1", "ops", "a", origin="web")
    store.create("t-2", "researcher", "b", origin="web")
    assert [j.id for j in store.list(agent="ops")] == [a.id]
    assert store.list(agent="unknown") == []


def test_list_pagination_and_count(tmp_path):
    store = _store(tmp_path)
    jobs = [
        store.create(f"t-{i}", "ops" if i % 2 else "researcher", f"p{i}", origin="web")
        for i in range(5)
    ]
    for job in jobs[:2]:
        store.set_status(job.id, JobStatus.running)
        store.set_status(job.id, JobStatus.done, result_path="/tmp/r.md")
    store.mark_delivered(jobs[0].id)

    newest_first = [j.id for j in store.list()]
    assert set(newest_first) == {j.id for j in jobs}
    assert [j.id for j in store.list(limit=2, offset=0)] == newest_first[:2]
    assert [j.id for j in store.list(limit=2, offset=2)] == newest_first[2:4]
    assert [j.id for j in store.list(limit=2, offset=4)] == newest_first[4:]
    assert store.list(limit=2, offset=5) == []
    assert [j.id for j in store.list(offset=3)] == newest_first[3:]

    assert store.count() == 5
    assert store.count(status=JobStatus.done) == 2
    assert store.count(undelivered=True) == 1
    assert store.count(agent="ops") == 2
    assert store.count(origin="web") == 5
    assert store.count(status=JobStatus.done, agent="ops") == 1
    assert [j.id for j in store.list(status=JobStatus.done, undelivered=True, agent="ops")] == [
        jobs[1].id
    ]
    assert store.count(status=JobStatus.done, undelivered=True, agent="ops") == 1


def test_latest_for_thread_returns_newest_job(tmp_path):
    store = _store(tmp_path)
    store.create("t-dup", "general", "first", origin="a2a:alpha")
    second = store.create("t-dup", "general", "second")
    store.create("t-other", "general", "other")

    latest = store.latest_for_thread("t-dup")

    assert latest is not None and latest.id == second.id
    assert store.latest_for_thread("t-missing") is None


def test_awaiting_approval_can_be_cancelled(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-7", "drafter", "send reply")
    store.set_status(job.id, JobStatus.running)
    store.set_status(job.id, JobStatus.awaiting_approval)
    store.set_status(job.id, JobStatus.cancelled)
    assert store.get(job.id).status is JobStatus.cancelled


def test_recover_running_requeues(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-6", "general", "x")
    store.set_status(job.id, JobStatus.running)
    assert store.recover_running() == 1
    assert store.get(job.id).status is JobStatus.queued


def test_set_status_emits_one_event_per_successful_transition(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-ev", "general", "x")
    assert store.events_since(job.id) == []

    store.set_status(job.id, JobStatus.running)
    events = store.events_since(job.id)
    assert len(events) == 1
    assert events[0].job_id == job.id and events[0].kind == "status"
    assert json.loads(events[0].payload)["status"] == "running"

    store.set_status(job.id, JobStatus.done, result_path="/tmp/x.md")
    events = store.events_since(job.id)
    assert len(events) == 2
    assert [e.seq for e in events] == sorted(e.seq for e in events)
    assert json.loads(events[-1].payload)["status"] == "done"


def test_set_status_event_payload_carries_draft_slug_and_error(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-payload", "drafter", "x")
    store.set_status(job.id, JobStatus.running, draft_slug="draft-1")
    store.set_status(job.id, JobStatus.failed, error="boom")

    payloads = [json.loads(e.payload) for e in store.events_since(job.id)]
    assert payloads[0]["draft_slug"] == "draft-1"
    assert payloads[0]["error"] is None
    assert payloads[1]["status"] == "failed" and payloads[1]["error"] == "boom"


def test_set_status_emits_no_event_for_illegal_transition(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-bad", "general", "x")
    with pytest.raises(ValueError):
        store.set_status(job.id, JobStatus.done)   # queued -> done not allowed

    assert store.events_since(job.id) == []
    assert store.latest_seq(job.id) == 0


def test_events_since_filters_by_job_and_seq(tmp_path):
    store = _store(tmp_path)
    a = store.create("t-a", "general", "a")
    b = store.create("t-b", "general", "b")
    store.set_status(a.id, JobStatus.running)
    store.set_status(b.id, JobStatus.running)
    store.set_status(a.id, JobStatus.done)

    a_events = store.events_since(a.id)
    assert len(a_events) == 2
    assert all(e.job_id == a.id for e in a_events)

    tail = store.events_since(a.id, after_seq=a_events[0].seq)
    assert [e.seq for e in tail] == [a_events[1].seq]
    assert len(store.events_since(b.id)) == 1


def test_events_since_respects_limit(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-limit", "general", "x")
    store.set_status(job.id, JobStatus.running)
    store.set_status(job.id, JobStatus.done)

    first = store.events_since(job.id, limit=1)
    assert len(first) == 1
    assert first[0].seq == store.events_since(job.id)[0].seq


def test_latest_seq_tracks_newest_event(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-seq", "general", "x")
    assert store.latest_seq(job.id) == 0

    store.set_status(job.id, JobStatus.running)
    first = store.latest_seq(job.id)
    store.set_status(job.id, JobStatus.done)

    assert first > 0
    assert store.latest_seq(job.id) == store.events_since(job.id)[-1].seq


def test_set_status_guarded_update_detects_stale_transition(tmp_path, monkeypatch):
    import pytest
    from staffd.jobs import JobStatus, JobStore

    store = JobStore(tmp_path / "jobs.db")
    job = store.create(thread_id="t", agent="supervisor", prompt="p")
    store.set_status(job.id, JobStatus.running)
    stale = store.get(job.id)                    # snapshot taken before the race
    store.set_status(job.id, JobStatus.cancelled)  # a concurrent cancel wins
    monkeypatch.setattr(
        store, "get", lambda jid: stale if jid == job.id else JobStore.get(store, jid)
    )
    with pytest.raises(ValueError):
        store.set_status(job.id, JobStatus.done)  # must not overwrite the cancellation
    assert JobStore.get(store, job.id).status is JobStatus.cancelled
