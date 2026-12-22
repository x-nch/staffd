# staffd A2A Phase 2 - Streaming Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** SSE streaming for A2A: `SendStreamingMessage` and `SubscribeToTask`, backed by a durable `job_events` table so a reconnect loses no state.

**Architecture:** `JobStore.set_status` writes an event row in the same transaction as the status change. `a2a/stream.py` renders a task snapshot then tails the table by `seq`. `rpc.py` dispatches the two streaming methods; `api.py` exposes them over `StreamingResponse` (SSE).

**Tech Stack:** Python 3.13, SQLite, FastAPI `StreamingResponse`, pytest.

**Spec:** `docs/superpowers/plans/2026-12-21-staffd-a2a-adoption.md` (Phase 2) + A2A 1.0 (provisional names)

## Global Constraints

- Work in the worktree `~/xnchSystems/staffd/.worktrees/a2a-adapter`; no git commits (AGENTS.md).
- No new dependencies. Tests: `PYTHONPATH="$PWD/src" /Users/xnch/xnchSystems/staffd/.venv/bin/python -m pytest -q`.
- A client disconnect never cancels the job. The stream stays open during AUTH_REQUIRED and closes on a terminal state.
- Every event is written in the same transaction as the state change it describes (no lost events).
- The A2A token gates the streaming routes too; tasks are client-scoped exactly like Phase 1.
- The 484-test suite stays green.

---

### Task 1: job_events table + event on every transition

**Files:** Modify `src/staffd/jobs.py`; Test `tests/test_jobs.py`

**Interfaces:**

```python
class JobEvent(BaseModel):
    seq: int
    job_id: str
    kind: str      # "status"
    payload: str   # JSON: {"status": ..., "draft_slug": ..., "error": ...}
    created_at: str

# JobStore
def events_since(self, job_id: str, after_seq: int = 0, limit: int = 200) -> list[JobEvent]: ...
def latest_seq(self, job_id: str) -> int: ...
```

`_init` creates `job_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, kind TEXT, payload TEXT, created_at TEXT)` with an index on `(job_id, seq)`. `set_status` inserts the event inside the same connection/transaction as the UPDATE (after the guarded update succeeds).

- [ ] Step 1: failing tests - set_status emits exactly one event per successful transition (not for illegal ones); events_since filters by job and seq; latest_seq.
- [ ] Steps 2-4: red -> implement -> green; full suite.

---

### Task 2: Snapshot read (task + latest seq atomically)

**Files:** Create `src/staffd/a2a/stream.py`; Test `tests/test_a2a_stream.py`

**Interfaces:**

```python
def snapshot(store: JobStore, job_id: str, client: str) -> tuple[dict, int]:
    """Return (task_json, latest_seq) read in one transaction, client-scoped."""
```

Uses one connection: `SELECT` the job row and `MAX(seq)` from job_events in the same transaction. Foreign/missing job raises `A2aError(TASK_NOT_FOUND)`.

- [ ] Step 1: failing tests - snapshot returns the task and the max seq; a job created later has a higher seq; foreign client -> -32001.
- [ ] Steps 2-4.

---

### Task 3: SSE event generator

**Files:** Modify `src/staffd/a2a/stream.py`; Test `tests/test_a2a_stream.py`

**Interfaces:**

```python
def event_stream(store: JobStore, job_id: str, client: str, start_seq: int,
                 *, poll_s: float = 0.5, keepalive_s: float = 15.0) -> Iterator[str]:
```

Yields `data: <json-rpc response json>\n\n` lines: each result holds exactly one of `task` / `statusUpdate` / `artifactUpdate`. First yield is the snapshot task. Then tails `events_since(job_id, after_seq)`, advancing `after_seq`. Yields `: keepalive\n\n` between events. Stops after a terminal state event (COMPLETED/FAILED/CANCELED); AUTH_REQUIRED keeps the stream open. Never cancels the job (no store mutation anywhere in the generator).

- [ ] Step 1: failing tests - first event is the task snapshot; a status change appears as a statusUpdate with increasing seq; terminal closes; AUTH_REQUIRED does not close; a generator consumed to exhaustion never changed the job status (assert store state unchanged); keepalive emitted when idle (clock injected or keepalive_s=0).
- [ ] Steps 2-4.

---

### Task 4: Streaming methods + route

**Files:** Modify `src/staffd/a2a/rpc.py`, `src/staffd/api.py`, `src/staffd/a2a/card.py`; Test `tests/test_a2a_stream_route.py`

- `SendStreamingMessage`: same creation rules as SendMessage (reuse the creation helper), then stream from seq 0.
- `SubscribeToTask`: params.id must be an owned task; terminal task -> `UNSUPPORTED_OPERATION` (-32004).
- Route: `POST /a2a/stream` (SSE) behind `require_a2a_token`; `media_type="text/event-stream"`, `Cache-Control: no-store`.
- Card: `capabilities.streaming` becomes true (config-driven: `A2aConfig.streaming: bool = True`).
- [ ] Step 1: failing tests - stream route returns text/event-stream with the snapshot first; subscribing to a terminal task -> -32004; subscribe to a foreign task -> -32001; disconnect does not cancel (close the response iterator early, job still running).
- [ ] Steps 2-4: full suite.

---

### Task 5: Docs + reconnect test

**Files:** Modify `README.md`; Test `tests/test_a2a_stream.py`

- [ ] Step 1: reconnect test - consume 2 events, drop the generator, re-open with `start_seq = last seq`, assert the next events continue with no gap and no duplicate.
- [ ] Step 2: README streaming section: endpoint, event shapes, reconnect with last seq, keepalive, terminal semantics, disconnect-never-cancels.
- [ ] Step 3: full suite green.
