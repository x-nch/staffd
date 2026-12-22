"""Worker pool: runs jobs, writes results, parks approvals, cancel, restart recovery."""
import threading
import time
from pathlib import Path

import pytest
import staffd.worker as worker_module
from langchain_core.messages import HumanMessage

from staffd.jobs import JobStatus, JobStore
from staffd.worker import WorkerPool


class FakeGraph:
    """Scripted graph: each thread returns the next scripted outcome."""

    def __init__(self, outcomes: dict[str, list[dict]]):
        self.outcomes = outcomes
        self.calls: list[tuple[str, dict]] = []

    def invoke(self, inp, config):
        thread = config["configurable"]["thread_id"]
        self.calls.append((thread, inp))
        return self.outcomes[thread].pop(0)


class FlakyGraph:
    """Fails the first `failures` invocations, then returns `outcome`."""

    def __init__(self, failures: int, outcome: dict | None = None):
        self.failures = failures
        self.outcome = outcome or {"result": "eventually ok"}
        self.calls = 0

    def invoke(self, inp, config):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError(f"transient failure {self.calls}")
        return self.outcome


def _pool(tmp_path: Path, graph, **kw) -> WorkerPool:
    store = JobStore(tmp_path / "jobs.db")
    return WorkerPool(
        store=store,
        graph=graph,
        workspace=tmp_path / "ws",
        config_for=lambda thread_id: {"configurable": {"thread_id": thread_id}},
        **kw,
    )


def test_run_once_writes_result_and_marks_done(tmp_path):
    graph = FakeGraph({"t-1": [{"result": "found it"}]})
    pool = _pool(tmp_path, graph)
    job = pool.store.create("t-1", "explore", "where is auth")
    pool.submit(job)
    pool.run_once()
    done = pool.store.get(job.id)
    assert done.status is JobStatus.done
    assert Path(done.result_path).read_text() == "found it"
    assert graph.calls[0][0] == "t-1"


def test_interrupt_parks_job_for_approval(tmp_path):
    class _I:
        value = {"draft": "/ws/drafts/reply-1.md", "action": "Email reply"}

    graph = FakeGraph({"t-2": [{"__interrupt__": [_I()]}]})
    pool = _pool(tmp_path, graph)
    job = pool.store.create("t-2", "drafter", "send reply")
    pool.submit(job)
    pool.run_once()
    parked = pool.store.get(job.id)
    assert parked.status is JobStatus.awaiting_approval
    assert parked.draft_slug == "reply-1"


def test_graph_error_marks_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_module.time, "sleep", lambda seconds: None)

    class Boom:
        def invoke(self, inp, config):
            raise RuntimeError("node-b down")

    pool = _pool(tmp_path, Boom())
    job = pool.store.create("t-3", "researcher", "x")
    pool.submit(job)
    pool.run_once()
    failed = pool.store.get(job.id)
    assert failed.status is JobStatus.failed
    assert "node-b down" in failed.error


def test_retries_transient_failures_then_done(tmp_path, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(worker_module.time, "sleep", sleeps.append)
    graph = FlakyGraph(failures=2)
    pool = _pool(tmp_path, graph, max_retries=2, retry_backoff_seconds=2.0)
    job = pool.store.create("t-r1", "general", "x")
    pool.submit(job)
    pool.run_once()
    done = pool.store.get(job.id)
    assert done.status is JobStatus.done
    assert graph.calls == 3
    assert sleeps == [2.0, 4.0]


def test_retries_exhausted_marks_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_module.time, "sleep", lambda seconds: None)
    graph = FlakyGraph(failures=10)
    pool = _pool(tmp_path, graph, max_retries=1, retry_backoff_seconds=2.0)
    job = pool.store.create("t-r2", "researcher", "x")
    pool.submit(job)
    pool.run_once()
    failed = pool.store.get(job.id)
    assert failed.status is JobStatus.failed
    assert graph.calls == 2
    assert "transient failure 2" in failed.error


def test_cancel_during_retry_backoff_marks_cancelled(tmp_path, monkeypatch):
    increments: list[dict] = []
    monkeypatch.setattr(
        worker_module.metrics.JOB_RESULTS, "inc", lambda *a, **kw: increments.append(kw)
    )
    graph = FlakyGraph(failures=10)
    pool = _pool(tmp_path, graph, max_retries=3, retry_backoff_seconds=2.0)
    job = pool.store.create("t-cancel-backoff", "general", "x")

    def cancel_during_sleep(seconds):
        pool.cancel(job.id)

    monkeypatch.setattr(worker_module.time, "sleep", cancel_during_sleep)
    pool.submit(job)
    pool.run_once()

    final = pool.store.get(job.id)
    assert final.status is JobStatus.cancelled
    assert graph.calls == 1
    assert {"status": JobStatus.cancelled.value} in increments
    assert job.id not in pool._cancelled


