# staffd A2A Phase 0 - Safety Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make it safe to expose an A2A caller: split tokens, tag origins, enforce a per-origin tool ceiling (through dispatch), make cancellation honest, and block approvals inside dispatched sub-runs for A2A jobs.

**Architecture:** A new `src/staffd/trust.py` holds contextvars (`origin`, `cancel_check`, `approval_allowed`) set by the worker per job and read by tool wrappers and the tool loop. `config.py` gains an `a2a` policy block. `api.py` gains a second token dependency.

**Tech Stack:** Python 3.13, FastAPI dependencies, contextvars, pytest.

**Spec:** `docs/superpowers/plans/2026-12-21-staffd-a2a-adoption.md` (Phase 0 table)

## Global Constraints

- Work in `~/xnchSystems/staffd`; no git commits (AGENTS.md).
- No new dependencies.
- Backward compatible: with no A2A token configured and no `a2a:` config, behavior is exactly today's.
- An A2A credential must never authorize `/resume` or `/jobs/{id}/resume`, even when `allow_unauthenticated` is true.
- Loopback only. Tests: `.venv/bin/python -m pytest`.

---

### Task 1: Token split

**Files:** Modify `src/staffd/config.py`, `src/staffd/api.py`; Test `tests/test_api.py`

**Interfaces:**
- `ServiceConfig.a2a_token_env: str = "STAFFD_A2A_TOKEN"`.
- `require_a2a_token(request, authorization) -> None` - always requires the A2A token (no open mode).
- `require_token` gains one rule: if the presented bearer equals the A2A token, respond 401 even when open mode is active.

- [ ] **Step 1: Failing tests**

```python
def test_a2a_token_cannot_authorize_operator_routes(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_A2A_TOKEN", "a2a-secret")
    monkeypatch.delenv("STAFFD_API_TOKEN", raising=False)
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    # open mode is on in the repo config, but the A2A credential still must not pass
    assert client.get("/jobs", headers={"Authorization": "Bearer a2a-secret"}).status_code == 401
    assert client.post("/resume", json={"thread_id": "x", "decision": "yes"},
                       headers={"Authorization": "Bearer a2a-secret"}).status_code == 401


def test_operator_token_is_not_an_a2a_token(monkeypatch, tmp_path):
    from staffd.api import require_a2a_token
    from fastapi import HTTPException
    monkeypatch.setenv("STAFFD_A2A_TOKEN", "a2a-secret")
    monkeypatch.setenv("STAFFD_API_TOKEN", "op-secret")
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    class _Req:  # minimal request stand-in
        class app: state = type("S", (), {"config": app.state.config})()
    import pytest
    with pytest.raises(HTTPException) as exc:
        require_a2a_token(_Req(), "Bearer op-secret")
    assert exc.value.status_code == 401
    require_a2a_token(_Req(), "Bearer a2a-secret")  # no raise
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement**

```python
def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.startswith("Bearer "):
        return authorization[len("Bearer "):]
    return None


def require_a2a_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """The A2A credential - always required, never valid for operator routes."""
    expected = os.environ.get(request.app.state.config.service.a2a_token_env)
    if not expected or not hmac.compare_digest(authorization or "", f"Bearer {expected}"):
        raise HTTPException(status_code=401, detail="invalid or missing A2A token",
                            headers={"WWW-Authenticate": "Bearer"})
```

and in `require_token`, before the open-mode return:

```python
    a2a_expected = os.environ.get(service.a2a_token_env)
    if a2a_expected and hmac.compare_digest(authorization or "", f"Bearer {a2a_expected}"):
        raise HTTPException(status_code=401, detail="the A2A token cannot authorize this route")
```

- [ ] **Step 4: Full suite green.**

---

### Task 2: Origin tagging + client-scoped listing

**Files:** Modify `src/staffd/jobs.py`; Test `tests/test_jobs.py`

**Interfaces:**
- `JobStore.list(..., origin: str | None = None)` - exact match on `origin`.
- Helper `a2a_origin(client_id: str) -> str` in `trust.py` returning `f"a2a:{client_id}"`.

- [ ] **Step 1: Failing test**

```python
def test_list_filters_by_origin(tmp_path):
    from staffd.jobs import JobStore
    store = JobStore(tmp_path / "j.db")
    a = store.create(thread_id="t1", agent="researcher", prompt="p", origin="a2a:alpha")
    store.create(thread_id="t2", agent="researcher", prompt="p", origin="a2a:beta")
    assert [j.id for j in store.list(origin="a2a:alpha")] == [a.id]
```

- [ ] **Step 2: Verify failure.** - [ ] **Step 3: Implement the SQL filter (`AND origin = ?`).**
- [ ] **Step 4: Verify pass.**

---

### Task 3: Tool ceiling per origin

**Files:** Create `src/staffd/trust.py`; Modify `src/staffd/config.py`, `src/staffd/worker.py`, `src/staffd/mcp/registry.py`, `src/staffd/tools/fleet.py`, `src/staffd/tools/shell.py`; Test `tests/test_trust.py`

**Interfaces:**

```python
class A2aPolicy(BaseModel):
    allowed_mcp_tools: list[str] = Field(default_factory=lambda: ["ddg__*", "fetch__*"])
    allow_shell: bool = False
    allow_fleet: bool = False
    exposed_roles: list[str] = Field(default_factory=lambda: ["researcher", "reviewer"])

