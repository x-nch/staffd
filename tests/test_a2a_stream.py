"""Snapshot read: the task and its latest event seq, atomically and client-scoped."""

import sqlite3
from pathlib import Path

import pytest

from staffd.a2a import errors
from staffd.a2a.errors import A2aError
from staffd.a2a.stream import snapshot
from staffd.jobs import Job, JobStatus, JobStore


def _store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs.db")


def _job(
    store: JobStore, *, origin: str = "a2a:alpha", thread: str = "ctx-1"
) -> Job:
    return store.create(thread, "researcher", "work", origin=origin)


# --- the snapshot -----------------------------------------------------------


def test_snapshot_returns_the_task_and_latest_seq(tmp_path):
    store = _store(tmp_path)
    job = _job(store)

    task, seq = snapshot(store, job.id, "alpha")

    assert task["id"] == job.id
    assert task["contextId"] == "ctx-1"
    assert task["status"]["state"] == "TASK_STATE_SUBMITTED"
    assert seq == 0


def test_snapshot_reflects_transitions_and_covers_their_events(tmp_path):
    store = _store(tmp_path)
    job = _job(store)
    store.set_status(job.id, JobStatus.running)
    store.set_status(job.id, JobStatus.done)

    task, seq = snapshot(store, job.id, "alpha")

    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert seq == store.latest_seq(job.id) == 2


def test_a_job_created_later_has_a_higher_seq_and_seq_stays_per_job(tmp_path):
    store = _store(tmp_path)
    first = _job(store, thread="ctx-1")
    store.set_status(first.id, JobStatus.running)
    second = _job(store, thread="ctx-2")
    store.set_status(second.id, JobStatus.running)

    _, first_seq = snapshot(store, first.id, "alpha")
    _, second_seq = snapshot(store, second.id, "alpha")

    assert first_seq == 1
    assert second_seq == 2
    assert second_seq > first_seq


# --- scoping ----------------------------------------------------------------


def test_snapshot_of_a_foreign_client_is_the_same_not_found(tmp_path):
    store = _store(tmp_path)
    job = _job(store, origin="a2a:beta")

    with pytest.raises(A2aError) as foreign:
        snapshot(store, job.id, "alpha")
    with pytest.raises(A2aError) as unknown:
        snapshot(store, "does-not-exist", "alpha")

    assert foreign.value.code == errors.TASK_NOT_FOUND
    assert foreign.value.message == unknown.value.message


def test_snapshot_of_a_local_job_is_not_found(tmp_path):
    store = _store(tmp_path)
    job = _job(store, origin="")

    with pytest.raises(A2aError) as exc:
        snapshot(store, job.id, "alpha")

    assert exc.value.code == errors.TASK_NOT_FOUND


# --- atomicity --------------------------------------------------------------


class _ConnProxy:
    """A connection that runs ``before_max_seq`` just before the seq read.

    Everything is forwarded to the real connection; the hook lets a test write
    to the database from a second connection exactly between snapshot's two
    reads, which is the interleaving the single transaction must rule out.
    """

    def __init__(self, conn: sqlite3.Connection, state: dict, before_max_seq) -> None:
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_state", state)
        object.__setattr__(self, "_before", before_max_seq)
        object.__setattr__(self, "_fired", False)

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __setattr__(self, name, value):
        setattr(self._conn, name, value)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, *exc_info):
        return self._conn.__exit__(*exc_info)

    def execute(self, sql, *args):
        if "MAX(seq)" in sql and not self._fired:
            object.__setattr__(self, "_fired", True)
            self._state["in_transaction"] = self._conn.in_transaction
            self._before()
        return self._conn.execute(sql, *args)