def test_bookkeeping_error_does_not_reinvoke_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_module.time, "sleep", lambda seconds: None)
    graph = FlakyGraph(failures=0)
    pool = _pool(tmp_path, graph, max_retries=2, retry_backoff_seconds=2.0)
    real_safe_status = pool._safe_status
    increments: list[dict] = []

    def failing_done_status(job_id, status, **fields):
        if status is JobStatus.done:
            raise RuntimeError("sqlite write failed")
        return real_safe_status(job_id, status, **fields)

    monkeypatch.setattr(pool, "_safe_status", failing_done_status)
    monkeypatch.setattr(
        worker_module.metrics.JOB_RESULTS, "inc", lambda *a, **kw: increments.append(kw)
    )
    job = pool.store.create("t-r3", "general", "x")
    pool.submit(job)
    with pytest.raises(RuntimeError, match="sqlite write failed"):
        pool.run_once()
    assert graph.calls == 1
    assert increments == []


def test_cancel_queued_job(tmp_path):
    pool = _pool(tmp_path, FakeGraph({}))
    job = pool.store.create("t-4", "general", "x")
    pool.submit(job)
    assert pool.cancel(job.id) is True
    assert pool.store.get(job.id).status is JobStatus.cancelled


def test_cancel_rejects_pending_approval(tmp_path):
    pool = _pool(tmp_path, FakeGraph({}))
    job = pool.store.create("t-approval", "drafter", "send reply")
    pool.store.set_status(job.id, JobStatus.running)
    pool.store.set_status(job.id, JobStatus.awaiting_approval)

    assert pool.cancel(job.id) is True

    assert pool.store.get(job.id).status is JobStatus.cancelled
    assert pool.cancel(job.id) is False  # already cancelled, nothing left to reject


def test_cancel_awaiting_approval_tolerates_concurrent_resume(tmp_path, monkeypatch):
    pool = _pool(tmp_path, FakeGraph({}))
    job = pool.store.create("t-approval-race", "drafter", "send reply")
    pool.store.set_status(job.id, JobStatus.running)
    pool.store.set_status(job.id, JobStatus.awaiting_approval)
    stale = pool.store.get(job.id)                    # snapshot before the race
    pool.store.set_status(job.id, JobStatus.running)  # a concurrent resume wins
    real_get = pool.store.get
    monkeypatch.setattr(
        pool.store, "get", lambda jid: stale if jid == job.id else real_get(jid)
    )

    assert pool.cancel(job.id) is False

    assert JobStore.get(pool.store, job.id).status is JobStatus.running


def test_finish_never_parks_a_cancelled_job(tmp_path):
    class _Interrupt:
        value = {"draft": "/ws/drafts/reply-1.md", "action": "Email reply"}

    pool = _pool(tmp_path, FakeGraph({}))
    job = pool.store.create("t-park-cancel", "drafter", "send reply")
    pool.store.set_status(job.id, JobStatus.running)
    assert pool.cancel(job.id) is True                # marker set while running

    pool._finish(pool.store.get(job.id), {"__interrupt__": [_Interrupt()]})

    final = pool.store.get(job.id)
    assert final.status is JobStatus.cancelled
    assert final.draft_slug is None


def test_worker_restores_previous_cancel_check(tmp_path):
    from staffd import trust

    outer = trust.set_cancel_check(lambda: True)
    try:
        pool = _pool(tmp_path, FakeGraph({"t-restore": [{"result": "ok"}]}))
        job = pool.store.create("t-restore", "general", "x")
        pool.submit(job)
        pool.run_once()
        assert pool.store.get(job.id).status is JobStatus.done
        with pytest.raises(trust.JobCancelled):
            trust.ensure_active()  # the outer check is back after the job ran
    finally:
        trust.reset_cancel_check(outer)


def test_is_cancelled_now_does_not_consume_marker(tmp_path):
    pool = _pool(tmp_path, FakeGraph({}))
    job = pool.store.create("t-marker", "general", "x")
    pool.store.set_status(job.id, JobStatus.running)
    assert pool.cancel(job.id) is True

    assert pool._is_cancelled_now(job.id) is True
    assert pool._is_cancelled_now(job.id) is True
    assert job.id in pool._cancelled


