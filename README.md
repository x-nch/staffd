# staffd

Staff daemon: a small fleet of role-based agents (supervisor, supervisor-local,
ops, researcher, drafter, executor, reviewer) backed by configurable chat
models.

## Model routing

`config/models.yaml` maps each role name to a `ModelSpec`. A role is resolved
into a **chain**: the router starts at the requested role and walks its
`fallback` entries breadth-first (plain queue order), appending every
role that fits the request. `fallback` accepts a single role name or a list, so
chains can be nested, e.g. `fallback: [supervisor-local]`. The first entry in
the chain is the preferred endpoint; later entries are failover candidates.
Duplicate roles - and roles that alias the same endpoint - are visited once,
and every role must keep at least one reachable entry in its chain.

Each endpoint declares its own `capabilities`:

| Field | Meaning |
|---|---|
| `native_tools` | Endpoint can call tools natively (otherwise tool calls are emulated) |
| `context_limit` | Total context window, in tokens |
| `max_prompt_chars` | Largest prompt (characters) the router will send |
| `cost_tier` | Relative cost rank (0 = free/local) |

A role declares what it needs in `requires`:

| Field | Meaning |
|---|---|
| `native_tools` | Only route to endpoints with native tool support |
| `min_context` | Minimum `context_limit` the endpoint must provide |

Entries that are too small, lack a required API key, or sit behind an open
circuit are skipped when building the chain.

**Circuit breaker.** Failures are tracked per endpoint key
(`provider:base_url:model`). After **3 failures** the breaker opens and the
endpoint is skipped for a **60 s cooldown**; after the cooldown it is half-open,
and a single success closes it and resets the counter.

**Local-model rule.** Local inference goes through the `llm-stack` provider and
is probed at `GET {base_url}/health`. From the Mac the only reachable chat
endpoint is llm-stack at `http://127.0.0.1:8765`. node-b's llama-server (`:8080`)
is not tunneled to the Mac, so do not add it as a live endpoint - leave it
commented out in `models.yaml` until a tunnel exists.

## Agentic mode

Agentic work runs as one supervisor plus two agent slots, sized to llm-stack's
three concurrent generations:

| Slot | Model | Context | Count | KV cache |
|---|---|---|---|---|
| Supervisor | `qwen3-14b` | 64k | 1 | |
| Agent slots (`ops`, `executor`) | `ornith` | 32k each | 2 | |
| **Total** | | | 3 | ~3.6 GB (~1.8 GB headroom) |

`config/models.yaml` routes `ops` and `executor` to `ornith` (context_limit
32768) and keeps the supervisor on `qwen3-14b` (65536).

The node-b llm-stack configuration this assumes is planned but **not applied
yet**: ornith with `parallel: 2` over a 64k total context (32k per slot), and
`max_concurrent_gen: 3` so the supervisor and both agent slots can generate at
once. Applying it (`stack1.yaml` and `constraints.yaml`) restarts llm-stack and
is a separate step that needs explicit approval.

## Fleet execution

The `ops` and `executor` staff can run allow-listed commands on the xnch nodes
over ssh with the `fleet_exec` tool (`{host, command, role}`). The host map and
the per-role command policy both live in `config/permissions.yaml`.

**Host map** (`hosts.defaults`):

| Host | Address | Notes |
|---|---|---|
| `node-a` | `192.168.1.10` | user defaults to `x-nch` |
| `node-b` | `192.168.50.2` | reached via jump host `x-nch@192.168.1.10` |

`hosts.roles` decides which hosts each role may target - a host must be both
defined in `defaults` and listed for the role:

| Role | Allowed hosts |
|---|---|
| `ops` | `node-a`, `node-b` |
| `executor` | `node-a`, `node-b` |

**Per-role policy** (`roles.<role>.fleet.shell_allow`, separate from the local
`shell_allow`):

- `ops` - read-only health checks: `df -h*`, `uptime*`, `free -h*`,
  `systemctl status *`, `docker ps*`, `git status*`.
- `executor` - read-only inspection: `git status*`, `git log --oneline*`, `ls *`.

**Safety rules:**

- **Allowlist.** A command runs only if it matches one of the role's
  `fleet.shell_allow` glob patterns (fnmatch against the whole command).
