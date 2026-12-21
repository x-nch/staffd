# staffd Phase 4 - Production Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** staffd becomes non-PoC: bearer-token auth on the API, a Prometheus `/metrics` endpoint, rotating logs, job retry with backoff, and graceful worker-pool shutdown.

**Architecture:** Auth is one FastAPI dependency reading a token from the environment (seeded from `secrets.env` by the launchd wrapper). Metrics is a tiny hand-rolled registry (`src/staffd/metrics.py`) - no new dependency - exposed at `/metrics` and fed by middleware + job/model hooks. Logging switches to `RotatingFileHandler`. WorkerPool gains bounded retries with exponential backoff and a drain-aware `stop()`.

**Tech Stack:** Python 3.13, FastAPI, threading, logging.handlers, pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-staffd-fleet-architecture-design.md` (section "Hardening")

## Global Constraints

- Work in `~/xnchSystems/staffd` on the Mac; no git commits (AGENTS.md).
- No new dependencies - stdlib + already-installed packages only.
- Backward compatible: auth disabled (with a loud warning) when `STAFFD_API_TOKEN` is unset; `/health` always exempt; existing tests keep working by leaving the token unset.
- Never log or return the token value.
- Tests: `.venv/bin/python -m pytest` when `.venv` exists, else `python3 -m pytest`.

---

### Task 1: Bearer-token auth

**Files:**
- Modify: `src/staffd/api.py`, `src/staffd/config.py` (ServiceConfig)
- Test: `tests/test_api.py`

**Interfaces:**
- Produces: `ServiceConfig.token_env: str = "STAFFD_API_TOKEN"`; a `require_token` dependency in `api.py`.

- [ ] **Step 1: Failing tests** (append to `tests/test_api.py`)

```python
def test_api_rejects_missing_or_wrong_token(monkeypatch, client_factory):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    client = client_factory()          # your existing client fixture pattern
    assert client.get("/jobs").status_code == 401
    assert client.get("/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/jobs", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.get("/health").status_code == 200   # exempt


def test_api_open_without_token_env(monkeypatch, client_factory):
    monkeypatch.delenv("STAFFD_API_TOKEN", raising=False)
    assert client_factory().get("/jobs").status_code == 200
```

(Adapt to the file's real fixture; the app must read the env at request time, not import time, so `monkeypatch` works.)

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** in `api.py`:

```python
def _token() -> str | None:
    return os.environ.get(cfg.service.token_env) or None


def require_token(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    expected = _token()
    if expected is None:
        return  # loopback-only deployment without a token - warn at startup
    if authorization != f"Bearer {expected}":
        raise HTTPException(status_code=401, detail="invalid or missing token")
```

Apply `dependencies=[Depends(require_token)]` to every route except `/health` (or `app = FastAPI(dependencies=[...])` plus an exempt `/health` sub-app - simplest is per-route since routes are few). Log a warning at startup when no token is configured.

- [ ] **Step 4: Full suite green** (existing tests run without the env var, so they stay open).

---

### Task 2: Metrics registry + /metrics

**Files:**
- Create: `src/staffd/metrics.py`
- Modify: `src/staffd/api.py`
- Test: `tests/test_metrics.py`

**Interfaces:**
- Produces:

```python
class Counter:
    def __init__(self, name: str, help_text: str, labels: tuple[str, ...] = ()) -> None: ...
    def inc(self, amount: float = 1, **labels: str) -> None: ...

class Gauge:
    def __init__(self, name: str, help_text: str) -> None: ...
    def set(self, value: float) -> None: ...

REGISTRY: list[Counter | Gauge]
REQUESTS = Counter("staffd_http_requests_total", "HTTP requests", labels=("method", "path", "status"))
JOB_RESULTS = Counter("staffd_jobs_total", "Job outcomes", labels=("status",))
MODEL_FAILURES = Counter("staffd_model_failures_total", "Model endpoint failures", labels=("endpoint",))
SCHEDULER_SUBMISSIONS = Counter("staffd_scheduler_submissions_total", "Scheduled job submissions")
RUNNING_JOBS = Gauge("staffd_jobs_running", "Jobs currently running")

def render() -> str: ...   # Prometheus text exposition
```

- [ ] **Step 1: Failing tests** (`tests/test_metrics.py`)

```python
from staffd import metrics


def test_counter_and_gauge_exposition():
    c = metrics.Counter("t_total", "help", labels=("k",))
    c.inc(k="a")
    c.inc(2, k="a")
    c.inc(k="b")
    g = metrics.Gauge("t_gauge", "help")
    g.set(3)
    text = metrics.render(extra=[c, g])
    assert 't_total{k="a"} 3' in text
    assert 't_total{k="b"} 1' in text
    assert "t_gauge 3" in text
    assert "# TYPE t_total counter" in text
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** `metrics.py`: modules keep `_values: dict[tuple[str, ...], float]`; `render(extra=None)` prints `# HELP`, `# TYPE` and samples for `REGISTRY + extra`, ending with a newline. Label values escaped (backslash, quote, newline).
- [ ] **Step 4: Wire** in `api.py`: an `@app.middleware("http")` timing middleware incrementing `REQUESTS` with method/path/status (path = route template or raw path), and `@app.get("/metrics")` returning `PlainTextResponse(metrics.render())` (exempt from auth like /health, or authenticated - decide: metrics contain no secrets, but keep it behind the token to match the API; document the choice). WorkerPool completion increments JOB_RESULTS and sets RUNNING_JOBS; `models.py` failure path increments MODEL_FAILURES.
- [ ] **Step 5: Tests for the endpoint** (`/metrics` returns 200 and contains `staffd_http_requests_total`) + full suite.

---

### Task 3: Rotating logs

**Files:**
- Modify: `src/staffd/logging.py`
- Test: `tests/test_logging.py`

**Interfaces:**
- Produces: `setup_logging(path, max_bytes: int = 5_000_000, backup_count: int = 5)` using `RotatingFileHandler`.

- [ ] **Step 1: Failing test**

```python
def test_log_rotates(tmp_path):
    from staffd.logging import setup_logging
    log = tmp_path / "x.log"
    setup_logging(log, max_bytes=200, backup_count=2)
    import logging
    lg = logging.getLogger("staffd.test.rotate")
    for i in range(20):
        lg.warning("line %d %s", i, "x" * 50)
    assert (tmp_path / "x.log.1").exists()
    assert log.stat().st_size <= 200
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** - replace `FileHandler` with `RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backup_count)`; keep the JSON formatter.
- [ ] **Step 4: Verify pass + full suite.**

---

### Task 4: Job retry with backoff

**Files:**
- Modify: `src/staffd/worker.py`, `src/staffd/config.py` (WorkersConfig)
- Test: `tests/test_worker.py`

**Interfaces:**
- Produces: `WorkersConfig.max_retries: int = 2`, `WorkersConfig.retry_backoff_seconds: float = 2.0`; `WorkerPool` retries a failed job up to `max_retries` with `backoff * 2**attempt` sleep before marking it `failed`.

- [ ] **Step 1: Failing test** - submit a job whose runnable raises twice then succeeds; assert final status `done` and 3 attempts. Then one that always raises with `max_retries=1`: final `failed` after 2 attempts. Inject a no-op sleep (monkeypatch `time.sleep` in worker).
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** - wrap the existing `_run_job` execution in a retry loop; keep status transitions valid (`running` stays until final outcome; log each retry with attempt number).
- [ ] **Step 4: Full suite green.**

---

### Task 5: Graceful shutdown + docs

**Files:**
- Modify: `src/staffd/worker.py`, `README.md`
- Test: `tests/test_worker.py`

- [ ] **Step 1: Failing test** - `pool.start()`; submit a job that sleeps 0.2 s; call `pool.stop()`; assert stop returns only after the job finishes (or after a drain timeout) and the job's final status is not left `running`.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** - `stop(drain_timeout: float = 10.0)`: signal stop, wake workers, wait for in-flight jobs up to the timeout, log leftovers still `running` (to be recovered on next boot).
- [ ] **Step 4:** README "Hardening" section: auth env var (`STAFFD_API_TOKEN` from secrets.env via the launchd wrapper), `/metrics` and how node-a's Prometheus scrapes `192.168.1.11:4700/metrics`, log rotation knobs, retry knobs.
- [ ] **Step 5: Full suite green.**