# trust.py
_current_origin: ContextVar[str] = ContextVar("staffd_origin", default="")
def set_origin(origin: str) -> None: ...
def current_origin() -> str: ...
def is_a2a() -> bool: ...            # origin.startswith("a2a:")
def ensure_mcp_allowed(tool_name: str) -> None: ...   # raises PermissionDenied when is_a2a and not glob-allowed
def ensure_local_action(kind: str) -> None: ...       # "shell" | "fleet" | "write" - raises when is_a2a
```

`AppConfig` gains `a2a: A2aPolicy = Field(default_factory=A2aPolicy)`.

- [ ] **Step 1: Failing tests**

```python
def test_a2a_origin_restricts_tools(monkeypatch):
    import pytest
    from staffd import trust
    from staffd.permissions import PermissionDenied
    trust.set_origin("a2a:alpha")
    try:
        trust.ensure_mcp_allowed("ddg__search")      # allowed
        with pytest.raises(PermissionDenied):
            trust.ensure_mcp_allowed("gmail__read_email")
        with pytest.raises(PermissionDenied):
            trust.ensure_local_action("shell")
        with pytest.raises(PermissionDenied):
            trust.ensure_local_action("fleet")
    finally:
        trust.set_origin("")


def test_local_origin_unrestricted():
    from staffd import trust
    trust.set_origin("")
    trust.ensure_mcp_allowed("gmail__read_email")
    trust.ensure_local_action("shell")
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** `trust.py` (globally configured policy like the shell module: `configure_a2a(policy: A2aPolicy)` set in `create_app`). Checks in:
  - `mcp/registry.py` `_run`: `ensure_mcp_allowed(self.name)` first.
  - `tools/fleet.py` `fleet_exec` entry: `ensure_local_action("fleet")`.
  - `tools/shell.py` `run_shell` entry: `ensure_local_action("shell")`.
  - `worker._invoke`: `set_origin(job.origin)` before `graph.invoke` (and reset in finally).
  - Dispatch inherits automatically: `_run_subgraph` runs in the same thread, so the contextvar is visible in the subgraph.
- [ ] **Step 4: Full suite green** (default policy leaves local origin unaffected).

---

### Task 4: Honest cancellation

**Files:** Modify `trust.py`, `src/staffd/staff/tool_loop.py`, `src/staffd/worker.py`, `src/staffd/jobs.py`; Test `tests/test_tool_loop.py`, `tests/test_jobs.py`

**Interfaces:**
- `trust.set_cancel_check(fn: Callable[[], bool] | None)`; `ensure_active()` raises `JobCancelled` when the check says cancelled.
- `tool_loop.run_tool_loop` calls `ensure_active()` before each tool invocation.
- `WorkerPool.cancel()` also moves an `awaiting_approval` job to `cancelled` (so an approval can never execute afterwards).

- [ ] **Step 1: Failing tests**

```python
def test_tool_loop_stops_when_job_cancelled():
    from staffd.trust import JobCancelled, set_cancel_check
    replies = iter(['{"tool": "echo", "args": {}}'])
    set_cancel_check(lambda: True)
    try:
        with pytest.raises(JobCancelled):
            run_tool_loop(lambda m: AIMessage(content=next(replies)), "sys", [], {"echo": echo}, lambda n, a: None)
    finally:
        set_cancel_check(None)


def test_cancel_rejects_pending_approval(tmp_path):
    # job in awaiting_approval -> cancel() -> cancelled
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement.** Worker sets `set_cancel_check(lambda: self._is_cancelled_now(job.id))` (a non-consuming read) in `_invoke`'s try/finally.
- [ ] **Step 4: Full suite green.**

---

### Task 5: No approvals inside dispatched sub-runs for A2A jobs

**Files:** Modify `src/staffd/api.py` (`_run_subgraph`), `src/staffd/trust.py`, `src/staffd/staff/{ops,executor,researcher,post_ideator}.py` (the nodes that call `pending_from_tool_loop`); Test `tests/test_graph_routing.py`

**Interfaces:**
- `trust.in_subagent()` via a `ContextVar[bool]` set around `graph.invoke` in `_run_subgraph`.
- In nodes: `pending = pending_from_tool_loop(out)`; if `pending and trust.is_a2a() and trust.in_subagent()`: return `{**out, "result": "approval not available inside a dispatched sub-run; do the action in a top-level task"}` instead of `pending_approval`.

- [ ] **Step 1: Failing test** - graph with A2A origin set, a dispatch to executor, an approval tool: the sub-run returns the refusal text and no interrupt is raised for it.
- [ ] **Step 2: Verify failure.** - [ ] **Step 3: Implement.** - [ ] **Step 4: Full suite green.**
