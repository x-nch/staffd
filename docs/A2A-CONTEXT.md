# staffd - context brief for Gemini (target: A2A)

Paste this into Gemini. Goal: give it enough context to help drive staffd toward an
Agent2Agent (A2A) architecture without re-deriving the system from scratch.

## 1. What staffd is

staffd is a multi-agent "staff" service written in Python 3.13 (FastAPI + LangGraph),
living at `~/xnchSystems/staffd` on a Mac and listening on `127.0.0.1:4700` via launchd
(`com.xnch.staffd`, KeepAlive). It is the orchestration brain of a personal AI fleet: it
routes work to specialist agents, executes tools under a permission model, runs jobs
durably, schedules recurring work, and gates external actions behind human approval.
Test suite: 300 tests (`pytest`), all passing.

## 2. Fleet topology

| Host | Address | Role |
|---|---|---|
| Mac | 192.168.1.11 | interactive/dev host; staffd; opencode agents |
| node-a "gate7" | 192.168.1.10 | monitoring (Prometheus/Alertmanager/Grafana), SearXNG, SpiderFoot, build/test |
| node-b "xnch-core" | 192.168.50.2 (jump via node-a) | inference: llm-stack `:8765` (llama-server children, GGUF models), RAG, Qdrant, ctxd, MCP-adjacent services |

## 3. Core concepts

### Staff roles (the "agents")
Defined in `config/staff.yaml`, implemented under `src/staffd/staff/`:

| Role | Purpose |
|---|---|
| supervisor | routes a request to another role or FINISHes (no tools except skill loading / dispatch) |
| ops | allow-listed local shell checks + `fleet_exec` on the nodes |
| researcher | web search/fetch + MCP tools |
| drafter | writes drafts/briefings inside allowed write roots |
| executor | general bounded worker: shell + drafts + fleet + MCP |
| reviewer | read-only critique (APPROVE / CHANGES NEEDED) |
| post-ideator | dedicated workflow agent (digest file -> post ideas file) |

### Graph (`src/staffd/graph.py`)
`START -> (supervisor | direct_agent) -> staff node -> {supervisor | approval}`, `approval -> supervisor -> END`.
`direct_agent` lets a job addressed to one role bypass routing entirely.

### ModelRouter (`src/staffd/routing.py`)
Per-role ordered model chains with capability metadata (`native_tools`, `context_limit`,
`max_prompt_chars`, `cost_tier`), a health probe, and an in-memory circuit breaker
(3 failures / 60 s cooldown, half-open probe). Endpoints come from `config/models.yaml`;
local inference is llm-stack `http://127.0.0.1:8765` (OpenAI-style `/chat`).

### Tools
- Local shell: `run_shell` with per-role fnmatch allowlists, forbidden chaining/redirection
  tokens (incl. `..`), 60 s timeout, 8k output cap (`config/permissions.yaml`).
- Fleet: `fleet_exec(host, command, role)` over ssh with per-role host and command allowlists.
- MCP: stdio JSON-RPC client + registry (`src/staffd/mcp/`), servers from `config/mcp.yaml`
  (currently calendar, ddg, fetch, gmail = 28 tools). Every tool is classified
  `forbidden > read_only > approval`; LinkedIn send/connect shapes are always forbidden.
- Toolsets: `config/toolsets.yaml` (python entry points, templated bash tools, MCP refs)
  assigned per role; `POST /admin/reload` rebuilds without restart.
- Skills: `SKILL.md` directories loaded by the supervisor (`load_skill`), text-only.
- Dispatch: `dispatch_agent(agent, prompt)` runs another agent as an isolated subgraph
  (depth limit 2).

### Jobs & workers (`jobs.py`, `worker.py`)
SQLite-backed job store with legal state transitions (`queued/running/done/failed/
cancelled/awaiting_approval`), a thread WorkerPool (3 concurrent), retries with
exponential backoff, a watchdog enforcing the job timeout (abandons the slot), and a
drain-aware shutdown.

