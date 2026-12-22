# staffd A2A Phase 1 - Core Adapter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A working non-streaming A2A endpoint: Agent Card, JSON-RPC envelope with version/auth/error mapping, SendMessage/GetTask/ListTasks/CancelTask, task state mapping with approval messages, send dedupe, and inline artifacts.

**Architecture:** New package `src/staffd/a2a/`: `card.py` (Agent Card from config), `errors.py` (A2A error codes), `mapping.py` (Job -> Task), `rpc.py` (envelope, version, auth, dispatch). Routes mount on the existing FastAPI app in `api.py`. REST stays untouched.

**Tech Stack:** Python 3.13, FastAPI, pydantic, SQLite (JobStore), pytest.

**Spec:** `docs/superpowers/plans/2026-12-21-staffd-a2a-adoption.md` (reviewed design) + A2A 1.0 (re-validate exact wire names while implementing)

## Global Constraints

- Work in the worktree `~/xnchSystems/staffd/.worktrees/a2a-adapter` (branch `a2a-adapter`); no git commits (AGENTS.md).
- No new dependencies.
- Loopback only; A2A routes require the A2A token (require_a2a_token from Phase 0) - never the operator token.
- A2A-created jobs carry `origin = a2a:<client>` so the Phase 0 ceiling applies.
- Text parts only; file/data parts -> error -32005.
- Never expose paths, hosts or tool names in the Agent Card.
- Existing 328 tests stay green.
- Tests: `PYTHONPATH="$PWD/src" /Users/xnch/xnchSystems/staffd/.venv/bin/python -m pytest -q` from the worktree.

## A2A 1.0 wire facts to re-validate (do not trust from memory)

Method names (`SendMessage`, `GetTask`, `ListTasks`, `CancelTask`), task state enum (`TASK_STATE_*`), Agent Card fields (`supportedInterfaces`, `securitySchemes`, `securityRequirements`), the `A2A-Version` header rule, and the error-code numbers. If the official spec contradicts this plan, the spec wins - adjust the tests and the ledger.

---

### Task 1: A2A config block

**Files:** Modify `src/staffd/config.py`; Test `tests/test_config.py`

**Interfaces:**

```python
class A2aConfig(BaseModel):
    exposed_skills: list[str] = Field(default_factory=lambda: ["researcher", "reviewer"])
    default_skill: str = "researcher"
    card_name: str = "staffd"
    card_description: str = "Research and read-only review agents."
    card_version: str = "0.1.0"
    public_url: str = "http://127.0.0.1:4700/a2a"
    max_text_chars: int = 20000
```

`AppConfig` already has `a2a: A2aPolicy` for the ceiling; add `a2a_card: A2aConfig` (separate key `card:` under the existing `a2a:` section in staff.yaml: `a2a: {allowed_mcp_tools: ..., card: {...}}` - simplest: extend `A2aPolicy` with a nested `card: A2aConfig = Field(default_factory=A2aConfig)`).

- [ ] Step 1: failing test parsing `a2a: {card: {exposed_skills: [researcher]}}` from staff.yaml.
- [ ] Step 2: verify failure. Step 3: implement. Step 4: pass.

---

### Task 2: A2A error types + JSON-RPC envelope

**Files:** Create `src/staffd/a2a/__init__.py`, `src/staffd/a2a/errors.py`, `src/staffd/a2a/rpc.py`; Test `tests/test_a2a_rpc.py`

**Interfaces:**

```python
class A2aError(Exception):
    code: int
    message: str
    def __init__(self, code: int, message: str) -> None: ...

PARSE_ERROR = -32700; INVALID_REQUEST = -32600; METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602; INTERNAL = -32603; TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002; PUSH_NOT_SUPPORTED = -32003
UNSUPPORTED_OPERATION = -32004; CONTENT_TYPE_NOT_SUPPORTED = -32005
VERSION_NOT_SUPPORTED = -32009

def handle_rpc(body: dict, dispatch: Callable[[str, dict], dict], *, version: str | None) -> dict: ...
```

`handle_rpc` validates: JSON object with `jsonrpc == "2.0"`, string `method`, `params` dict (default {}), `id` present. Version check first: `version != "1.0"` -> -32009. Unknown method -> -32601. Exceptions: `A2aError` -> its code; anything else -> -32603 (log, no stack trace in reply). Success: `{"jsonrpc": "2.0", "id": id, "result": result}`.

- [ ] Step 1: failing tests (bad envelope variants, version error, unknown method, internal error masking, success shape).
- [ ] Steps 2-4: red -> implement -> green.

---

### Task 3: Task mapping

**Files:** Create `src/staffd/a2a/mapping.py`; Test `tests/test_a2a_mapping.py`

**Interfaces:**

```python
def to_task(job: Job, *, context_id: str | None = None) -> dict: ...
# {"id": job.id, "contextId": context_id or job.thread_id,
#  "status": {"state": "<TASK_STATE_*>", "message": {...} | omitted, "timestamp": iso},
#  "artifacts": [artifact] (terminal done only),
#  "metadata": {"origin": job.origin}}

STATE = {queued: "TASK_STATE_SUBMITTED", running: "TASK_STATE_WORKING",
         awaiting_approval: "TASK_STATE_AUTH_REQUIRED", done: "TASK_STATE_COMPLETED",
         failed: "TASK_STATE_FAILED", cancelled: "TASK_STATE_CANCELED"}
```

