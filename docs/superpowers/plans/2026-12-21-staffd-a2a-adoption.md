# staffd A2A Adoption - Plan

Date: 2026-12-21
Status: draft for approval
Sources: `docs/A2A-CONTEXT.md` (staffd brief) + a Claude-drafted A2A 1.0 design, reviewed here
against the actual staffd code by the staffd chief-of-staff agent.

## Review of the drafted design

Overall: **sound direction, adopt it with corrections.** The decisions are right:
JSON-RPC-only thin adapter, A2A token must not resume approvals, narrowed tool ceiling
per origin, one card with role-derived skills, no supervisor in the A2A path.

### Approved decisions (with staffd-specific notes)

1. Adapter in `src/staffd/a2a/`, REST unchanged. Agreed - the graph/jobs core stays untouched.
2. `awaiting_approval` -> `TASK_STATE_AUTH_REQUIRED`; decision via `/jobs/{id}/resume`. Agreed,
   and it matches how the interrupt works today.
3. **The A2A credential must not work on `/resume` or `/jobs/{id}/resume`.** Agreed - this is
   the single most important security item. Today staffd has ONE token dependency
   (`require_token` reading `STAFFD_API_TOKEN`), so this requires a token split (Phase 0).
4. Narrow tool ceiling for A2A callers. Agreed - and note it is mandatory, not optional:
   the researcher role today receives the full MCP set (gmail, calendar included), so
   without a ceiling an A2A caller could read mail.
5. One Agent Card, roles as skills from an explicit `a2a_exposed` config list. Agreed.

### Verify items - answered from the code

| Question | Answer today | Consequence |
|---|---|---|
| Can a cancelled/timed-out worker still call tools? | **Yes.** `cancel()` only sets a marker; the graph invocation is not interrupted and the tool loop never checks the marker. The timeout watchdog frees the slot but the stuck thread also keeps running. | A2A `CancelTask` must be honest: cancel the job, reject a pending approval, and add a pre-tool-call state check (contextvar) before claiming tools stop. |
| Can a retried job repeat a side effect? | **Narrow window only.** Retries re-invoke on the same thread; LangGraph resumes from the last checkpoint, so completed tool side effects are not re-run - unless the process died between the effect and the checkpoint. MCP approvals are protected by an execution receipt; other tools are not. | Document at-least-once for non-approval tools; keep retries off for A2A-origin jobs initially (simplest honest guarantee). |
| What state follows a rejected approval? | **done** with `result: "rejected: <action>"`, `pending_approval` cleared, graph continues to supervisor -> FINISH. | The design's mapping is correct; the task result text must say it was rejected.
| Do approvals inside dispatched subagents interrupt and resume correctly? | **No.** A sub-run interrupt is surfaced as a text message; the sub-thread is orphaned and cannot be resumed. | Phase 0 must block approval-classified tools inside `dispatch_agent` sub-runs for A2A jobs (or block dispatch entirely for A2A until fixed). |

### Corrections / flags

- **Spec names must be re-validated.** The "0.3 -> 1.0" renames (`SendMessage`, `GetTask`,
  `TASK_STATE_*`, `supportedInterfaces`, `A2A-Version` header) are plausible but neither the
  drafted design nor I can guarantee them from memory - check them against the official A2A
  1.0 spec before implementation. Treat the error-code numbers the same way.
- **Concurrency on one thread.** The design says "verify what concurrent runs on one LangGraph
  thread do today". They share one SQLite checkpointer: concurrent runs on one thread can
  interleave state. The adapter must enforce one active job per context (it plans to anyway).
- **`securityRequirements` card shape** in the example is unverified against the spec.
- **Agent Card contains no hosts/tools/paths** - good; it names the interface URL only.

## Phase plan

### Phase 0 - Safety (must land before anything is exposed)

| # | Task | Acceptance |
|---|---|---|
| 0.1 | Token split: `require_token` (operator) vs `require_a2a_token` (A2A), separate env vars (`STAFFD_API_TOKEN`, `STAFFD_A2A_TOKEN`), A2A routes never accept the operator token and vice versa; `/resume` and `/jobs/{id}/resume` reject the A2A token | tests: A2A token -> 401/403 on resume; operator token works |
| 0.2 | Origin + client tagging on jobs (`origin=a2a:<client>`), stored in JobStore | job row shows it |
| 0.3 | Tool ceiling: a per-job `allowed_mcp_tools` / `denied_tool_classes` carried in the graph config (contextvar) and checked in the MCP registry, fleet tool and shell tool before execution, including inside `dispatch_agent` subgraphs | an A2A job attempting gmail/shell/fleet gets a permission-denied observation |
| 0.4 | Cancellation honesty: pre-tool-call job-state check; `CancelTask` rejects a pending approval so it can never execute afterwards | a cancelled job executes no further tools (tested) |
| 0.5 | Block approval-classified tools inside dispatched sub-runs for A2A jobs | test: sub-run approval is refused with an explicit message |

### Phase 1 - Core A2A (non-streaming)

Modules: `a2a/card.py`, `a2a/rpc.py`, `a2a/mapping.py`, `a2a/errors.py`.

| # | Task | Acceptance |
|---|---|---|
| 1.1 | Agent Card at `/.well-known/agent-card.json` (no token), generated from `a2a_exposed` in staff config | card validates against A2A 1.0 schema |
| 1.2 | JSON-RPC envelope at `POST /a2a`: version check (`A2A-Version: 1.0`), bearer auth, dispatch, error mapping | unit tests per error code |
| 1.3 | `SendMessage` -> job create (direct role entry, contextId=`a2a-<uuid>` thread, skill from metadata, text parts only, size cap), `returnImmediately` support | sample client completes a researcher task |
| 1.4 | `GetTask`, `ListTasks` (client-scoped, cursor, newest first), `CancelTask` | cross-client access returns task-not-found |
| 1.5 | State mapping (`queued->SUBMITTED`, `running->WORKING`, `awaiting_approval->AUTH_REQUIRED`, `done->COMPLETED`, `failed->FAILED`, `cancelled->CANCELED`) + approval status message (tool name + draft slug, no arguments) | approval flow test: task -> AUTH_REQUIRED -> operator resume -> COMPLETED |
| 1.6 | Dedupe `(client, messageId) -> job` in SQLite | retried send returns the same task |
| 1.7 | Artifacts: `result.md` inline as a text part (`text/markdown`) | result visible to the client |

### Phase 2 - Streaming

`job_events` table written in the same transaction as state changes; SSE tail by seq;
`SendStreamingMessage` + `SubscribeToTask`; first event is a task snapshot read with the
latest seq in one transaction; keepalive comments; bounded concurrent streams; disconnect
never cancels the job; result as one final artifact (`lastChunk: true`).

### Phase 3 - Wider skills

Expose more roles one at a time (drafter next). For each: approve, reject, cancel and
restart tests that prove at-most-once execution.

### Phase 4 - A2A client

New `a2a_delegate` tool (approval-classified, URL allow-list, remote output treated as
untrusted). Requires a real remote A2A agent to call. `fleet_exec` stays as-is.

## Constraints

- No new dependencies (stdlib JSON-RPC/SSE, like the MCP client).
- Loopback only; wider exposure needs TLS.
- The current 300-test suite must stay green; every new module gets tests.
- Never expose a path, host or tool name in the Agent Card.