def test_snapshot_never_loses_an_event_between_the_two_reads(tmp_path, monkeypatch):
    db = tmp_path / "jobs.db"
    store = JobStore(db)
    # WAL lets the second connection commit while snapshot's read transaction
    # is still open; in the default journal mode the writer would block.
    with sqlite3.connect(db) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
    job = _job(store)
    store.set_status(job.id, JobStatus.running)
    before = store.latest_seq(job.id)

    state: dict = {}

    def interleaved_write():
        JobStore(db).set_status(job.id, JobStatus.done)

    real_conn = store._conn
    monkeypatch.setattr(
        store, "_conn", lambda: _ConnProxy(real_conn(), state, interleaved_write)
    )

    task, seq = snapshot(store, job.id, "alpha")

    assert state["in_transaction"] is True
    # The snapshot is from before the interleaved write, and the event it
    # produced is still after the returned seq: a stream resuming there
    # delivers it instead of skipping it.
    assert task["status"]["state"] == "TASK_STATE_WORKING"
    assert seq == before
    assert [event.seq for event in store.events_since(job.id, seq)] == [before + 1]


# --- the event stream -------------------------------------------------------

import json

from staffd.a2a.stream import event_stream

_KEEPALIVE = ": keepalive\n\n"
_RESULT_KEYS = ({"task"}, {"statusUpdate"}, {"artifactUpdate"})


def _stream(store: JobStore, job: Job, *, start_seq: int = 0, keepalive_s: float = 0.0):
    # poll_s=0 and an explicit keepalive make the generator deterministic: each
    # next() either returns an event, a keepalive, or StopIteration.
    return event_stream(store, job.id, "alpha", start_seq, poll_s=0, keepalive_s=keepalive_s)


def _parse(chunk: str) -> dict:
    assert chunk.startswith("data: ") and chunk.endswith("\n\n"), chunk
    payload = json.loads(chunk[len("data: "):-2])
    assert payload["jsonrpc"] == "2.0"
    return payload


def _result(chunk: str) -> dict:
    result = _parse(chunk)["result"]
    assert set(result) in _RESULT_KEYS, result
    return result


def test_first_event_is_the_task_snapshot(tmp_path):
    store = _store(tmp_path)
    job = _job(store)
    gen = _stream(store, job)
    try:
        result = _result(next(gen))
    finally:
        gen.close()

    assert result == {"task": snapshot(store, job.id, "alpha")[0]}


def test_event_stream_uses_a_pre_read_snapshot(tmp_path, monkeypatch):
    store = _store(tmp_path)
    job = _job(store)
    task, seq = snapshot(store, job.id, "alpha")

    def _unexpected(*args, **kwargs):
        raise AssertionError("event_stream re-read a snapshot it was given")

    monkeypatch.setattr("staffd.a2a.stream.snapshot", _unexpected)
    gen = event_stream(
        store, job.id, "alpha", seq, pre_read=(task, seq), poll_s=0, keepalive_s=0
    )
    try:
        assert _result(next(gen)) == {"task": task}
    finally:
        gen.close()


def test_status_changes_stream_as_status_updates_and_terminal_closes(tmp_path):
    store = _store(tmp_path)
    job = _job(store)
    gen = _stream(store, job)
    assert "task" in _result(next(gen))

    store.set_status(job.id, JobStatus.running)
    working = _result(next(gen))["statusUpdate"]
    store.set_status(job.id, JobStatus.failed, error="boom")
    failed = _result(next(gen))["statusUpdate"]

    assert working["taskId"] == job.id
    assert working["contextId"] == "ctx-1"
    assert working["status"]["state"] == "TASK_STATE_WORKING"
    assert working["final"] is False
    assert failed["status"]["state"] == "TASK_STATE_FAILED"
    assert failed["final"] is True
    assert working["seq"] < failed["seq"]
    assert next(gen, None) is None


