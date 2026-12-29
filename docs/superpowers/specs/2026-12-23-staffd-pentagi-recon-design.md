# staffd PentAGI recon agent - Design

**Date:** 2026-12-23
**Status:** Draft - awaiting owner review
**Owner:** xnch
**Base branch:** feat/staffd-spine

## Goal

Add a `recon` staff member to staffd that can drive PentAGI (the autonomous
pentest framework running on node-b) through its REST API: launch a flow for a
target and objective, monitor it, and pull the result into the node-b evidence
store. Every launch is gated by a target registry and an explicit human
approval.

## Context

- PentAGI (`vxcontrol/pentagi`) is installed on node-b at `~/recon/pentagi`,
  running in Docker, UI/API bound to `127.0.0.1:8443`. It has full REST and
  GraphQL APIs behind Bearer-token auth (tokens are created in its UI under
  Settings -> PentAGI API).
- Relevant REST surface (from `backend/pkg/server/router.go`, base `/api/v1`):
  - `POST /flows` - create a flow (`input`, `provider`, optional `functions`,
    `resource_ids`).
  - `GET /flows`, `GET /flows/:flowID`, `GET /flows/:flowID/graph`.
  - `PUT /flows/:flowID` - `PatchFlow` with `action` in
    `stop | finish | input | rename | report`.
  - `GET /flows/:flowID/tasks`, `/tasks/:taskID`, `/tasks/:taskID/subtasks`,
    `/toolcalls`, `/containers`, `/files`.
  - Flow statuses: `created`, `running`, `waiting`, `finished`, `failed`.
- The Mac reaches node-b through the existing autossh job
  `com.xnch.node-b-tunnel`, which currently forwards 8765, 8000 and 8888. It
  does not forward 8443 yet.
- staffd models staff as LangGraph nodes (`ops`, `researcher`, `drafter`,
  `executor`, `reviewer`, `planner`) with YAML config for models, permissions
  and toolsets. The `planner` node (2026-12-23) is the closest precedent.
- The `recon-ops` skill already documents the recon stack and lists PentAGI as
  a service; a recon agent exists on the opencode side. This design adds the
  staffd-side driver.

## Non-goals

- No PentAGI GraphQL API use in the first slice; REST only.
- No management of PentAGI providers, targets, settings or users.
- No assistant-chat proxy to PentAGI.
- No writes to the CoS workspace beyond the approval draft.
- No changes to PentAGI's own configuration or containers.
- No auto-launch, even on registered targets.

## Design

### Components

**`src/staffd/tools/pentagi.py`** (new) - the only code that talks to PentAGI.

Client:

- `httpx.Client` with `base_url` from config
  (`pentagi.base_url`, default `https://127.0.0.1:8443`), short timeout
  (10-20 s; flow execution is server-side), TLS verified against the
  docker-ssl CA copied to `~/.xnch/config/pentagi-ca.crt`.
- Bearer token from `PENTAGI_API_TOKEN` (secrets.env -> launchd env). Never
  logged, never written to the workspace, never echoed in tool output.

Tools (LangChain `@tool`, text output, never raise through the graph):

| Tool | API | Class |
|---|---|---|
| `pentagi_list_flows(limit=20)` | `GET /flows` | read-only |
| `pentagi_get_flow(flow_id)` | `GET /flows/:id` | read-only |
| `pentagi_start_flow(target, objective, provider=None)` | registry check, then `ApprovalRequired`; on resume `POST /flows` | approval |
| `pentagi_stop_flow(flow_id)` | `ApprovalRequired`; on resume `PUT /flows/:id {action: "stop"}` | approval |
| `pentagi_pull_report(flow_id, slug=None)` | `PUT /flows/:id {action: "report"}` (fallback: compose from tasks/subtasks/toolcalls), write evidence to node-b | read-only on target, writes evidence |

`pentagi_start_flow` arguments after approval are exactly the ones shown in
the draft: `{"target": ..., "objective": ..., "provider": ...}`; `provider`
defaults to `pentagi.provider` from `staff.yaml` when the model omits it. The
tool builds PentAGI's `input` as a scoped prompt containing the target, the
objective, and the authorization basis from the registry.

**Target registry** - `~/.xnch/chief-of-staff/state/pentagi-targets.yaml`:

```yaml
targets:
  - target: x-nch.com          # hostname, explicit subdomain, or CIDR
    basis: owned               # owned | authorized | lab | other
    note: "xnch-operated"
    added: 2026-12-23
```

- Normalization: strip scheme/port/path, lowercase, IDNA for hostnames.
- Matching: exact host, explicitly listed subdomain, or `ipaddress` CIDR
  membership. No wildcard matching by default.
- Missing or malformed registry: launches are refused (fail closed).
- Editing the registry is a local file edit; it does not bypass the approval
  gate.

**`src/staffd/staff/recon.py`** (new node), modeled on `planner.py`:

- `PROMPT`: the recon operator. Verify the target is in the registry before
  proposing a launch; state target, objective and scope; use the pentagi
  tools; poll with `pentagi_get_flow`; pull results with
  `pentagi_pull_report`; never contact the target directly, never enter
  credentials, never exfiltrate; report the flow id and evidence path.
- Builtins: none beyond what the toolset provides. No `write_draft` (the
  approval node writes the draft itself). Toolsets merge via
  `merge_toolset_tools`, same as planner.
- `_validate`: passes through toolset tools; rejects unknown builtins.

**Wiring edits:**

