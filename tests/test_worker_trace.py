"""Worker graph runs carry the job id into the trace context."""

from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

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


class _ProbeState(TypedDict):
    messages: list
    observed: list[str | None]


def test_worker_invoke_trace_context_survives_real_langgraph(tmp_path: Path):
    def record(state: _ProbeState) -> dict:
        return {"observed": [*(state.get("observed") or []), traces.current_job()]}

    builder = StateGraph(_ProbeState)
    builder.add_node("record", record)
    builder.add_edge(START, "record")
    builder.add_edge("record", END)
    graph = builder.compile()

    store = JobStore(tmp_path / "jobs.db")
    job = store.create("thread-1", "researcher", "hi")
    pool = WorkerPool(store, graph, tmp_path, lambda thread: {"configurable": {}})
    out = pool._invoke(job)

    assert out["observed"] == [job.id]
    assert traces.current_job() is None
