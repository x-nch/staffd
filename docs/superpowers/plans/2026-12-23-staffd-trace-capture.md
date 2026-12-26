# staffd trace capture + export Implementation Plan (Milestone A)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Capture every model turn staffd makes into the existing SQLite store and export it as JSONL for xnch-train.

**Architecture:** A new `src/staffd/traces.py` module owns a `turns` table in the same `state/jobs.db` SQLite file as jobs, a `ContextVar` carrying the current job id (mirroring `trust.py`), and a thin record API. `models.invoke_with_resilience` / `stream_with_resilience` are the single choke points every model call flows through, so the hook lives there; `worker._invoke` and the sync `/run` path install the job context. An argparse CLI (`python -m staffd.traces export|prune`) reads the DB directly.

**Tech Stack:** Python 3.13, sqlite3, contextvars, argparse, pytest (asyncio_mode auto). No new dependencies.

**Spec:** `~/xnchSystems/docs/superpowers/specs/2026-12-23-staffd-finetune-pipeline-design.md` (Section A)

## Global Constraints

- No new dependencies; stdlib-first (repo rule).
- Do not commit or push unless explicitly asked.
- The full suite (`pytest` from `~/xnchSystems/staffd`) must stay green: 300+ existing tests.
- Trace capture must never break a model call: every trace write is best-effort (exceptions swallowed and logged).
- Never log or print bearer tokens or secrets.
- Raw traces stay on local disk; scrubbing happens later in xnch-train.
- Follow repo style: annotated signatures, lowercase generics, no comments unless they explain non-obvious constraints.

---

### Task 1: TraceStore core - schema, record_turn, iter_turns, count

**Files:**
- Create: `src/staffd/traces.py`
- Test: `tests/test_traces.py`

**Interfaces:**
- Consumes: nothing (stdlib only).
- Produces: `TraceStore(db_path: Path)` with `record_turn(job_id: str, *, role: str | None, model: str | None, provider: str | None, messages: list[dict], completion: str, prompt_tokens: int | None = None, completion_tokens: int | None = None, latency_ms: int | None = None) -> int`, `iter_turns(*, since: str | None = None, until: str | None = None, role: str | None = None) -> Iterator[sqlite3.Row]`, `count() -> int`. Rows have columns `seq, job_id, turn, role, model, provider, messages, completion, tool_calls, prompt_tokens, completion_tokens, latency_ms, created_at`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_traces.py
"""Trace capture: per-turn model I/O stored in SQLite."""

import json

from staffd import traces


def _store(tmp_path):
    return traces.TraceStore(tmp_path / "jobs.db")


def _turn(store, job_id="job-1", **overrides):
    kwargs = dict(
        role="researcher",
        model="ornith",
        provider="llm-stack",
        messages=[{"role": "user", "content": "hi"}],
        completion="hello",
    )
    kwargs.update(overrides)
    return store.record_turn(job_id, **kwargs)


def test_record_turn_roundtrip(tmp_path):
    store = _store(tmp_path)
    seq = _turn(store)
    assert seq >= 1
    rows = list(store.iter_turns())
    assert len(rows) == 1
    row = rows[0]
    assert row["job_id"] == "job-1"
    assert row["turn"] == 1
    assert row["role"] == "researcher"
    assert row["model"] == "ornith"
    assert row["provider"] == "llm-stack"
    assert json.loads(row["messages"]) == [{"role": "user", "content": "hi"}]
    assert row["completion"] == "hello"
    assert row["tool_calls"] is None


def test_turn_counter_is_per_job(tmp_path):
    store = _store(tmp_path)
    _turn(store, job_id="a")
    _turn(store, job_id="a")
    _turn(store, job_id="b")
    turns = {(r["job_id"], r["turn"]) for r in store.iter_turns()}
    assert turns == {("a", 1), ("a", 2), ("b", 1)}