- `queued` maps to SUBMITTED only if the job has never run (attempt == 0); a queued job after a failure maps to WORKING. Job model may lack an attempt field - if so, map queued -> SUBMITTED and note it.
- `awaiting_approval` message text: `"Approval required for <tool> (draft: <slug>). A human must decide on the staffd host."` - never the arguments.
- `done` artifact: text part with `text` = the result file content (read only `result_path` recorded on the job), `metadata: {"mimeType": "text/markdown"}`, `artifactId: f"{job.id}-result"`.
- `failed`/`cancelled`: status message with the error (no paths).

- [ ] Step 1: failing tests for every state row + the approval message + artifact presence only for done.
- [ ] Steps 2-4.

---

### Task 4: Agent Card

**Files:** Create `src/staffd/a2a/card.py`; Modify `src/staffd/api.py`; Test `tests/test_a2a_card.py`

**Interfaces:**

```python
def agent_card(cfg: A2aConfig) -> dict: ...
```

The card from the reviewed design, with skills generated from `cfg.exposed_skills` (id/name/description per role from a static table in card.py), `supportedInterfaces` using `cfg.public_url`, `capabilities: {streaming: false, pushNotifications: false}`, bearer `securitySchemes`/`securityRequirements`, `defaultInputModes: ["text/plain"]`, `defaultOutputModes: ["text/markdown"]`.

Route: `GET /.well-known/agent-card.json` - no token, `Cache-Control: no-store`.

- [ ] Step 1: failing tests - card validates against a minimal shape test (required keys present, no host/tool/path leaked beyond the interface URL, skills match exposed_skills), route returns 200 without a token.
- [ ] Steps 2-4.

---

### Task 5: SendMessage (job creation, direct entry, dedupe)

**Files:** Modify `src/staffd/a2a/rpc.py`, `src/staffd/api.py`, `src/staffd/jobs.py`; Test `tests/test_a2a_send.py`

**Interfaces:**

```python
# rpc.py
def send_message(params: dict, *, store: JobStore, pool: WorkerPool, cfg: AppConfig, client: str) -> dict: ...
# api.py route
@app.post("/a2a", dependencies=[Depends(require_a2a_token)])
def a2a_endpoint(request: Request, body: dict): ...
```

Rules:
- `params["message"]` = {messageId, role: "user", parts: [...]}; text parts joined with "\n", capped at `cfg.a2a.card.max_text_chars` (excess -> -32602).
- Non-text part -> -32005.
- `contextId` absent -> new `a2a-<uuid4>`; present -> must exist (a thread with at least one job) else -32602.
- Skill: `message.metadata.skill` or `cfg.a2a.card.default_skill`; must be in `exposed_skills` else -32602.
- One active job per context: if any job for the thread is queued/running/awaiting_approval -> -32602 ("context busy").
- Dedupe: new `JobStore` table `a2a_messages (client TEXT, message_id TEXT, job_id TEXT, PRIMARY KEY (client, message_id))`; on repeat return the stored job's task.
- Job: `store.create(thread_id=context_id, agent=skill, prompt=text, origin=a2a_origin(client))`; `pool.submit(job)`.
- `configuration.returnImmediately` true -> return the task snapshot; false (default) -> poll the store up to a bounded wait (e.g. 120 s) for a terminal/awaiting state, then return the snapshot.
- Client identity: derived from the token identity - since there is one A2A token, use `client = "a2a"` unless `params["metadata"]["clientId"]` is given (validated `[a-z0-9-]{1,32}`). Document this.

- [ ] Step 1: failing tests (happy path creates + submits; dedupe returns same task; busy context rejected; unknown skill/context rejected; non-text part rejected; size cap; returnImmediately vs wait).
- [ ] Steps 2-4.

---

### Task 6: GetTask / ListTasks / CancelTask

**Files:** Modify `src/staffd/a2a/rpc.py`, `src/staffd/jobs.py`; Test `tests/test_a2a_tasks.py`

- GetTask: `params.id` -> job; missing or `origin != a2a_origin(client)` -> -32001.
- ListTasks: `store.list(origin=a2a_origin(client))`, newest first, `pageSize` (default 50, max 100) + `pageToken` = job id cursor (`WHERE id > ?` style or `created_at` cursor); result `{"tasks": [...], "nextPageToken": ...}`.
- CancelTask: own job only (-32001 otherwise); terminal -> -32002; else `pool.cancel(job.id)` (Phase 0 makes this also reject a pending approval); return the updated task.

- [ ] Step 1: failing tests per rule incl. cross-client access returning -32001. Steps 2-4.

---

### Task 7: Docs + live sample client

**Files:** Modify `README.md`; Create `scripts/a2a_smoke.py`

- `scripts/a2a_smoke.py`: a stdlib client that sends a message, polls GetTask, prints the task JSON (uses STAFFD_A2A_TOKEN from env - never takes the token as an argument).
- README "A2A" section: card URL, /a2a endpoint, token split, error codes, state mapping, what is not supported yet (streaming, push, file parts), and the smoke script usage.
- [ ] Full suite green.