def test_auth_required_keeps_the_stream_open(tmp_path):
    store = _store(tmp_path)
    job = _job(store)
    gen = _stream(store, job)
    next(gen)  # the snapshot

    store.set_status(job.id, JobStatus.running)
    next(gen)  # WORKING
    store.set_status(job.id, JobStatus.awaiting_approval)
    auth = _result(next(gen))["statusUpdate"]
    assert auth["status"]["state"] == "TASK_STATE_AUTH_REQUIRED"
    assert auth["final"] is False

    # Still open while idle: the next thing is a keepalive, not StopIteration.
    assert next(gen) == _KEEPALIVE

    store.set_status(job.id, JobStatus.running)
    resumed = _result(next(gen))["statusUpdate"]
    assert resumed["status"]["state"] == "TASK_STATE_WORKING"

    store.set_status(job.id, JobStatus.done)
    assert _result(next(gen))["statusUpdate"]["final"] is True
    assert next(gen, None) is None


def test_completion_streams_the_result_artifact(tmp_path):
    store = _store(tmp_path)
    job = _job(store)
    result_file = tmp_path / "result.md"
    result_file.write_text("the answer")
    gen = _stream(store, job)
    next(gen)  # the snapshot

    store.set_status(job.id, JobStatus.running)
    next(gen)  # WORKING
    store.set_status(job.id, JobStatus.done, result_path=str(result_file))

    completed = _result(next(gen))["statusUpdate"]
    artifact = _result(next(gen))["artifactUpdate"]

    assert completed["status"]["state"] == "TASK_STATE_COMPLETED"
    assert artifact["artifact"]["parts"][0]["text"] == "the answer"
    assert artifact["lastChunk"] is True
    assert next(gen, None) is None


def test_reconnect_from_the_last_seq_neither_skips_nor_repeats(tmp_path):
    store = _store(tmp_path)
    job = _job(store)

    first = _stream(store, job)
    try:
        assert "task" in _result(next(first))
        store.set_status(job.id, JobStatus.running)
        consumed = _result(next(first))["statusUpdate"]
    finally:
        first.close()  # the client drops the connection

    # An event committed while the client was gone is still waiting for it.
    store.set_status(job.id, JobStatus.awaiting_approval)
    assert consumed["seq"] < store.latest_seq(job.id)

    resumed = _stream(store, job, start_seq=consumed["seq"])
    try:
        assert "task" in _result(next(resumed))  # the fresh snapshot
        replayed = [_result(next(resumed))["statusUpdate"]]
        store.set_status(job.id, JobStatus.running)
        replayed.append(_result(next(resumed))["statusUpdate"])
        store.set_status(job.id, JobStatus.done)
        replayed.append(_result(next(resumed))["statusUpdate"])
    finally:
        resumed.close()

    seqs = [update["seq"] for update in replayed]
    # seq is a global AUTOINCREMENT, so the next event for a task is merely a
    # strictly greater seq - no repeat, and nothing from before the resume.
    assert len(set(seqs)) == len(seqs)
    assert seqs == sorted(seqs)
    assert min(seqs) > consumed["seq"]
    assert [update["status"]["state"] for update in replayed] == [
        "TASK_STATE_AUTH_REQUIRED",
        "TASK_STATE_WORKING",
        "TASK_STATE_COMPLETED",
    ]
    assert replayed[-1]["final"] is True


def test_consuming_and_closing_the_stream_never_changes_the_job(tmp_path):
    store = _store(tmp_path)
    job = _job(store)
    store.set_status(job.id, JobStatus.running)
    state = store.get(job.id)
    seq = store.latest_seq(job.id)

    gen = _stream(store, job)
    next(gen)  # the snapshot
    next(gen)  # the running status update
    for _ in range(3):
        assert next(gen) == _KEEPALIVE
    gen.close()  # a client disconnect

    assert store.get(job.id) == state
    assert store.latest_seq(job.id) == seq


def test_keepalive_is_emitted_while_idle(tmp_path):
    store = _store(tmp_path)
    job = _job(store)
    gen = _stream(store, job)
    next(gen)  # the snapshot

    assert next(gen) == _KEEPALIVE
    gen.close()


def test_streaming_a_foreign_task_is_not_found(tmp_path):
    store = _store(tmp_path)
    job = _job(store, origin="a2a:beta")

    with pytest.raises(A2aError) as exc:
        next(_stream(store, job))

    assert exc.value.code == errors.TASK_NOT_FOUND
