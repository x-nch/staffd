"""A2A streaming: an atomic task snapshot and the SSE event generator.

A stream resumes from a sequence number, so the task and the sequence it
covers must come from the same instant. Reading the job row and its
``MAX(seq)`` as separate statements could interleave with a status change
committed between them: the client would resume after that event and never
see it. Both reads therefore run on one connection inside one read
transaction.

``event_stream`` renders that snapshot as its first SSE event, then tails the
durable ``job_events`` table by ``seq``. Every event is a JSON-RPC response
whose result holds exactly one of ``task`` (the snapshot), ``statusUpdate`` or
``artifactUpdate``. The stream closes after a terminal state and stays open
through ``AUTH_REQUIRED``; it only ever reads the store, so a client
disconnect (closing the generator) never cancels the job.

Provisional: the event shapes are re-validated against the official A2A 1.0
specification while the adapter is built.
"""

import json
import sqlite3
import time
from collections.abc import Iterator

from ..jobs import Job, JobEvent, JobStatus, JobStore
from ..trust import a2a_origin
from .errors import TASK_NOT_FOUND, A2aError
from .mapping import (
    TASK_STATE_CANCELED,
    TASK_STATE_COMPLETED,
    TASK_STATE_FAILED,
    to_task,
)

_TERMINAL_STATES = frozenset(
    {TASK_STATE_COMPLETED, TASK_STATE_FAILED, TASK_STATE_CANCELED}
)

_KEEPALIVE = ": keepalive\n\n"


def snapshot(store: JobStore, job_id: str, client: str) -> tuple[dict, int]:
    """Return ``(task, latest_seq)`` for one client-owned job, read atomically.

    ``latest_seq`` is the highest ``job_events.seq`` of the job at the same
    instant the task was read, so a stream resuming from it still delivers
    every event after it. A missing job, another client's job and a local job
    all raise ``A2aError(TASK_NOT_FOUND)``: the reply never reveals that a task
    exists at another origin.
    """
    conn = store._conn()
    conn.isolation_level = None
    try:
        conn.execute("BEGIN")
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise A2aError(TASK_NOT_FOUND, "Task not found")
        job: Job = store._row(row)
        if job.origin != a2a_origin(client):
            raise A2aError(TASK_NOT_FOUND, "Task not found")
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM job_events WHERE job_id = ?", (job_id,)
        ).fetchone()[0]
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass  # never mask the original failure
        raise
    finally:
        conn.close()
    return to_task(job), seq


def _response(result: dict) -> str:
    """One SSE event carrying a JSON-RPC response with the given result."""
    return f"data: {json.dumps({'jsonrpc': '2.0', 'id': None, 'result': result})}\n\n"


def _event_job(base: Job, event: JobEvent) -> Job:
    """The job as it was when ``event`` was written.

    The event payload is the authoritative state for that transition: the
    current job row may already be several events ahead when a batch is
    drained.
    """
    payload = json.loads(event.payload)
    return base.model_copy(
        update={
            "status": JobStatus(payload.get("status", base.status)),
            "draft_slug": payload.get("draft_slug"),
            "error": payload.get("error"),
            "updated_at": event.created_at,
        }
    )


def _status_update(job: Job, seq: int) -> dict:
    task = to_task(job)
    state = task["status"]["state"]
    return {
        "taskId": task["id"],
        "contextId": task["contextId"],
        "seq": seq,
        "final": state in _TERMINAL_STATES,
        "status": task["status"],
    }


def event_stream(
    store: JobStore,
    job_id: str,
    client: str,
    start_seq: int,
    *,
    pre_read: tuple[dict, int] | None = None,
    poll_s: float = 0.5,
    keepalive_s: float = 15.0,
) -> Iterator[str]:
    """Yield the task snapshot, then each job event, as SSE ``data:`` lines.

    Tails ``events_since(job_id, after_seq)`` from ``start_seq`` (exclusive),
    advancing ``after_seq`` past every delivered event, so a reconnect with the
    last seen seq neither skips nor repeats an event. ``pre_read`` is a
    ``(task, latest_seq)`` snapshot the caller already took (``SubscribeToTask``
    reads one to scope the task): when given it replaces the snapshot read here,
    and ``start_seq`` should be its seq. A ``: keepalive`` comment is yielded
    when nothing happened for ``keepalive_s``. The stream ends after a terminal
    state (COMPLETED / FAILED / CANCELED); ``AUTH_REQUIRED`` keeps it open.
    Nothing here writes to the store, so a disconnect never cancels.
    """
    task = pre_read[0] if pre_read is not None else snapshot(store, job_id, client)[0]
    yield _response({"task": task})
    if task["status"]["state"] in _TERMINAL_STATES:
        return

    base = store.get(job_id)
    if base is None:
        raise A2aError(TASK_NOT_FOUND, "Task not found")

    after_seq = start_seq
    last_activity = time.monotonic()
    while True:
        events = store.events_since(job_id, after_seq)
        for event in events:
            after_seq = event.seq
            if event.kind != "status":
                continue  # skipped here; stays durable for a later reader
            job = _event_job(base, event)
            update = _status_update(job, event.seq)
            yield _response({"statusUpdate": update})
            if update["final"]:
                if update["status"]["state"] == TASK_STATE_COMPLETED:
                    current = store.get(job_id)
                    if current is not None:
                        for artifact in to_task(current).get("artifacts", []):
                            yield _response(
                                {
                                    "artifactUpdate": {
                                        "taskId": update["taskId"],
                                        "contextId": update["contextId"],
                                        "seq": event.seq,
                                        "lastChunk": True,
                                        "artifact": artifact,
                                    }
                                }
                            )
                return
        if events:
            last_activity = time.monotonic()
        elif time.monotonic() - last_activity >= keepalive_s:
            yield _KEEPALIVE
            last_activity = time.monotonic()
        time.sleep(poll_s)
