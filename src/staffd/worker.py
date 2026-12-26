"""Worker pool: executes queued jobs on the staff graph in the background."""

import logging
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path

from langchain_core.messages import HumanMessage

from . import metrics, spend, traces, trust
from .jobs import Job, JobStatus, JobStore
from .state import final_result

logger = logging.getLogger("staffd.worker")


class _Stop:
    """Queue marker that wakes idle workers during shutdown."""


_STOP = _Stop()


class WorkerPool:
    def __init__(
        self,
        store: JobStore,
        graph,
        workspace: Path,
        config_for: Callable[[str], dict],
        max_workers: int = 3,
        job_timeout_seconds: int = 1800,
        max_retries: int = 2,
        retry_backoff_seconds: float = 2.0,
    ) -> None:
        self.store = store
        self.graph = graph
        self.workspace = Path(workspace)
        self.config_for = config_for
        self.max_workers = max_workers
        self.job_timeout_seconds = job_timeout_seconds
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self._queue: queue.Queue[Job | _Stop] = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._cancelled: set[str] = set()
        self._lock = threading.Lock()
        self._running = 0
        self._timed_out: set[str] = set()

    def recover(self) -> int:
        return self.store.recover_running()

    def submit(self, job: Job) -> None:
        self._queue.put(job)

    def cancel(self, job_id: str) -> bool:
        job = self.store.get(job_id)
        if job is None or job.status not in {
            JobStatus.queued, JobStatus.running, JobStatus.awaiting_approval,
        }:
            return False
        if job.status is JobStatus.awaiting_approval:
            # No worker is attached to a parked job, so there is no in-memory
            # marker to set: the status transition alone makes the approval
            # unresumable (the resume endpoint refuses non-awaiting jobs).
            try:
                self.store.set_status(job_id, JobStatus.cancelled)
            except ValueError:
                # A concurrent resume moved the job on; it is no longer parked.
                logger.info("job %s left awaiting_approval concurrently; not cancelled", job_id)
                return False
            return True
        with self._lock:
            self._cancelled.add(job_id)
        if job.status is JobStatus.queued:
            self.store.set_status(job_id, JobStatus.cancelled)
        return True

    def _result_path(self, job_id: str) -> Path:
        path = self.workspace / "state/jobs" / job_id / "result.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _safe_status(self, job_id: str, status: JobStatus, **fields) -> bool:
        """Record a status transition, tolerating a job cancelled meanwhile.

        Returns False instead of raising ValueError on an illegal transition.
        Non-transition errors (e.g. sqlite failures) propagate to the caller;
        `_loop` logs them and keeps the worker thread alive.
        """
        job = self.store.get(job_id)
        if job is not None and job.status is JobStatus.cancelled:
            logger.info("job %s is cancelled; skipping transition to %s", job_id, status)
            return False
        try:
            self.store.set_status(job_id, status, **fields)
        except ValueError:
            logger.warning("job %s: illegal transition to %s skipped", job_id, status)
            return False
        return True

    def _run_job(self, job: Job) -> None:
        with self._lock:
            if job.id in self._cancelled:
                self._cancelled.discard(job.id)
                metrics.JOB_RESULTS.inc(status=JobStatus.cancelled.value)
                return
        if not self._safe_status(job.id, JobStatus.running):
            return
        with self._lock:
            self._running += 1
            metrics.RUNNING_JOBS.set(self._running)
        watchdog = self._start_watchdog(job)
        try:
            self._execute_with_retries(job)
        finally:
            if watchdog is not None:
                watchdog.cancel()
            with self._lock:
                if job.id in self._timed_out:
                    # The watchdog already freed this slot and may have
                    # started a replacement worker.
                    self._timed_out.discard(job.id)
                else:
                    self._running -= 1
                    metrics.RUNNING_JOBS.set(self._running)
                self._cancelled.discard(job.id)
                metrics.RUNNING_JOBS.set(self._running)

    def _start_watchdog(self, job: Job) -> threading.Timer | None:
        if self.job_timeout_seconds <= 0:
            return None
        timer = threading.Timer(self.job_timeout_seconds, self._on_timeout, args=(job,))
        timer.daemon = True
        timer.start()
        return timer

    def _on_timeout(self, job: Job) -> None:
        """Enforce the job deadline: fail the job and abandon its worker slot.

        A hung graph call cannot be killed in a thread, so the slot is freed
        by accounting (and a replacement thread is started) while the stuck
        thread stays a daemon until the call returns.
        """
        replacement: threading.Thread | None = None
        with self._lock:
            if job.id in self._timed_out:
                return
            self._timed_out.add(job.id)
            self._running = max(0, self._running - 1)
            metrics.RUNNING_JOBS.set(self._running)
            if not self._stop.is_set():
                replacement = threading.Thread(
                    target=self._loop, name="staffd-worker-replacement", daemon=True
                )
        path = self._result_path(job.id)
        path.write_text(f"error: job timed out after {self.job_timeout_seconds}s")
        if self._safe_status(
            job.id, JobStatus.failed, result_path=str(path),
            error=f"timeout after {self.job_timeout_seconds}s",
        ):
            metrics.JOB_RESULTS.inc(status=JobStatus.failed.value)
        logger.error(
            "job %s timed out after %ss; worker slot abandoned",
            job.id, self.job_timeout_seconds,
        )
        if replacement is not None:
            replacement.start()
            with self._lock:
                self._threads.append(replacement)

    def _execute_with_retries(self, job: Job) -> None:
        """Run the job, retrying graph failures with exponential backoff.

        Only the graph invocation is retried; outcome handling (`_finish`) runs
        exactly once after it succeeds. The job stays `running` across attempts;
        only the final outcome is recorded, so JOB_RESULTS counts one result per
        job, not per attempt.
        """
        attempt = 0
        while True:
            try:
                outcome = self._invoke(job)
                break
            except trust.JobCancelled:
                logger.info("job %s cancelled during execution", job.id)
                with self._lock:
                    self._cancelled.discard(job.id)
                if self._safe_status(job.id, JobStatus.cancelled):
                    metrics.JOB_RESULTS.inc(status=JobStatus.cancelled.value)
                return
            except Exception as exc:  # noqa: BLE001 - retry, then record the failure
                if attempt >= self.max_retries:
                    logger.exception("job %s failed", job.id)
                    self._record_failure(job, exc)
                    return
                delay = self.retry_backoff_seconds * 2**attempt
                logger.warning(
                    "job %s failed on attempt %d/%d: %s; retrying in %.1fs",
                    job.id, attempt + 1, self.max_retries + 1, exc, delay,
                )
                time.sleep(delay)
                attempt += 1
                if self._is_cancelled(job.id):
                    logger.info("job %s cancelled; abandoning retries", job.id)
                    if self._safe_status(job.id, JobStatus.cancelled):
                        metrics.JOB_RESULTS.inc(status=JobStatus.cancelled.value)
                    return
        self._finish(job, outcome)

    def _record_failure(self, job: Job, exc: Exception) -> None:
        path = self._result_path(job.id)
        path.write_text(f"error: {exc}")
        recorded = self._safe_status(
            job.id, JobStatus.failed, result_path=str(path), error=str(exc)
        )
        if recorded:
            metrics.JOB_RESULTS.inc(status=JobStatus.failed.value)

    def _is_cancelled_now(self, job_id: str) -> bool:
        """Read-only cancellation check for in-flight work.

        Unlike ``_is_cancelled`` this never consumes the in-memory marker, so
        it is safe to call repeatedly from inside a running job.
        """
        with self._lock:
            if job_id in self._cancelled:
                return True
        job = self.store.get(job_id)
        return job is not None and job.status is JobStatus.cancelled

    def _is_cancelled(self, job_id: str) -> bool:
        if not self._is_cancelled_now(job_id):
            return False
        with self._lock:
            self._cancelled.discard(job_id)
        return True

    def _invoke(self, job: Job) -> dict:
        """Run the graph once; a failed invocation raises so it can be retried."""
        config = self.config_for(job.thread_id)
        state: dict = {"messages": [HumanMessage(job.prompt)]}
        app_cfg = config["configurable"].get("app_config")
        staff = getattr(app_cfg, "staff", {}) or {}
        pods = getattr(getattr(app_cfg, "pods", None), "pods", {}) or {}
        if job.agent and job.agent != "supervisor" and (
            job.agent in staff or job.agent in pods
        ):
            # A job addressed to one staff role or pod runs it directly - no routing luck.
            state["direct_agent"] = job.agent
        previous = trust.current_origin()
        trust.set_origin(job.origin or "")
        token = trust.set_cancel_check(lambda: self._is_cancelled_now(job.id))
        trace_token = traces.set_job(job.id)
        try:
            with spend.scoped(job.id):
                return self.graph.invoke(state, config=config)
        finally:
            traces.reset_job(trace_token)
            trust.reset_cancel_check(token)
            trust.set_origin(previous)

    def _finish(self, job: Job, out: dict) -> None:
        interrupts = out.get("__interrupt__") or []
        if interrupts:
            value = interrupts[0].value
            if not isinstance(value, dict):
                value = {}
            draft = value.get("draft", "")
            slug = Path(draft).stem if draft else None
            if self._is_cancelled_now(job.id):
                # A cancel landed after the graph parked the interrupt: never
                # leave the job resumable.
                if self._safe_status(job.id, JobStatus.cancelled):
                    metrics.JOB_RESULTS.inc(status=JobStatus.cancelled.value)
                return
            recorded = self._safe_status(
                job.id, JobStatus.awaiting_approval, draft_slug=slug
            )
            if recorded:
                if self._is_cancelled_now(job.id):
                    # A cancel landed between the check above and the park:
                    # never leave the job resumable.
                    if self._safe_status(job.id, JobStatus.cancelled):
                        metrics.JOB_RESULTS.inc(status=JobStatus.cancelled.value)
                    return
                metrics.JOB_RESULTS.inc(status=JobStatus.awaiting_approval.value)
            return
        result = final_result(out)
        path = self._result_path(job.id)
        path.write_text(result)
        if self._safe_status(job.id, JobStatus.done, result_path=str(path)):
            metrics.JOB_RESULTS.inc(status=JobStatus.done.value)

    def run_once(self) -> None:
        item = self._queue.get(timeout=0.1)
        if isinstance(item, _Stop):
            return
        self._run_job(item)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if isinstance(item, _Stop):
                continue
            try:
                self._run_job(item)
            except Exception:  # noqa: BLE001 - a worker must survive any single job error
                logger.exception("worker %s: unhandled error on job %s",
                                 threading.current_thread().name, item.id)

    def start(self) -> None:
        self.recover()
        for job in self.store.list(status=JobStatus.queued):
            self.submit(job)
        for i in range(self.max_workers):
            t = threading.Thread(target=self._loop, name=f"staffd-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, drain_timeout: float = 10.0) -> None:
        """Stop the pool, draining in-flight jobs for up to ``drain_timeout``.

        Signals stop and wakes idle workers with a queue marker, then waits
        for the worker threads. A job still running when the timeout expires
        is left ``running`` in the store and logged; the next ``start()``
        recovers it.
        """
        self._stop.set()
        for _ in self._threads:
            self._queue.put(_STOP)
        deadline = time.monotonic() + drain_timeout
        threads, self._threads = self._threads, []
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        with self._lock:
            leftovers = self._running
        if leftovers:
            logger.warning(
                "%d job(s) still running after %.1fs drain timeout; "
                "left `running` for recovery on next boot",
                leftovers,
                drain_timeout,
            )