- **No chaining.** Commands containing `;`, `&`, `|`, backticks, `$(`, `>`, `<`,
  `\`, newlines, `rm ` or `--output` are rejected before the allowlist check.
- **Timeout.** Each ssh call is capped (30 s by default); a timeout returns
  `timeout after Ns on <host>` instead of hanging.
- **Output cap.** Output is truncated at 8,000 characters (marked
  `[truncated]`).
- ssh runs with `BatchMode=yes` and `ConnectTimeout=8`, so it never prompts for
  a password.

**Adding a host.** Add an entry under `hosts.defaults` (`address`, optional
`user`, optional `jump`) and list the host name under `hosts.roles.<role>`.

**Adding a command.** Add a narrow glob pattern to
`roles.<role>.fleet.shell_allow` - prefer exact subcommands and arguments over
broad wildcards, and remember the pattern must match the entire command string.

## Scheduler

`config/schedule.yaml` lists recurring jobs. staffd ticks once every 30 seconds
and submits each due run to the worker pool as a normal job (origin
`schedule:<name>`); the scheduler only starts when at least one entry is
`enabled`. `GET /schedule` returns each entry's `name`, `cron`, `enabled` and
`last_run`.

```yaml
schedules:
  - name: morning-briefing
    cron: "30 7 * * *"
    agent: chief-of-staff
    prompt: "Run the daily briefing workflow."
    misfire_policy: run_once
    enabled: false
```

The file may use a `schedules:` key or be a bare list. Omitting it entirely is
fine - staffd then has no scheduled work.

> **Note:** `agent` is not interpreted. The shipped `config/schedule.yaml` uses
> `agent: chief-of-staff`, which is not a staffd staff role - do not enable any
> entry until the agent naming is settled.

| Field | Meaning |
|---|---|
| `name` | Unique id; also the state key and job origin |
| `cron` | Standard 5-field cron: `minute hour day-of-month month day-of-week` |
| `agent` | Metadata only - recorded on the job but not used to route it; every job runs the supervisor graph |
| `prompt` | Prompt handed to the agent |
| `enabled` | Only enabled entries run (default `true`; the shipped entries are all `false`) |
| `misfire_policy` | What to do with runs missed while staffd was down or the Mac slept: `skip`, `run_once` (default) or `run_all` |

Cron supports `*`, lists (`1,15`), ranges (`9-17`) and steps (`*/15`), with
`0` = Sunday. As in cron, when both day-of-month and day-of-week are restricted
a day matches either field (OR), not both.

**Misfire policies.** On each tick the scheduler compares the last recorded run
with now:

- `skip` - missed runs are dropped; the entry waits for its next cron time.
- `run_once` (default) - only the most recent missed run is submitted.
- `run_all` - the earliest 10 missed runs per entry per tick are submitted; any remainder is dropped and `last_run` still advances to now.

**State.** Last-run times persist in
`~/.xnch/chief-of-staff/state/scheduler.json` (the workspace's `state/`
directory), written atomically so a restart resumes without replaying jobs.
The first start seeds each entry with "now" - it does not backfill history
from before the entry existed - and a corrupt state file is logged and
reseeded rather than blocking startup. A backwards clock jump is also
absorbed: an entry never resubmits for a time it already ran.

**Catch-up after Mac sleep.** The tick thread does not run while the Mac is
asleep. On wake, the first tick sees the whole gap and applies the misfire
policy: `run_once` runs the latest missed occurrence once (not once per missed
day), `run_all` runs each missed occurrence up to the cap, and `skip` runs
none. If duplicates would be harmful, prefer `skip`; if a run is mandatory,
`run_once` gives you exactly one.

**Migrating from launchd / systemd timers.** The existing timers keep running
until they are retired with approval, one at a time:

1. Find the old unit: `launchctl list | grep <label>` on the Mac, or
   `systemctl --user list-timers 'cos-*'` on node-b.
2. Add the equivalent entry to `schedule.yaml` with `enabled: false`, redeploy,
   and check the cron expression via `GET /schedule`.
3. Set `enabled: true`, restart staffd, and verify at least one real run
   fires at the expected time with a good result.
4. Only then disable the old timer: `launchctl bootout gui/$(id -u)/<label>`
   (Mac) or `systemctl --user disable --now cos-<name>.timer` (node-b).
5. Keep the old unit file for a rollback window before deleting it.

All shipped entries in `config/schedule.yaml` start `enabled: false` for
exactly this reason: the old cos-* systemd timers on node-b and the CoS
launchd schedules on the Mac keep running until the user approves their
retirement.

## Hardening

**API auth.** Every route except `/health` requires a bearer token:
`Authorization: Bearer $STAFFD_API_TOKEN`. The token is read per request from
the env var named by `service.token_env` (default `STAFFD_API_TOKEN`);
`bin/staffd.sh` sources `~/.xnch/config/env/secrets.env` before starting
uvicorn, so the value lives in secrets, never in the repo. If the variable is
unset the API is open (loopback-only deployment) and staffd logs a loud
startup warning. The token value is never logged or returned.

**Metrics.** `GET /metrics` serves Prometheus text exposition from the
in-process registry: `staffd_http_requests_total{method,path,status}`,
`staffd_http_request_duration_seconds_total{method,path}` (a seconds counter
accumulating request latency), `staffd_jobs_total{status}`,
`staffd_model_failures_total{endpoint}`,
`staffd_scheduler_submissions_total` and the `staffd_jobs_running` gauge. It is
behind the same bearer token as the rest of the API - metrics carry no
secrets, but the endpoint is not exempt. node-a's Prometheus scrapes
`192.168.1.11:4700/metrics`, so the scrape job must send the token
(`authorization: {type: Bearer, credentials_file: ...}`) and the Mac must be
reachable at that address - staffd binds `127.0.0.1:4700` per
`config/staff.yaml`, so the LAN address needs the port forwarded or bound.

**Log rotation.** Logs are JSON lines written through a `RotatingFileHandler`
to `<workspace>/state/logs/staffd.log` (`~/.xnch/chief-of-staff/state/logs/`
in production), with a stdout copy. The knobs are
`setup_logging(path, max_bytes=5_000_000, backup_count=5)`: 5 MB per file,
5 rotated backups (`staffd.log.1` ... `staffd.log.5`), then the oldest is
dropped.

**Job retries.** A graph failure is retried up to `workers.max_retries`
(default `2`) with exponential backoff
`retry_backoff_seconds * 2**attempt` (default base `2.0` s: 2 s, then 4 s).
The job stays `running` across attempts and only the final outcome is
recorded. `workers.job_timeout_minutes` (default `30`) and
`workers.max_concurrency` (default `3`) tune the rest of the pool in
`config/staff.yaml`.

**Graceful shutdown.** On API shutdown `WorkerPool.stop(drain_timeout=10.0)`
stops picking up new work and waits up to 10 s for in-flight jobs. Jobs still
running at the deadline are logged and left `running`; the next boot's
`recover()` requeues them.

## MCP integration

`config/mcp.yaml` lists stdio MCP servers whose tools become available to the
`researcher` and `executor` staff:

```yaml
servers:
  - name: gmail
    command: [npx, -y, "@gongrzhe/server-gmail-autoauth-mcp"]
    read_only_tools: ["search_emails", "read_email", "list_*", "get_*"]
    approval_tools: ["send_*", "draft_*", "delete_*", "modify_*"]
