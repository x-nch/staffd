"""Job ledger: lifecycle transitions, persistence, undelivered queries, restart recovery."""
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


def test_recover_running_requeues(tmp_path):
    store = _store(tmp_path)
    job = store.create("t-6", "general", "x")
    store.set_status(job.id, JobStatus.running)
    assert store.recover_running() == 1
    assert store.get(job.id).status is JobStatus.queued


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
