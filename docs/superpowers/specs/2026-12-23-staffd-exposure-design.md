# staffd exposure - design notes

Status: **draft** - Approach 1 recommended, awaiting approval before the sectioned design.

Date: 2026-12-23

## Goal

Make staffd usable from more than the local operator: other apps on the Mac
(Claude Desktop/Code, Cursor), other agents on the LAN fleet (node-a, node-b),
and eventually remote clients. Document the endpoint for anything HTTP-capable.

## Current state (verified 2026-12-23)

- A2A adapter is live: `/.well-known/agent-card.json` + `POST /a2a` (JSON-RPC),
  plus `POST /a2a/stream` (SSE). Skills advertised: researcher, reviewer, drafter.
- Loopback only: uvicorn on `127.0.0.1:4700` (launchd `com.xnch.staffd`).
- Two-token split: `STAFFD_API_TOKEN` (operator REST routes) and
  `STAFFD_A2A_TOKEN` (`/a2a` only; rejected on `/resume`). `STAFFD_A2A_TOKEN` was
  added to `secrets.env` and staffd restarted; `scripts/a2a_smoke.py` round-trip
  completed (task 681e10cf9f49, TASK_STATE_COMPLETED with artifact).

## Decisions from brainstorming

| Question | Decision |
|---|---|
| Consumers | Local apps (Claude/Cursor) + LAN fleet agents + docs. Remote/internet deferred. |
| Remote mechanism | Deferred (Tailscale/SSH/Cloudflare considered; revisit later). |
| MCP facade scope | Full job lifecycle tools (not just send-and-await). |
| Approvals | Agent may resume approvals after the human says yes in conversation (facade holds operator token). |

## Approaches

### Approach 1 - Minimal-dependency, phased (recommended)

**Phase 1: MCP facade (stdio).** Thin MCP server in this repo
(`python -m staffd.mcp_facade`), hand-rolled JSON-RPC over stdio like the
existing MCP client (stdlib-first; no new deps). Talks to staffd's REST API
(operator token), not `/a2a`:

| MCP tool | staffd call |
|---|---|
| `submit_task(prompt, agent?)` | `POST /run` (background) |
| `get_task(job_id)` | `GET /jobs/{id}` |
| `list_tasks(status?)` | `GET /jobs` |
| `wait_for_task(job_id, timeout)` | poll `GET /jobs/{id}` |
| `cancel_task(job_id)` | `POST /jobs/{id}/cancel` |
| `resume_approval(job_id, yes/no)` | `POST /jobs/{id}/resume` |

One stdio server covers Claude Desktop, Claude Code, Cursor and opencode.

**Phase 2: LAN A2A.** Configurable bind host (`service.host`) + middleware
restricting non-loopback clients to `/a2a`, `/a2a/stream`,
`/.well-known/agent-card.json`, `/health`. Operator REST stays loopback-only
even when uvicorn listens wide. Agent-card URL becomes config-driven.
Known limit: plain HTTP on the LAN sends the bearer token in cleartext -
acceptable on a home LAN, revisit with TLS if remote access is un-deferred.

**Phase 3: Docs.** One `docs/EXPOSING-STAFFD.md`: curl/JSON-RPC examples,
MCP config snippets per app, exposure model and token map.

Pros: respects repo constraints (no new deps, suite stays green), one process,
least config surface. Cons: no TLS, MCP is stdio-only for now.

### Approach 2 - Heavier stack

Official `mcp` Python SDK with streamable-HTTP transport (LAN agents could use
MCP too) and Caddy in front of staffd for LAN exposure, proxying only A2A paths.

Pros: TLS available, cleaner network separation, MCP over HTTP. Cons: two new
dependencies (needs approval), second service to keep alive, more config for a
home LAN. Becomes attractive if remote access is un-deferred.

## Open questions

- Confirm Approach 1 vs 2.
- Phase 2 detail: exact middleware path allowlist and whether the agent card
  should advertise the LAN URL or stay relative.
- Can node-b (192.168.50.x behind node-a) route to the Mac at 192.168.1.11, or
  does LAN A2A only reach node-a? Verify before promising node-b access.
