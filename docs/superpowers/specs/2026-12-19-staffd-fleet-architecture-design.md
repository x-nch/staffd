# staffd Fleet Architecture - Design

Date: 2026-12-19
Status: approved (architecture A), pending implementation planning

## Context

staffd today is a single-process FastAPI + LangGraph service on the Mac
(`127.0.0.1:4700`, launchd `com.xnch.staffd`):

- supervisor routes between 6 roles (supervisor, ops, researcher, drafter,
  executor, reviewer) over a text-JSON tool protocol (max 2 tool rounds);
- all roles use one model endpoint (`llm-stack / ornith`, `127.0.0.1:8765`);
- tools run only on the Mac (allow-listed shell, web, workspace writes);
- jobs run only when an external caller POSTs `/run`; approvals use LangGraph
  `interrupt()` with drafts written as `pending approval`;
- no API auth, no metrics, no scheduler.

The fleet around it: Mac (interactive/dev host, 192.168.1.11), node-a
"gate7" (192.168.1.10 - monitoring, search, recon, build), node-b "xnch-core"
(192.168.50.2 - inference, RAG, agents). opencode agents exist on all three.

## Goal

Turn staffd from a local PoC into the durable "brain + scheduler + approval
gate" for the fleet, while the fleet provides "hands" and node-b provides
"inference".

## Approach decision

| | A. Central brain, thin hands (chosen) | B. Distributed workers | C. opencode-as-runtime |
|---|---|---|---|
| Shape | one staffd on the Mac; fleet via ssh tool | staffd worker per node with shared queue | staffd wraps `opencode serve` |
| Why | simplest, keeps graph/tests/permissions model | survives Mac sleep, true parallelism | least custom code |
| Why not now | Mac must be awake | 3 deployments to keep consistent | loses staffd's approval/permission model |

A is chosen. The fleet-exec tool is defined behind an interface so the backend
can later become B (queue-based workers) without changing roles.

## Architecture

### Components

1. **staffd core (Mac, launchd KeepAlive)**
   - API (`:4700`, loopback-only) with bearer-token auth.
   - Job store: SQLite WAL (`state/jobs.db`), checkpoints (`state/staffd.db`).
   - WorkerPool (existing), Supervisor graph (existing), 6 roster roles.
   - Scheduler: internal cron loop (new).
   - `/metrics` for Prometheus.

2. **ModelRouter (inference routing)**
   - `models.yaml` per role: ordered `primary -> fallback` chain
     (`provider`, `model`, `base_url`, `api_key_env`), plus per-endpoint
     capabilities: `supports_native_tools`, `context_limit`,
     `max_prompt_chars`, `cost_tier`.
   - Capability-aware assignment: each role declares its requirements
     (native tools?, prompt size, context). An endpoint that fails the check
     is skipped, never tried-then-timed-out.
   - **Local-model rule:** llm-stack models are assumed to have NO native
     tool calling. Staffd's text-JSON tool protocol (already implemented in
     `tool_loop.py`) is the default for them; native tool calling is opt-in
     per endpoint. Local endpoints also get a strict prompt budget - short
     per-role prompts, trimmed history, the existing 1024-token reply cap.
   - **opencode boundary:** opencode sessions (`:4096`/`:4097` dispatch)
     carry opencode's large system prompt plus plugins and must not be routed
     to small local models. staffd is the intended consumer of llm-stack;
     opencode keeps cloud/big models.
   - Health probe per endpoint (cheap `/v1/models` or `/health`), circuit
     breaker with cooldown, keep existing retry + message normalization.
   - Routing stays in staffd (explicit, testable), not hidden in a gateway.
   - Target endpoints: node-b `llm-stack :8765` (via tunnel), node-b
     `llama-server :8080`, cloud opencode models as last resort.

