# staffd A2A Phase 4 - A2A Client Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** staffd can call other A2A agents: a `a2a_delegate` tool (approval-classified, URL allow-list, untrusted output) built on a small A2A HTTP client.

**Architecture:** `src/staffd/a2a/client.py` (JSON-RPC over httpx: SendMessage + bounded GetTask poll). `src/staffd/tools/a2a_delegate.py` wraps it as a tool that raises `ApprovalRequired`. The approval node gains an "approved actions" map so a builtin tool can execute exactly once after a human yes (the MCP registry is one provider of that map; the A2A client is another).

**Tech Stack:** Python 3.13, httpx (already a dependency), pydantic, pytest.

**Spec:** `docs/superpowers/plans/2026-12-21-staffd-a2a-adoption.md` (Phase 4) + A2A 1.0 (provisional)

## Global Constraints

- Worktree `~/xnchSystems/staffd/.worktrees/a2a-adapter`; no git commits (AGENTS.md).
- No new dependencies (httpx is already used). Tests: `PYTHONPATH="$PWD/src" /Users/xnch/xnchSystems/staffd/.venv/bin/python -m pytest -q`.
- Remote output is UNTRUSTED text: it is returned as a tool observation and never parsed into tool calls, never executed, and truncated.
- The URL must be explicitly allow-listed (`a2a.delegate_urls`, default empty = delegation disabled).
- The tool is approval-classified: it always raises ApprovalRequired; it executes only after an affirmative resume, exactly once.

---

### Task 1: A2A HTTP client

**Files:** Create `src/staffd/a2a/client.py`; Test `tests/test_a2a_client.py`

**Interfaces:**

```python
class A2aClient:
    def __init__(self, url: str, token: str, *, client: httpx.Client | None = None,
                 timeout: float = 30.0) -> None: ...
    def send(self, text: str, *, skill: str | None = None,
             client_id: str = "staffd") -> dict: ...   # returns the task dict
    def wait(self, task_id: str, *, poll_s: float = 1.0,
             max_wait_s: float = 120.0) -> dict: ...    # bounded GetTask poll
```

- POSTs JSON-RPC `{"jsonrpc": "2.0", "id": <n>, "method": "SendMessage", "params": {...}}` with `A2A-Version: 1.0` and bearer auth.
- `wait` polls `GetTask` until a terminal or AUTH_REQUIRED state or the bound; returns the latest task.
- Errors (HTTP != 200, JSON-RPC error) raise `A2aClientError(RuntimeError)`; never retries indefinitely.

- [ ] Step 1: failing tests with `httpx.MockTransport` - send builds the right envelope (method, id, header, auth), returns the task; wait polls and stops on terminal; wait stops at max_wait; error responses raise.
- [ ] Steps 2-4: red -> implement -> green + full suite.

---

### Task 2: Approved-actions map in the approval node

**Files:** Modify `src/staffd/approvals.py`, `src/staffd/api.py`; Test `tests/test_approval_roundtrip.py`

**Interfaces:**

```python
ApprovedExecutor = Callable[[str, dict], str]   # (tool_name, arguments) -> output text

def approval_node(state, config) -> dict:
    # on affirmative resume: executor = config["configurable"].get("approved_actions")
    # run executor(tool, args) exactly once (receipt-guarded) when present;
    # fall back to mcp_registry.execute_approved as today
```

- `api.py` builds `approved_actions` as a small dispatcher: `a2a_delegate` -> the A2A client call; MCP tools -> the registry.

- [ ] Step 1: failing test - a fake `approved_actions` executor is called exactly once on yes (receipt still prevents a second call); rejection never calls it.
- [ ] Steps 2-4.

---

### Task 3: a2a_delegate tool

**Files:** Create `src/staffd/tools/a2a_delegate.py`; Modify `src/staffd/config.py` (`delegate_urls: list[str]` in A2aConfig); Test `tests/test_a2a_delegate.py`

**Interfaces:**

```python
def a2a_delegate_tool(allowed_urls: list[str]) -> BaseTool:
    # @tool a2a_delegate(url: str, message: str, skill: str = "") -> str
    # - url must be in allowed_urls (exact origin match) else return "delegation denied: <url> is not allow-listed"
    # - raises ApprovalRequired("a2a_delegate", {"url":..., "message":..., "skill":...})
```

- [ ] Step 1: failing tests - non-allowlisted URL returns the denial text without raising; allowlisted raises ApprovalRequired with the exact arguments.
- [ ] Steps 2-4.

---

### Task 4: Wire into executor + self-call integration test

**Files:** Modify `src/staffd/api.py`, `src/staffd/staff/executor.py`; Test `tests/test_a2a_delegate_flow.py`

- Executor tools gain `a2a_delegate` (built from `cfg.a2a.card.delegate_urls`).
- Integration test against OUR OWN A2A endpoint (a real remote agent): the app's ASGI transport serves both sides; a delegate to `http://test/a2a` with the A2A token executes only after approval and returns the remote task text as an observation; the remote text is not parsed into tool calls.
- Truncation test: remote output longer than the cap is truncated.

- [ ] Step 1: the integration tests. Step 2: implement. Step 3: full suite green.

---

### Task 5: Docs + real config

**Files:** Modify `README.md`, `config/staff.yaml` (commented delegate_urls example)

- [ ] Step 1: README A2A section: delegation is disabled by default, URL allow-list, approval requirement, untrusted-output rule, how to add a peer.
- [ ] Step 2: full suite green.
