# staffd planner node - Design

**Date:** 2026-12-23
**Status:** Draft - awaiting owner review
**Owner:** xnch
**Branch:** feat/staffd-spine

## Goal

Add a `planner` staff member to the supervisor graph: the roster's strategist. It
decomposes an ambiguous or multi-step request into an ordered, staff-assigned plan
before execution starts, so the supervisor routes steps instead of improvising from
the raw request.

## Context: roster evaluation

The 2026-12-23 agent-research report proposed six new agent types. Reconciled
against the live staff (`ROSTER = ops, researcher, drafter, executor, reviewer`,
plus the `post-ideator` and `assistant` entry nodes):

| Proposed | Disposition | Why |
|---|---|---|
| Architect / Strategist | **This spec - `planner` node** | Only genuine structural gap: no plan artifact exists. |
| Domain Expert (rotating) | Skills, not a node | `load_skill` + toolset tools already inject domain knowledge. |
| Communicator / Liaison | Covered | `assistant`, supervisor final answer, the chat bridge. |
| Automation / Maintainer | Scheduled direct runs | `scheduler.py` + launchd + maintainer prompts own recurrence. |
| Creative / Ideation | Skill / extend `post-ideator` | Ideation is a mode, not a pipeline stage. |
| Planner / Loop Orchestrator | Folded into `planner` | Long-running persistence is the scheduler's job. |

Rationale for one node and not six: each roster member costs a model role, routing
tests, and latency, and the supervisor runs on a small local model - routing
accuracy degrades as the roster grows.

## Non-goals

- No auto-execution of a plan outside the normal supervisor loop.
- No new graph state field: the plan travels in `messages` like any staff output.
- No parallel fan-out of plan steps (supervisor stays sequential).
- No changes to any existing node's behavior.
- No planner in the approval path: the planner never takes external actions.

## Design

### Node

`src/staffd/staff/planner.py`, modeled on `drafter.py`:

- `PROMPT`: "You are the planner staff member. Turn the request into a short
  ordered plan. Each step names exactly one staff member (ops, researcher,
  drafter, executor, reviewer) and its acceptance check. Resolve unknowns as
  explicit first steps. If the request is already single-step, say so in one
  line. Max 10 steps. Save the plan with write_draft and reply with it."
- Tools: `write_draft` (role `planner`) and `run_shell` (role `planner`,
  read-only allowlist). Toolset tools merge over the builtins via
  `merge_toolset_tools`, same as drafter/reviewer.
- `_validate`: mirrors drafter - `run_shell` requires role `planner`; `write_draft`
  requires slug, content, role `planner`, kind in `drafts`.
- Returns `run_tool_loop(...)` output unchanged; planner never raises approvals,
  so no `pending_approval` plumbing is needed.

### Supervisor routing

- `ROSTER` becomes `("ops", "researcher", "drafter", "executor", "reviewer", "planner")`.
- One routing sentence added to the supervisor prompt: "If the request is
  ambiguous, multi-step, or needs decomposition, choose planner first; then
  dispatch each step it names."
- `graph.py`: register the node, add `"planner": "planner"` to the supervisor
  route map, include it in the staff loop (`route_staff`), and in `entry_nodes`
  so a scheduled job can invoke it directly.

### Config

- `config/models.yaml`: role `planner` - `llm-stack` / `ornith`, 64k context,
  fallback `[supervisor-local]` (same shape as `researcher`).
- `config/staff.yaml`: `planner: {mission: "Decompose ambiguous or multi-step
  requests into an ordered staff-assigned plan.", model_role: planner}` -
  makes it dispatchable via `dispatch_agent` (subject to dispatch depth).
- `config/permissions.yaml`:
  - `write_roots: [~/.xnch/chief-of-staff/drafts]`
  - `shell_allow: [ls ~/.xnch/chief-of-staff*, cat ~/.xnch/chief-of-staff/tasks.md,
    cat ~/.xnch/chief-of-staff/commitments.md, cat ~/.xnch/chief-of-staff/inbox.md,
    git status*, git log --oneline*]`
  - `external: []`, no fleet hosts.

## Data flow

1. Supervisor receives the request, decides it is ambiguous/multi-step, routes to `planner`.
2. Planner reads the conversation (and optionally workspace files), writes the plan to
   `drafts/<slug>.md`, and replies with the plan text.
3. The plan lands in `messages`; the supervisor sees it and dispatches step 1 to the
   named staff member, then the next, until done.
4. Job result is the last substantive answer (`final_result` already handles this).

## Error handling

- Unknown tool name / invalid args: `run_tool_loop` returns the correction or a
  structured invalid-tool message - no new handling.
- `write_draft` permission denied: the tool error comes back as a Tool result and
  the planner can still answer in prose with the plan inline.
- Model failure: `invoke_with_resilience` retries and falls back - unchanged.

## Testing

- `tests/test_planner.py` (new, mirrors `test_drafter.py`): write_draft happy path,
  invalid tool call, toolset merge.
- `tests/test_graph_routing.py`: `test_supervisor_routes_to_planner_then_executor_then_finishes`
  - scripted supervisor `["planner", "executor", "FINISH"]`, scripted planner plan,
  scripted executor result; assert the plan appears in `messages` and the executor's
  output is the final result.
- `tests/test_permissions.py`: planner role can write to drafts, has no fleet access.
- Full suite green from `~/xnchSystems/staffd` (300+ tests).

## Rollout and verification

1. Implement + tests on `feat/staffd-spine` (no commit until asked).
2. Restart staffd (live service - owner approval first) and run one real request
   ("plan: add a healthcheck to the recon agent") through the console.
3. Confirm the plan file lands in `~/.xnch/chief-of-staff/drafts/` and the supervisor
   executes at least one step.

## Decisions

- Plans stay in `drafts/` only: a plan is a work-in-progress artifact until the owner
  approves it; promoting it to `briefings/` is a later, separate step. Revisit if
  planners start producing long-lived documents worth keeping.