def test_job_cancelled_mid_run_is_not_retried(tmp_path):
    from staffd.trust import JobCancelled

    class CancellingGraph:
        def __init__(self):
            self.calls = 0

        def invoke(self, inp, config):
            self.calls += 1
            raise JobCancelled("job cancelled")

    graph = CancellingGraph()
    pool = _pool(tmp_path, graph, max_retries=3, retry_backoff_seconds=0)
    job = pool.store.create("t-cancel-run", "general", "x")
    pool.submit(job)
    pool.run_once()

    assert graph.calls == 1
    assert pool.store.get(job.id).status is JobStatus.cancelled


def test_cancel_check_is_installed_for_graph_invocation(tmp_path):
    from staffd import trust

    class CancellingGraph:
        pool = None
        job_id = None

        def invoke(self, inp, config):
            self.pool.cancel(self.job_id)
            trust.ensure_active()  # must raise: this job was just cancelled
            return {"result": "should not finish"}

    graph = CancellingGraph()
    pool = _pool(tmp_path, graph)
    job = pool.store.create("t-check", "general", "x")
    graph.pool, graph.job_id = pool, job.id
    pool.submit(job)
    pool.run_once()

    assert pool.store.get(job.id).status is JobStatus.cancelled


def test_max_concurrency_bounds_workers(tmp_path):
    pool = _pool(tmp_path, FakeGraph({}), max_workers=1)
    assert pool.max_workers == 1


def test_recover_requeues_running_on_start(tmp_path):
    pool = _pool(tmp_path, FakeGraph({}))
    job = pool.store.create("t-5", "general", "x")
    pool.store.set_status(job.id, JobStatus.running)
    pool.recover()
    assert pool.store.get(job.id).status is JobStatus.queued


def test_start_enqueues_recovered_jobs(tmp_path):
    graph = FakeGraph({"t-6": [{"result": "ok"}]})
    pool = _pool(tmp_path, graph, max_workers=1)
    job = pool.store.create("t-6", "general", "x")
    pool.store.set_status(job.id, JobStatus.running)
    pool.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if pool.store.get(job.id).status is JobStatus.done:
                break
            time.sleep(0.05)
    finally:
        pool.stop()
    assert pool.store.get(job.id).status is JobStatus.done


def test_stop_drains_in_flight_job(tmp_path):
    started = threading.Event()
    release = threading.Event()

    class SlowGraph:
        def invoke(self, inp, config):
            started.set()
            release.wait(timeout=5)
            return {"result": "slow done"}

    pool = _pool(tmp_path, SlowGraph(), max_workers=1)
    pool.start()
    job = pool.store.create("t-drain", "general", "x")
    pool.submit(job)
    assert started.wait(timeout=5)
    threading.Timer(0.2, release.set).start()

    began = time.monotonic()
    pool.stop(drain_timeout=5.0)
    elapsed = time.monotonic() - began

    final = pool.store.get(job.id)
    assert final.status is JobStatus.done
    assert elapsed >= 0.2


def test_stop_logs_jobs_left_running_after_drain_timeout(tmp_path, caplog):
    started = threading.Event()
    release = threading.Event()

    class BlockingGraph:
        def invoke(self, inp, config):
            started.set()
            release.wait(timeout=5)
            return {"result": "late"}

    pool = _pool(tmp_path, BlockingGraph(), max_workers=1)
    pool.start()
    threads = list(pool._threads)
    job = pool.store.create("t-left", "general", "x")
    pool.submit(job)
    assert started.wait(timeout=5)
    try:
        with caplog.at_level("WARNING", logger="staffd.worker"):
            began = time.monotonic()
            pool.stop(drain_timeout=0.1)
            elapsed = time.monotonic() - began
        assert elapsed < 2.0
        assert pool.store.get(job.id).status is JobStatus.running
        assert any(
            "still running" in record.getMessage() for record in caplog.records
        )
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=5)


def test_cancel_race_does_not_kill_worker(tmp_path, monkeypatch):
    graph = FakeGraph({"t-7": [{"result": "ok"}]})
    pool = _pool(tmp_path, graph)
    job = pool.store.create("t-7", "general", "x")
    real_set_status = pool.store.set_status
    calls = []

    def racing_set_status(job_id, status, **kw):
        calls.append((job_id, status))
        if len(calls) == 1:
            raise ValueError(f"invalid transition {JobStatus.cancelled} -> {status}")
        return real_set_status(job_id, status, **kw)

    monkeypatch.setattr(pool.store, "set_status", racing_set_status)
    pool._run_job(job)  # must return cleanly, not raise
    assert graph.calls == []