```

| Field | Meaning |
|---|---|
| `name` | Server id; tools are namespaced `<name>__<tool>` |
| `command` | argv of the stdio server process (no shell) |
| `env` | Extra environment variables for the process (optional) |
| `enabled` | Start this server (default `true`) |
| `read_only_tools` | Glob patterns for tools that may run immediately |
| `approval_tools` | Glob patterns for tools that require approval (`*` by default) |

**Only stdio servers are supported.** Remote HTTP/SSE MCP endpoints are out of
scope - bridge them locally with a stdio server if needed. Enabled servers are
started in the API lifespan (and stopped on shutdown); a server that fails to
start is logged and skipped, the rest keep running. `GET /mcp` lists the
registered tools.

**Classification** happens per tool when the server starts, with this
precedence: `forbidden` > `read_only` > `approval`.

- **read_only** - the call goes straight to the MCP server.
- **approval** - the tool is registered but does not execute on its own. It
  raises `ApprovalRequired`, the graph routes to the approval node, a draft is
  written with `Status: pending approval` and the job interrupts. An
  affirmative resume (`POST /resume` with `yes`/`y`/`approve`) executes the
  tool exactly once; any other decision executes nothing.
- **forbidden** - never registered, whatever the globs say.

The shipped config enables `fetch`, `ddg`, `gmail` and `calendar`. The Gmail
and Calendar servers fail to start (logged and skipped) until they are
authenticated out-of-band; staffd does not prompt for OAuth.

**LinkedIn is read-only.** LinkedIn's User Agreement forbids automating
messages and connection requests, so `send_message` and `connect_with_person`
are hard-forbidden shapes (matched as globs, e.g. `linkedin_send_message`).
The `linkedin` entry in `mcp.yaml` (`uvx mcp-server-linkedin@latest`) is
commented out and stays that way for anything but read-only tools; if the
session goes stale, the user re-runs `uvx mcp-server-linkedin@latest --login`
themselves.

## Skills

Skills are directories containing `SKILL.md` (YAML frontmatter: `name`, `description`; body = instructions).
Configured via `staff.yaml`:

```yaml
skills: {dirs: [~/.agents/skills], max_chars: 8000}
```

Discovery is deterministic: when two dirs define the same name, the first dir wins. The supervisor can
pull a skill into the conversation with the `load_skill` tool. Skill bodies are untrusted text: they can
inform the model but grant no permissions - every action still runs through the tool policy.

## Subagent dispatch

The supervisor can delegate to another staff agent with
`{"tool": "dispatch_agent", "args": {"agent": "<staff>", "prompt": "<task>"}}`. Each dispatch runs in an
isolated sub-thread (`<thread>:sub:<id>`), returns its result as a tool observation, and is depth-limited
(`MAX_DISPATCH_DEPTH = 2`) to prevent runaway recursion.

## Approvals

When an approval-classified tool is invoked - e.g. an MCP tool matching `approval_tools` (the default for
anything not read-only) - the tool raises `ApprovalRequired` instead of executing. The graph routes to the
approval node, which writes `drafts/<slug>.md` with `Status: pending approval` and interrupts the job.
`POST /resume` (or `/jobs/{id}/resume`) with an affirmative decision (`yes`/`y`/`approve`) executes the
tool exactly once through `McpRegistry.execute_approved`; anything else marks the draft rejected and
nothing runs. Forbidden tools (LinkedIn `send_message` / `connect_with_person` shapes) are never
registered and can never reach the approval node.

## Toolsets

`config/toolsets.yaml` declares reusable tool bundles and assigns them to staff
roles. The file is optional - `config/toolsets.yaml.example` documents the
format with a commented, ready-to-copy example and is not loaded.

```yaml
toolsets:
  research:
    python: [staffd.tools.web:web_search]
    bash:
      - name: disk_usage
        description: Show free disk space for a path.
        command: df -h {path}
        params:
          path: {type: string, required: true, description: Path to inspect.}
    mcp: [fetch__fetch]