### Approvals (`approvals.py`)
An approval-classified tool raises `ApprovalRequired`; the graph routes to the approval
node, writes `drafts/<slug>.md` with `Status: pending approval`, and calls LangGraph
`interrupt()`. `POST /resume` (or `/jobs/{id}/resume`) with `yes` executes the tool exactly
once (an on-disk execution receipt prevents replays); anything else rejects it.

### Scheduler (`scheduler.py`)
`config/schedule.yaml` cron entries (skip / run_once / run_all, 10-run cap), state in
`state/scheduler.json`, backwards-clock safe, thread inside the API lifespan.

### API surface (`api.py`)
`/health` (exempt), and token-gated (when `STAFFD_API_TOKEN` is set):
`/run` (sync or background; `agent` selects direct entry), `/resume`, `/jobs`,
`/jobs/{id}`, `/jobs/{id}/{cancel,delivered,resume}`, `/schedule`, `/mcp`, `/metrics`,
`/admin/reload`. Auth fails closed unless `allow_unauthenticated: true` (current
loopback deployment). JSON structured logs rotate.

## 4. What A2A is (the target)

Agent2Agent (Google's A2A protocol) standardizes agent-to-agent interop over HTTP:
- **Agent Card** at `/.well-known/agent-card.json`: name, description, url, version,
  capabilities, skills, security schemes.
- **JSON-RPC 2.0** endpoint with methods `message/send`, `message/stream`,
  `tasks/get`, `tasks/cancel`, `tasks/resubscribe`, and push-notification config methods.
- **Task** lifecycle: `submitted -> working -> {input-required | completed | canceled | failed}`.
- **Messages/Parts** (text, file, data) and **Artifacts** as task outputs.
- Streaming via SSE; optional push notifications.

## 5. staffd <-> A2A mapping (the interesting part)

| A2A concept | staffd equivalent today | Gap |
|---|---|---|
| Agent Card | none | add `/.well-known/agent-card.json` (one card for staffd, or per staff role) |
| JSON-RPC endpoint | REST: `/run`, `/jobs/*` | add `/a2a` JSON-RPC adapter |
| message/send | `POST /run` (thread_id, message, mode, agent) | map message parts -> prompt text |
| Task | `Job` (id, thread_id, status, result_path, error) | map JobStatus -> A2A states |
| input-required | `awaiting_approval` + interrupt | needs a message/artifact carrying the approval request |
| tasks/get | `GET /jobs/{id}` | trivial |
| tasks/cancel | `POST /jobs/{id}/cancel` | trivial |
| message/stream, tasks/resubscribe | none (no job SSE) | implement SSE over job events |
| Artifacts | `result.md`, `drafts/*.md` on disk | add file parts pointing at result_path/draft_slug |
| Push notifications | none | optional later (could reuse the Alertmanager webhook idea) |
| Security schemes | bearer token | declare it in the Agent Card |

Recommended architecture: keep the graph/jobs/worker core untouched and add a thin **A2A
adapter layer** (`src/staffd/a2a/`) translating JSON-RPC <-> RunRequest/JobStore, with an
Agent Card generator that lists staff roles as skills (capability-derived from each
role's tools/permissions). The executor's `fleet_exec` could later become an A2A *client*
so staffd can call remote A2A agents on the nodes.

## 6. Constraints to respect

- No new dependencies unless approved; stdlib-first (a hand-rolled JSON-RPC/SSE layer is
  acceptable, like the MCP client).
- Approval and permission semantics must survive the adapter: an A2A task can never
  execute an approval-classified tool without a human decision.
- Auth: bearer token; never expose beyond loopback without it.
- Don't regress the 300-test suite; new modules need tests.

## 7. What we want from Gemini

A concrete A2A adoption design for staffd: Agent Card content, the JSON-RPC adapter
(task mapping table, error codes), streaming design for job events, and a phased
implementation plan that keeps the existing REST API working alongside A2A.