def test_worker_survives_cancel_race_after_invoke(tmp_path, monkeypatch):
    class EchoGraph:
        def __init__(self):
            self.calls = []

        def invoke(self, inp, config):
            thread = config["configurable"]["thread_id"]
            self.calls.append(thread)
            return {"result": f"done-{thread}"}

    graph = EchoGraph()
    pool = _pool(tmp_path, graph, max_workers=1)
    first = pool.store.create("t-8", "general", "x")
    second = pool.store.create("t-9", "general", "y")
    real_set_status = pool.store.set_status
    raced = []

    def racing_set_status(job_id, status, **kw):
        if job_id == first.id and status is JobStatus.done and not raced:
            raced.append(job_id)
            real_set_status(job_id, JobStatus.cancelled)
        return real_set_status(job_id, status, **kw)

    monkeypatch.setattr(pool.store, "set_status", racing_set_status)
    pool.submit(first)
    pool.submit(second)
    pool.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if pool.store.get(second.id).status is JobStatus.done:
                break
            time.sleep(0.05)
        assert raced == [first.id]
        assert pool.store.get(first.id).status is JobStatus.cancelled
        assert pool.store.get(second.id).status is JobStatus.done
        assert set(graph.calls) == {"t-8", "t-9"}
        assert pool._threads[0].is_alive()
    finally:
        pool.stop()


def test_job_timeout_marks_failed_and_replaces_slot(tmp_path):
    import threading
    from staffd.jobs import JobStatus, JobStore
    from staffd.worker import WorkerPool

    release = threading.Event()

    class _BlockingGraph:
        def invoke(self, state, config):
            release.wait(5)
            return {"result": "late"}

    store = JobStore(tmp_path / "jobs.db")
    pool = WorkerPool(
        store=store,
        graph=_BlockingGraph(),
        workspace=tmp_path,
        config_for=lambda tid: {"configurable": {"thread_id": tid}},
        max_workers=1,
        job_timeout_seconds=0.2,
        max_retries=0,
    )
    pool.start()
    try:
        job = store.create(thread_id="t-timeout", agent="supervisor", prompt="hang")
        pool.submit(job)
        deadline = time.time() + 5
        while time.time() < deadline and store.get(job.id).status is not JobStatus.failed:
            time.sleep(0.05)
        assert store.get(job.id).status is JobStatus.failed
        assert "timeout" in (store.get(job.id).error or "")
        # the slot was abandoned and replaced while the hung thread is stuck
        assert len(pool._threads) >= 2
    finally:
        release.set()
        pool.stop(drain_timeout=1)


def test_finish_cancel_landing_before_park_is_not_lost(tmp_path, monkeypatch):
    """A cancel between the pre-park check and the park must not leave the job
    resumable: the worker re-checks and moves awaiting_approval -> cancelled."""

    class _Interrupt:
        value = {"draft": "/ws/drafts/reply-1.md", "action": "Email reply"}

    pool = _pool(tmp_path, FakeGraph({}))
    job = pool.store.create("t-park-race", "drafter", "send reply")
    pool.store.set_status(job.id, JobStatus.running)
    real_safe_status = pool._safe_status

    def cancel_then_park(job_id, status, **fields):
        if status is JobStatus.awaiting_approval:
            # The job is still `running`, so cancel only sets the in-memory
            # marker - exactly the cancel that lands inside the TOCTOU window.
            assert pool.cancel(job_id) is True
        return real_safe_status(job_id, status, **fields)

    monkeypatch.setattr(pool, "_safe_status", cancel_then_park)
    pool._finish(pool.store.get(job.id), {"__interrupt__": [_Interrupt()]})

    assert pool.store.get(job.id).status is JobStatus.cancelled


def test_graph_invocation_propagates_a2a_origin(tmp_path):
    from staffd import trust

    seen: list[str] = []

    class OriginProbeGraph:
        def invoke(self, inp, config):
            seen.append(trust.current_origin())
            trust.ensure_mcp_allowed("gmail__read_email")  # denied for A2A origins
            return {"result": "ok"}

    pool = _pool(tmp_path, OriginProbeGraph(), max_retries=0)
    job = pool.store.create("t-origin", "general", "x", origin="a2a:alpha")
    pool.submit(job)
    pool.run_once()

    failed = pool.store.get(job.id)
    assert seen == ["a2a:alpha"]
    assert failed.status is JobStatus.failed
    assert "a2a:alpha" in (failed.error or "")
    assert trust.current_origin() == ""