agents:
  roles:
    researcher: [research]
```

| Kind | Entry | Resolves to |
|---|---|---|
| `python` | `"module:function"` | A `BaseTool` attribute, or a no-arg factory returning one |
| `bash` | `{name, description, command, params}` | A named tool that renders `{param}` placeholders into `command` and runs it |
| `mcp` | `"server__tool"` | An MCP tool registered from a `mcp.yaml` server (names as in `GET /mcp`) |

**Precedence.** Within a toolset the kinds merge in the order `python`, `bash`,
`mcp`, and the first definition of a name wins. A role assigned several
toolsets merges them in listed order, first name wins (duplicates logged and
ignored). Toolset tools never shadow a staff node's builtin or MCP tool: the
existing tool keeps the name and the toolset entry is skipped with a warning.

**Failure handling.** An assignment naming an unknown toolset is a
configuration error (startup fails, reload returns 422). A single broken entry
- bad python ref, undeclared `{placeholder}`, MCP tool not available - is
logged and skipped; it never kills startup.

**Safety rules:**

- **bash runs through the role's shell policy.** Each bash tool executes via
  `run_shell` as the role the toolset is assigned to, so that role's
  `shell_allow` allow-list, forbidden-token check (`;`, `&`, `|`, `$(`, `>`,
  `<`, `..` ...), 60 s timeout and 8,000-char output cap in
  `config/permissions.yaml` all apply. A denied command returns
  `permission denied: <command>` and nothing runs.
- **MCP approvals still interrupt.** An MCP tool keeps its classification from
  `mcp.yaml` when reached through a toolset: approval-classified tools raise
  `ApprovalRequired`, write the pending draft and interrupt the job until an
  affirmative `POST /resume`.
- **python tools come only from operator config.** Refs are imported from
  `toolsets.yaml`, which is operator-owned - the model can never add one. Only
  list modules you trust; a factory must return a `BaseTool`.

**Reload semantics.** `POST /admin/reload` (bearer token, like every route
except `/health`) re-reads only `toolsets.yaml`, rebuilds the registry and
swaps it in for new runs; in-flight jobs keep the tools they started with
(the tool config is resolved when a job begins executing, not when it is
submitted). On any load or build failure it returns 422 and the old registry
keeps serving. Deleting the file reloads to "no toolsets"; an empty or non-mapping
file is rejected (422) rather than silently treated as empty. MCP-backed
toolsets are resolved again after the MCP servers start, so they pick up tools
that only exist once the servers are up.