- `supervisor.py`: `ROSTER` gains `recon`; one routing sentence ("For
  PentAGI / recon / pentest work on a target, choose recon").
- `graph.py`: register the node, add `"recon": "recon"` to the route map,
  include it in `route_staff` and `entry_nodes`.
- `config/staff.yaml`: `recon: {mission: "Drive PentAGI for recon/pentest flows on registered targets.", model_role: recon}` plus a `pentagi:` block
  (`base_url`, `provider`, `evidence_root`).
- `config/models.yaml`: role `recon` -> `llm-stack` / `ornith`, 64k,
  fallback `[supervisor-local]`.
- `config/permissions.yaml`: role `recon` - `shell_allow: []`,
  `write_roots: []`, `external: []`, no fleet entry. The recon node gets no
  shell tool at all: the ssh evidence write lives inside the trusted
  `pentagi_pull_report` tool (fixed argv, stdin data, sanitized slug under a
  fixed root), so there is no model-composed shell path to constrain.
- `config/toolsets.yaml`: `pentagi` toolset listing the Python tool refs and
  assigning it to role `recon`.
- `api.py::_approved_action`: after the `a2a_delegate` branch, execute an
  approved call against a toolset tool when the name resolves there (the
  tools are already in `app.state.toolset_tools`); MCP registry stays the
  fallback.

**Ops change:** add `-L 8443:127.0.0.1:8443` to
`~/Library/LaunchAgents/com.xnch.node-b-tunnel.plist` and reload it
(`launchctl`). Local action, no approval class.

### Data flow

1. Supervisor routes a request (e.g. "recon x-nch.com with PentAGI") to
   `recon`.
2. `recon` resolves target + objective, calls `pentagi_start_flow`.
3. The tool checks the registry:
   - not registered -> plain refusal text, no approval record;
   - registered -> `ApprovalRequired` with the exact arguments.
4. `run_tool_loop` maps that to `pending_approval`; the approval node writes
   `drafts/<slug>.md` (target, objective, provider, basis, API call) and
   interrupts. The job parks at `awaiting_approval`.
5. Human approves -> resume -> `_approved_action` executes the tool ->
   `POST /api/v1/flows` -> the flow id is returned into messages.
6. `recon` polls `pentagi_get_flow` while the job is alive. A flow can
   outlive the 30-minute worker timeout: the flow id is the durable handle,
   and a later run or scheduled job resumes polling.
7. On `finished` (or `failed`), `pentagi_pull_report` writes evidence to
   node-b `~/recon/results/<slug>/findings.md` (the report text) and
   `raw/flow-<id>.json` (flow + tasks dump), and `recon` replies with flow
   id, status and path.

### Safety

- Two gates: registry match (code-enforced) and per-launch human approval.
- Registry entries record their basis; the approval draft shows it.
- Approval is per action: one launch per yes, no batching; the
  `state/approvals/<slug>.executed` receipt blocks double execution on a
  crashed resume.
- `stop_flow` is also approval-classified; additionally a human can always
  stop a flow in PentAGI's UI.
- Evidence writes: sanitized slug, fixed argv, data on stdin; the model never
  composes that shell.
- Token handling as above; `secrets.env` is chmod 600 and gitignored.

## Error handling

- PentAGI unreachable (tunnel down, connection error, 5xx): tool returns
  `pentagi unavailable (<reason>)`, like `web.py`.
- 401/403: "token invalid or missing - recreate it in PentAGI Settings ->
  API".
- Registry missing/invalid: refuse launches with a clear message.
- Approval denied: draft marked `rejected`, tool call never executed.
- Flow `failed`: pull whatever evidence exists, report the failure.
- Slug collision: suffix the flow id.
- Model failure: existing `invoke_with_resilience` behavior.

## Testing

- Unit (`tests/test_pentagi_tools.py`): httpx.MockTransport; list/get,
  start payload, stop, report pull; 401 and 5xx; registry accept/refuse
  (hostname, subdomain, CIDR, unregistered, malformed); slug sanitization and
  collision; mocked subprocess argv for evidence writes.
- Approval roundtrip (`tests/test_approval_roundtrip.py`): a toolset tool
  raises `ApprovalRequired`, job parks, approve executes once, receipt blocks
  a second execution.
- Wiring: toolset resolves; `ROSTER`/graph include `recon`; recon permissions
  have no CoS write roots.
- Live smoke after deploy: tunnel up; `list_flows` read-only; one approved
  flow on `x-nch.com` with a passive-recon objective; verify monitoring,
  report pull and evidence on node-b; then prove an unregistered target is
  refused without an approval prompt.

## Rollout

1. Extend the tunnel plist and reload.
2. Create the PentAGI API token in its UI; put `PENTAGI_API_TOKEN` in
   `secrets.env` and the staffd launchd env.
3. Implement code + config + wiring; tests green.
4. Restart staffd (deploy) - approval as usual.
5. Live smoke (launch itself goes through the approval gate).
6. Append a PentAGI section to the `recon-ops` skill.

Repo stays uncommitted unless the owner asks.

## Open questions

- The exact PentAGI `provider` name configured in this install (read from its
  settings at implementation; becomes `pentagi.provider`).
- Semantics of `PUT /flows/:id {action: "report"}` in this PentAGI version
  (returns a report artifact vs. marks a report task); fallback is composing
  the evidence from tasks/subtasks/toolcalls.
- Whether the docker-ssl CA is the right trust anchor for the API cert
  (verify at implementation; loopback-only fallback is `verify=False` with a
  note).