def test_iter_turns_filters(tmp_path):
    store = _store(tmp_path)
    _turn(store, job_id="a", role="researcher")
    _turn(store, job_id="b", role="drafter")
    assert [r["job_id"] for r in store.iter_turns(role="drafter")] == ["b"]
    future = "2999-01-01T00:00:00Z"
    assert list(store.iter_turns(since=future)) == []
    assert store.count() == 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_traces.py -v`
Expected: FAIL - `ModuleNotFoundError: No module named 'staffd.traces'`

- [ ] **Step 3: Write the minimal implementation**

```python
# src/staffd/traces.py
"""Per-turn model I/O capture, stored in the jobs SQLite DB."""

import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS turns ("
    "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
    "job_id TEXT NOT NULL, turn INTEGER NOT NULL, "
    "role TEXT, model TEXT, provider TEXT, "
    "messages TEXT, completion TEXT, tool_calls TEXT, "
    "prompt_tokens INTEGER, completion_tokens INTEGER, "
    "latency_ms INTEGER, created_at TEXT)"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class TraceStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(_SCHEMA)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_job ON turns (job_id, turn)")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def record_turn(
        self,
        job_id: str,
        *,
        role: str | None,
        model: str | None,
        provider: str | None,
        messages: list[dict],
        completion: str,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        latency_ms: int | None = None,
    ) -> int:
        with self._conn() as conn:
            turn = conn.execute(
                "SELECT COALESCE(MAX(turn), 0) + 1 FROM turns WHERE job_id = ?", (job_id,)
            ).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO turns (job_id, turn, role, model, provider, messages, "
                "completion, tool_calls, prompt_tokens, completion_tokens, latency_ms, "
                "created_at) VALUES (?,?,?,?,?,?,?,NULL,?,?,?,?)",
                (
                    job_id, turn, role, model, provider, json.dumps(messages), completion,
                    prompt_tokens, completion_tokens, latency_ms, _now(),
                ),
            )
            return cur.lastrowid

    def iter_turns(
        self,
        *,
        since: str | None = None,
        until: str | None = None,
        role: str | None = None,
    ) -> Iterator[sqlite3.Row]:
        sql = "SELECT * FROM turns"
        where: list[str] = []
        args: list[str] = []
        if since:
            where.append("created_at >= ?")
            args.append(since)
        if until:
            where.append("created_at <= ?")
            args.append(until)
        if role:
            where.append("role = ?")
            args.append(role)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY seq"
        with self._conn() as conn:
            yield from conn.execute(sql, args).fetchall()

    def count(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_traces.py -v`
Expected: PASS (3 tests)

---

### Task 2: Tool-call attachment + prune

**Files:**
- Modify: `src/staffd/traces.py`
- Test: `tests/test_traces.py`

**Interfaces:**
- Consumes: `TraceStore` from Task 1.
- Produces: `TraceStore.record_tool_call(job_id: str, name: str, args: dict) -> bool` (attaches to the latest turn of the job; False when the job has no turn yet), `TraceStore.prune(older_than_days: int) -> int` (rows deleted).

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_traces.py
import sqlite3


def test_record_tool_call_attaches_to_latest_turn(tmp_path):
    store = _store(tmp_path)
    _turn(store, job_id="j")
    _turn(store, job_id="j")
    assert store.record_tool_call("j", "web_search", {"query": "x"}) is True
    rows = list(store.iter_turns())
    assert rows[0]["tool_calls"] is None
    assert json.loads(rows[1]["tool_calls"]) == [{"tool": "web_search", "args": {"query": "x"}}]


def test_record_tool_call_without_turn_returns_false(tmp_path):
    store = _store(tmp_path)
    assert store.record_tool_call("nope", "web_search", {}) is False


def test_prune_removes_only_old_turns(tmp_path):
    store = _store(tmp_path)
    _turn(store, job_id="old")
    _turn(store, job_id="new")
    with sqlite3.connect(tmp_path / "jobs.db") as conn:
        conn.execute("UPDATE turns SET created_at = '2000-01-01T00:00:00Z' WHERE job_id = 'old'")
    assert store.prune(30) == 1
    assert [r["job_id"] for r in store.iter_turns()] == ["new"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_traces.py -v -k "tool_call or prune"`
Expected: FAIL - `AttributeError: 'TraceStore' object has no attribute 'record_tool_call'`

- [ ] **Step 3: Implement**

```python
# add to TraceStore in src/staffd/traces.py
    def record_tool_call(self, job_id: str, name: str, args: dict) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT seq, tool_calls FROM turns WHERE job_id = ? ORDER BY seq DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            if row is None:
                return False
            calls = json.loads(row["tool_calls"] or "[]")
            calls.append({"tool": name, "args": args})
            conn.execute(
                "UPDATE turns SET tool_calls = ? WHERE seq = ?", (json.dumps(calls), row["seq"])
            )
            return True

    def prune(self, older_than_days: int) -> int:
        cutoff = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() - older_than_days * 86400, tz=timezone.utc
        ).isoformat(timespec="seconds").replace("+00:00", "Z")
        with self._conn() as conn:
            return conn.execute("DELETE FROM turns WHERE created_at < ?", (cutoff,)).rowcount
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_traces.py -v`
Expected: PASS (6 tests)

---

### Task 3: Trace context - configure, set_job/reset_job, trace_job, record helpers

**Files:**
- Modify: `src/staffd/traces.py`
- Modify: `tests/conftest.py`
- Test: `tests/test_traces.py`

**Interfaces:**
- Consumes: `TraceStore` from Tasks 1-2.
- Produces (module level): `configure(db_path: Path | None) -> None` (installs the process-wide store; None clears it, for tests), `store() -> TraceStore | None`, `set_job(job_id: str) -> Token`, `reset_job(token: Token) -> None`, `current_job() -> str | None`, `trace_job(job_id: str)` context manager, `record_turn(**kwargs) -> int | None` (no-op when unconfigured or no job context; swallows and logs write errors), `record_tool_call(name: str, args: dict) -> bool`.

- [ ] **Step 1: Write the failing tests**

```python
# append to tests/test_traces.py
import logging


def test_record_turn_noop_without_context(tmp_path):
    traces.configure(tmp_path / "jobs.db")
    assert traces.record_turn(role="r", model="m", provider=None, messages=[], completion="x") is None
    assert traces.store().count() == 0


def test_trace_job_sets_and_restores(tmp_path):
    traces.configure(tmp_path / "jobs.db")
    assert traces.current_job() is None
    with traces.trace_job("job-7"):
        assert traces.current_job() == "job-7"
        seq = traces.record_turn(role="r", model="m", provider=None, messages=[], completion="x")
        assert seq is not None
    assert traces.current_job() is None


def test_nested_trace_job_restores_outer(tmp_path):
    traces.configure(tmp_path / "jobs.db")
    with traces.trace_job("outer"):
        with traces.trace_job("inner"):
            assert traces.current_job() == "inner"
        assert traces.current_job() == "outer"


def test_record_turn_swallows_store_errors(tmp_path, caplog):
    traces.configure(tmp_path / "jobs.db")
    with traces.trace_job("job-8"):
        traces.store().db_path.unlink()  # simulate an unwritable/lost DB
        with caplog.at_level(logging.WARNING, logger="staffd.traces"):
            assert traces.record_turn(role="r", model="m", provider=None, messages=[], completion="x") is None
    assert any("trace_write_failed" in r.message for r in caplog.records)
```

Also add the isolation fixture to `tests/conftest.py`:

```python
@pytest.fixture(autouse=True)
def _trace_store(tmp_path):
    """Give every test a private trace store; never the real state/jobs.db."""
    from staffd import traces

    traces.configure(tmp_path / "traces.db")
    yield
    traces.configure(None)
```

Note: the "swallows" test unlinks the DB file; `TraceStore._conn()` will recreate an empty `jobs.db` on next open, so the INSERT then fails with "no such table: turns" - exactly the error we want swallowed.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_traces.py -v -k "context or trace_job or nested or swallows"`
Expected: FAIL - `AttributeError: module 'staffd.traces' has no attribute 'configure'`

- [ ] **Step 3: Implement**

```python
# add to src/staffd/traces.py (imports: logging, from contextlib import contextmanager,
# from contextvars import ContextVar, Token)

logger = logging.getLogger("staffd.traces")

_store: TraceStore | None = None
_current_job: ContextVar[str | None] = ContextVar("staffd_trace_job", default=None)


def configure(db_path: Path | None) -> None:
    global _store
    _store = TraceStore(db_path) if db_path is not None else None


def store() -> TraceStore | None:
    return _store


def set_job(job_id: str) -> Token:
    return _current_job.set(job_id)


def reset_job(token: Token) -> None:
    _current_job.reset(token)


def current_job() -> str | None:
    return _current_job.get()


@contextmanager
def trace_job(job_id: str):
    token = set_job(job_id)
    try:
        yield
    finally:
        reset_job(token)


def record_turn(**kwargs) -> int | None:
    job_id = _current_job.get()
    if _store is None or job_id is None:
        return None
    try:
        return _store.record_turn(job_id, **kwargs)
    except Exception as exc:  # tracing must never break a model call
        logger.warning("trace_write_failed", extra={"error": str(exc)})
        return None


def record_tool_call(name: str, args: dict) -> bool:
    job_id = _current_job.get()
    if _store is None or job_id is None:
        return False
    try:
        return _store.record_tool_call(job_id, name, args)
    except Exception as exc:
        logger.warning("trace_write_failed", extra={"error": str(exc)})
        return False
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_traces.py -v`
Expected: PASS (10 tests). Also run the full suite to confirm the conftest fixture changes nothing: `.venv/bin/pytest -q`

---

### Task 4: Hook model calls in models.py

**Files:**
- Modify: `src/staffd/models.py:161-275` (`stream_with_resilience`, `invoke_with_resilience`)
- Test: `tests/test_models_trace.py`

**Interfaces:**
- Consumes: `traces.record_turn(role=, model=, provider=, messages=, completion=, prompt_tokens=, completion_tokens=, latency_ms=)` from Task 3.
- Produces: every successful call through `invoke_with_resilience` / `stream_with_resilience` writes exactly one turn when a job context is active; no behavior change otherwise.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_models_trace.py
"""Model calls are recorded as trace turns."""

from langchain_core.messages import AIMessage, HumanMessage

from staffd import traces
from staffd.config import ModelSpec, ModelsConfig, Provider
from staffd.models import invoke_with_resilience, stream_with_resilience


class _EchoModel:
    model_name = "echo-1"

    def invoke(self, messages):
        return AIMessage(content="echo")

    def with_retry(self, **_kwargs):
        return self

    def stream(self, messages):
        yield AIMessage(content="ec")
        yield AIMessage(content="ho")


def _cfg():
    return ModelsConfig(
        default_role="researcher",
        roles={
            "researcher": ModelSpec(
                provider=Provider.llm_stack, model="m1", base_url="http://x"
            )
        },
    )


def test_invoke_records_turn(tmp_path):
    with traces.trace_job("job-1"):
        invoke_with_resilience(
            "researcher", _cfg(), [HumanMessage("hi")], model=_EchoModel()
        )
    rows = list(traces.store().iter_turns())
    assert len(rows) == 1
    assert rows[0]["job_id"] == "job-1"
    assert rows[0]["role"] == "researcher"
    assert rows[0]["model"] == "echo-1"
    assert rows[0]["completion"] == "echo"
    assert "hi" in rows[0]["messages"]


def test_invoke_without_job_records_nothing():
    invoke_with_resilience(
        "researcher", _cfg(), [HumanMessage("hi")], model=_EchoModel()
    )
    assert traces.store().count() == 0


def test_stream_records_one_turn(mock_http):
    """stream_with_resilience builds LlmStackChatModel from config; fake its SSE body."""

    def handler(request):
        body = (
            'data: {"choices": [{"delta": {"content": "ec"}}]}\n\n'
            'data: {"choices": [{"delta": {"content": "ho"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=body)

    mock_http(handler)
    with traces.trace_job("job-2"):
        chunks = list(stream_with_resilience("researcher", _cfg(), [HumanMessage("hi")]))
    assert "".join(c.content for c in chunks) == "echo"
    rows = list(traces.store().iter_turns())
    assert len(rows) == 1
    assert rows[0]["completion"] == "echo"
```

(`mock_http` is the existing conftest fixture that patches `staffd.models.httpx.Client`; `import httpx` at the top of the test file.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_models_trace.py -v`
Expected: FAIL - `assert 0 == 1` (no rows recorded)

- [ ] **Step 3: Implement**

```python
# models.py - module import
from . import metrics, traces

# models.py - helpers after _normalize
def _trace_messages(messages: list[BaseMessage]) -> list[dict[str, str]]:
    return [{"role": _role(m), "content": m.content if isinstance(m.content, str) else str(m.content)} for m in messages]


def _trace_usage(reply: BaseMessage) -> dict[str, int | None]:
    usage = getattr(reply, "usage_metadata", None) or {}
    return {
        "prompt_tokens": usage.get("input_tokens"),
        "completion_tokens": usage.get("output_tokens"),
    }


# stream_with_resilience: record when the stream completes
def stream_with_resilience(
    role: str, cfg: ModelsConfig, messages: list[BaseMessage]
) -> Iterator[AIMessageChunk]:
    """Stream one model call. No retry: partial output cannot be replayed."""
    model = build_chat_model(role, cfg)
    started = time.monotonic()
    parts: list[str] = []
    for chunk in model.stream(messages):
        parts.append(chunk.content if isinstance(chunk.content, str) else str(chunk.content))
        yield chunk
    spec = cfg.roles[role]
    traces.record_turn(
        role=role,
        model=spec.model,
        provider=spec.provider.value,
        messages=_trace_messages(messages),
        completion="".join(parts),
        latency_ms=int((time.monotonic() - started) * 1000),
    )


# invoke_with_resilience: the `model is not None` branch becomes
    if model is not None:
        started = time.monotonic()
        try:
            reply = _invoke_with_retry(model, messages)
        except Exception as exc:
            fallback = _fallback_role(role, cfg)
            if fallback is None:
                raise ModelUnavailable(
                    f"model backend unavailable for role {role!r}"
                ) from exc
            logger.warning(
                "model_fallback",
                extra={"role": role, "fallback": fallback, "error": str(exc)},
            )
            try:
                reply = _invoke_with_retry(
                    build_chat_model(fallback, cfg, env=env), messages
                )
            except Exception as fallback_exc:
                raise ModelUnavailable(
                    f"model backends unavailable for role {role!r}"
                ) from fallback_exc
        traces.record_turn(
            role=role,
            model=getattr(model, "model_name", None) or type(model).__name__,
            provider=None,
            messages=_trace_messages(messages),
            completion=reply.content if isinstance(reply.content, str) else str(reply.content),
            latency_ms=int((time.monotonic() - started) * 1000),
            **_trace_usage(reply),
        )
        return reply

# invoke_with_resilience: the chain loop gains timing and the record call
    for spec in chain:
        key = router.key(spec)
        started = time.monotonic()
        try:
            reply = _invoke_with_retry(build_model_for_spec(spec, env), messages)
        except ConfigError:
            raise
        except Exception as exc:
            router.breaker.record_failure(key)
            metrics.MODEL_FAILURES.inc(endpoint=key)
            last = exc
            logger.warning(
                "model_fallback",
                extra={"role": role, "endpoint": key, "error": str(exc)},
            )
            continue
        traces.record_turn(
            role=role,
            model=spec.model,
            provider=spec.provider.value,
            messages=_trace_messages(messages),
            completion=reply.content if isinstance(reply.content, str) else str(reply.content),
            latency_ms=int((time.monotonic() - started) * 1000),
            **_trace_usage(reply),
        )
        router.breaker.record_success(key)
        return reply
```

(The only changes to existing control flow: `started = time.monotonic()` before each model call, `reply =` bindings in the fallback branch so the success path can record it, and the two `traces.record_turn` calls before each `return`.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_models_trace.py -v && .venv/bin/pytest -q`
Expected: PASS (3 new tests), full suite green

---

### Task 5: Record tool calls in the tool loop

**Files:**
- Modify: `src/staffd/staff/tool_loop.py:140-148`
- Test: `tests/test_tool_loop_trace.py`

**Interfaces:**
- Consumes: `traces.record_tool_call(name: str, args: dict) -> bool` from Task 3.
- Produces: every validated tool invocation (including ones that raise ApprovalRequired / PermissionDenied / tool error) attaches `{"tool", "args"}` to the latest turn of the current job.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_tool_loop_trace.py
"""Tool executions are attached to the latest trace turn."""

import json

from langchain_core.messages import AIMessage, HumanMessage

from staffd import traces
from staffd.staff.tool_loop import run_tool_loop


class _EchoTool:
    name = "echo"
    description = ""

    def invoke(self, args):
        return f"ok:{args['x']}"


def test_tool_call_attached_to_latest_turn():
    with traces.trace_job("job-1"):
        traces.record_turn(role="researcher", model="m", provider=None, messages=[], completion="")
        replies = iter(
            [
                AIMessage(content='{"tool": "echo", "args": {"x": 1}}'),
                AIMessage(content="done"),
            ]
        )
        out = run_tool_loop(
            lambda messages: next(replies),
            "system",
            [HumanMessage("go")],
            {"echo": _EchoTool()},
            lambda name, args: None,
        )
    assert out["result"] == "done"
    row = list(traces.store().iter_turns())[0]
    assert json.loads(row["tool_calls"]) == [{"tool": "echo", "args": {"x": 1}}]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_tool_loop_trace.py -v`
Expected: FAIL - `assert json.loads(None) ...` / TypeError (tool_calls is None)

- [ ] **Step 3: Implement**

```python
# tool_loop.py - import
from .. import traces

# tool_loop.py - after `ensure_active()` and before the try/invoke block
        ensure_active()
        tool_ran = True
        traces.record_tool_call(name, args)
        try:
            observation = tools[name].invoke(args)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_tool_loop_trace.py -v && .venv/bin/pytest -q`
Expected: PASS, full suite green

---

### Task 6: Wire the job context in worker and sync /run

**Files:**
- Modify: `src/staffd/worker.py:243-258` (`_invoke`)
- Modify: `src/staffd/api.py:281` (configure) and `api.py:694-698` (sync run branch)
- Test: `tests/test_worker_trace.py`

**Interfaces:**
- Consumes: `traces.configure(db_path)`, `traces.trace_job(job_id)` from Task 3.
- Produces: background jobs record under their real `job.id`; sync `/run` calls record under `api-<thread_id>`; every other path keeps working with no context (no-op).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_worker_trace.py
"""Worker graph runs carry the job id into the trace context."""

from pathlib import Path

from staffd import traces
from staffd.jobs import JobStore
from staffd.worker import WorkerPool


class _FakeGraph:
    def __init__(self):
        self.seen = []

    def invoke(self, state, config=None):
        self.seen.append(traces.current_job())
        return {"result": "ok"}


def test_worker_invoke_sets_trace_job(tmp_path: Path):
    store = JobStore(tmp_path / "jobs.db")
    job = store.create("thread-1", "researcher", "hi")
    graph = _FakeGraph()
    pool = WorkerPool(store, graph, tmp_path, lambda thread: {"configurable": {}})
    out = pool._invoke(job)
    assert out == {"result": "ok"}
    assert graph.seen == [job.id]
    assert traces.current_job() is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_worker_trace.py -v`
Expected: FAIL - `assert [None] == ['<job id>']`

- [ ] **Step 3: Implement**

```python
# worker.py - import
from . import metrics, traces, trust

# worker.py - inside _invoke, alongside the trust token setup
        token = trust.set_cancel_check(lambda: self._is_cancelled_now(job.id))
        trace_token = traces.set_job(job.id)
        try:
            return self.graph.invoke(state, config=config)
        finally:
            traces.reset_job(trace_token)
            trust.reset_cancel_check(token)
            trust.set_origin(previous)

# api.py - import traces alongside trust; configure next to the JobStore (line 281)
    store = JobStore(cfg.staff["ops"].workspace / "state/jobs.db")
    traces.configure(cfg.staff["ops"].workspace / "state/jobs.db")

# api.py - sync run branch (line 694)
        if req.mode == "sync":
            with traces.trace_job(f"api-{req.thread_id}"):
                out = _invoke_as(
                    req.origin,
                    lambda: graph.invoke(_entry_state(req), config=_cfg(req.thread_id)),
                )
            response = _shape(req.thread_id, out)
            return JSONResponse(status_code=200, content=response)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_worker_trace.py -v && .venv/bin/pytest -q`
Expected: PASS, full suite green

- [ ] **Step 5: Manual smoke (service is running)**

```bash
set -a; source ~/.xnch/config/env/secrets.env; set +a
curl -s -X POST http://127.0.0.1:4700/run -H "Authorization: Bearer $STAFFD_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"thread_id":"trace-smoke","message":"say hi","mode":"sync"}'
sqlite3 ~/.xnch/chief-of-staff/state/jobs.db "SELECT job_id, turn, role, model FROM turns ORDER BY seq DESC LIMIT 3;"
```
Expected: rows with `job_id = 'api-trace-smoke'`. (Restart staffd first: `launchctl kickstart -k gui/$(id -u)/com.xnch.staffd`.) If the workspace path differs, read it from `config/staff.yaml`.

---

### Task 7: Export/prune CLI, retention config, docs

**Files:**
- Modify: `src/staffd/traces.py` (CLI `main` + `__main__` guard)
- Modify: `src/staffd/config.py:76-83` (`ServiceConfig`)
- Modify: `README.md`
- Test: `tests/test_traces_cli.py`

**Interfaces:**
- Consumes: `TraceStore`, `iter_turns`, `prune`.
- Produces: `traces.main(argv: list[str] | None = None) -> int` with `export --db PATH --out PATH [--since] [--until] [--role]` and `prune --db PATH [--days N]`; `ServiceConfig.trace_retention_days: int = 30`. Export lines: `{"seq", "job_id", "turn", "role", "model", "provider", "messages", "completion", "tool_calls", "prompt_tokens", "completion_tokens", "latency_ms", "created_at", "job": {...} | null}` - `messages`/`tool_calls` parsed back to JSON values, `job` filled from the `jobs` table when it exists (`status`, `agent`, `delivered`, `result_path`, `draft_slug`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_traces_cli.py
"""Export and prune CLI over the trace store."""

import json

from staffd import traces
from staffd.config import ServiceConfig
from staffd.jobs import JobStore


def _seed(tmp_path):
    db = tmp_path / "jobs.db"
    job = JobStore(db).create("t1", "researcher", "hi")
    store = traces.TraceStore(db)
    store.record_turn(
        job.id, role="researcher", model="m", provider="llm-stack",
        messages=[{"role": "user", "content": "hi"}], completion="yo",
    )
    return db, job


def test_export_writes_jsonl_with_job_outcome(tmp_path):
    db, job = _seed(tmp_path)
    out = tmp_path / "out.jsonl"
    assert traces.main(["export", "--db", str(db), "--out", str(out)]) == 0
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert len(lines) == 1
    line = lines[0]
    assert line["job_id"] == job.id
    assert line["completion"] == "yo"
    assert line["messages"] == [{"role": "user", "content": "hi"}]
    assert line["job"]["status"] == "queued"
    assert line["job"]["agent"] == "researcher"


def test_export_without_jobs_table_still_works(tmp_path):
    db = tmp_path / "only-turns.db"
    traces.TraceStore(db).record_turn(
        "solo", role="r", model="m", provider=None, messages=[], completion="x"
    )
    out = tmp_path / "out.jsonl"
    assert traces.main(["export", "--db", str(db), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["job"] is None


def test_prune_cli(tmp_path):
    db, _ = _seed(tmp_path)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE turns SET created_at = '2000-01-01T00:00:00Z'")
    assert traces.main(["prune", "--db", str(db), "--days", "0"]) == 0
    assert traces.TraceStore(db).count() == 0


def test_retention_config_default():
    assert ServiceConfig().trace_retention_days == 30
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/test_traces_cli.py -v`
Expected: FAIL - `AttributeError: module 'staffd.traces' has no attribute 'main'` and `ValidationError` for `trace_retention_days`... (the config one passes as an AttributeError instead - both red)

- [ ] **Step 3: Implement**

```python
# config.py - ServiceConfig addition
class ServiceConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 4700
    token_env: str = "STAFFD_API_TOKEN"
    a2a_token_env: str = "STAFFD_A2A_TOKEN"
    allow_unauthenticated: bool = False
    cors_origins: list[str] = Field(default_factory=list)
    trace_retention_days: int = 30

# traces.py - CLI (imports: argparse, sys)

def _jobs_columns(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='jobs'"
    ).fetchone()
    return row is not None


def _export(db: Path, out: Path, since: str | None, until: str | None, role: str | None) -> int:
    store = TraceStore(db)
    lines: list[str] = []
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        has_jobs = _jobs_columns(conn)
        for row in store.iter_turns(since=since, until=until, role=role):
            job = None
            if has_jobs:
                j = conn.execute(
                    "SELECT status, agent, delivered, result_path, draft_slug FROM jobs WHERE id = ?",
                    (row["job_id"],),
                ).fetchone()
                job = dict(j) if j else None
            line = dict(row)
            line["messages"] = json.loads(line["messages"] or "[]")
            line["tool_calls"] = json.loads(line["tool_calls"] or "null")
            line["job"] = job
            lines.append(json.dumps(line))
    out.write_text("\n".join(lines) + ("\n" if lines else ""))
    return len(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m staffd.traces")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("export", help="export turns as JSONL")
    ex.add_argument("--db", type=Path, required=True)
    ex.add_argument("--out", type=Path, required=True)
    ex.add_argument("--since")
    ex.add_argument("--until")
    ex.add_argument("--role")
    pr = sub.add_parser("prune", help="delete turns older than N days")
    pr.add_argument("--db", type=Path, required=True)
    pr.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)
    if args.cmd == "export":
        _export(args.db, args.out, args.since, args.until, args.role)
    else:
        TraceStore(args.db).prune(args.days)
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

`README.md` - add a short section after the API surface docs:

```markdown
### Trace capture

Every model turn is recorded to the `turns` table in `state/jobs.db`
(job id, role, model, messages, completion, tool calls, tokens, latency).
Export for training or debugging:

    python -m staffd.traces export --db <workspace>/state/jobs.db --out traces.jsonl
    python -m staffd.traces prune --db <workspace>/state/jobs.db --days 30

Retention default: `service.trace_retention_days: 30` in `config/staff.yaml`.
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_traces_cli.py -v && .venv/bin/pytest -q`
Expected: PASS (4 new tests), full suite green

- [ ] **Step 5: End-to-end check against real data**

```bash
.venv/bin/python -m staffd.traces export \
  --db ~/.xnch/chief-of-staff/state/jobs.db --out /tmp/traces.jsonl
wc -l /tmp/traces.jsonl && head -c 400 /tmp/traces.jsonl
```
Expected: at least the smoke-test turns from Task 6, each line valid JSON.