3. **FleetExec tool**
   - Interface: `fleet_exec(host, command, role)` -> stdout/stderr/exit code.
   - `host` in allowlist (`node-a`, `node-b`); `node-b` reached via
     `ssh -J x-nch@192.168.1.10 x-nch@192.168.50.2`.
   - Per-host command policy reusing `permissions.yaml` fnmatch allowlists;
     same forbidden-token checks; timeout + output cap.
   - Backend is swappable (`ssh` now, `queue` later) behind one protocol.

4. **Scheduler**
   - `schedule.yaml`: entries `{name, cron, agent, prompt, catch_up,
     misfire_policy, enabled}`.
   - Persists last-run per entry in jobs.db; catch-up policy for missed runs
     (e.g. after Mac sleep).
   - Migration: `cos-{briefing,inbox,evening-review,weekly-review}` systemd
     timers on node-b and CoS launchd schedules move here; launchd keeps only
     the KeepAlive runtime for staffd itself. One scheduler, one log trail.

5. **Hardening**
   - Bearer token from `~/.xnch/config/env/secrets.env`; reject unauthenticated.
   - `/metrics` (requests, latency, job counts by status, model errors,
     scheduler runs) scraped by Prometheus on node-a.
   - Log rotation, graceful shutdown, job retry with backoff, structured logs.
   - Native tool calling where the model supports it; text-JSON protocol kept
     for ornith-style models.
   - Tests for every new module; existing 91 tests stay green.

6. **Integrations**
   - Reuse existing MCP servers via `langchain-mcp-adapters` with staffd's own
     `mcp.yaml`: gmail/calendar, kit, linkedin (read-only), filesystem.
   - Read-only tools auto-allowed; send/create/update/delete actions always
     route through the approval gate.
   - Chat input/output stays via chat-bridge (Telegram/Signal -> `/run`).

### Data flow

```
telegram/chat -> chat-bridge -> staffd /run (auth)
scheduler ------------------> staffd /run (auth)
staffd: supervisor -> role node -> ModelRouter -> node-b inference
                     role tools: local shell | fleet_exec (ssh) | MCP
approvals: drafts/ pending -> /resume -> journal
results -> jobs.db + state/results/<job>.md -> chat reply / delivery flag
metrics: staffd /metrics -> Prometheus (node-a) -> Grafana/Alertmanager
```

### Deployment

- Mac: `com.xnch.staffd` launchd KeepAlive (only staffd runtime in launchd).
- node-b: inference endpoints only; no CoS timers after migration.
- node-a: Prometheus scrapes `192.168.1.11:4700/metrics`; fleet target.

## Error handling

- Model endpoint down: circuit breaker -> fallback chain -> job fails with
  explicit `ModelUnavailable`, retried per job policy.
- fleet_exec: ssh timeout -> job error with host + command recorded; no
  partial-output parsing.
- Scheduler: misfire policy (`skip` | `run_once` | `run_all`) per entry;
  failures logged as jobs with `agent` + schedule name.

## Security

- Loopback-only API + bearer token (defense in depth).
- Per-host + per-role command allowlists; no shell chaining (existing rule).
- MCP write actions require approval; external actions never auto-run.
- Secrets only from `secrets.env` (chmod 600), never in config files.

## Testing

- Unit: ModelRouter (failover, breaker), fleet_exec policy, scheduler
  (cron math, catch-up), auth.
- Integration: fake inference server + fake ssh; approval round-trip stays.
- Existing graph routing / tool loop / jobs / worker tests unchanged green.

## Phasing (each phase = its own plan)

1. Inference routing (ModelRouter, per-role chains, health/breaker).
2. Fleet execution (`fleet_exec`, host policies, ssh backend).
3. Durable scheduler (`schedule.yaml`, migration of cos-* timers).
4. Production hardening (auth, metrics, logs, retries) - can run in parallel.
5. Integrations (MCP adapter, mcp.yaml, approval mapping).

## Non-goals

- Replacing opencode on the fleet nodes.
- Distributed workers (approach B) - only if Mac sleep becomes a real problem.
- Multi-user auth or remote (non-loopback) exposure of staffd.
