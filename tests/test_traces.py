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
