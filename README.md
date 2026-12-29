# staffd

Staff daemon: a small fleet of role-based agents backed by configurable chat
models. Current staff (35 in `config/staff.yaml`): supervisor, ops,
researcher, drafter, executor, reviewer, planner, recon, fixer, architect,
frontend, backend, ml_prompt, qa, secops, sre, post-ideator, market_intel,
seo_docs, media, brand_guard, social, growth_paid, intent_miner,
persona_researcher, partner_affiliate, personalizer, sdr, deal_copilot,
onboarding, support, health_upsell, strategist, finops, compliance.

## Where we paused (2026-12-28) — handoff for the next agent

**Full history:** `~/.xnch/chief-of-staff/journal/2026-12-25.md`,
`2026-12-26.md`, `2026-12-27.md`, `2026-12-28.md`
(under `~/.xnch/chief-of-staff/journal/`)
**Phase 3-6 plan (completed):** `docs/phase-3-6-plan.md`
(also at `~/.xnch/chief-of-staff/docs/2026-12-26-staffd-phase-3-6-plan.md`)
**Uncommitted batches on Mac / node-a / node-b (handoff):**
`~/.xnch/chief-of-staff/docs/2026-12-27-handoff-uncommitted-batches.md`
**Multi-provider free sources (what they are / how to use in staffd):**
`~/.xnch/chief-of-staff/docs/2026-12-28-multi-provider-free-sources-in-staffd.md`

### Done and pushed (`origin/feat/staffd-spine` @ `ab6015a`; Phase 0-6 in `e2b0aa5` and earlier)

- **Phase 0 (unblock):** staffd `web_search` -> node-a SearXNG
  (`192.168.1.10:8888`, env overrides `STAFFD_SEARXNG_URL` / `STAFFD_RAGD_URL`);
  node-a Prometheus restarted; `qwen3-14b` loaded so the supervisor uses its
  primary model; Gmail/Calendar OAuth re-authed; Vite kept on LAN by decision.
  node-b llm-stack `web.searxng_url` fixed; OpenRouter key limits raised to
  $4.00 each (account ~$9.43 of $10.00 left).
- **OpenRouter admin + free models:** staffd `openrouter-admin` MCP (read-only
  `or_*` tools, writes disabled) and `openrouter` toolset for supervisor/planner;
  `free-glm` (`z-ai/glm-5.3:free`) and `nemotron`
  (`nvidia/nemotron-3.5-lightning:free`) roles; planner prompt includes the
  live model-route table and a free-first rule (`cost_tier 0`).
- **Phase 1 foundations (`9302a4d`, merged with origin traces `b9c1167`):**
  event router (`POST /events/{source}` with `(source, event_id)` dedupe);
  CRM/deal-state (`src/staffd/crm.py`, 10 `crm_*` tools, `GET/POST /crm/deals`);
  spend ledger + hard caps (`src/staffd/spend.py`, `/spend`, `BudgetExceeded`,
  budget daily $1 / monthly $4 / job $0.25); pod subgraphs (`pods.py`,
  `pod_graphs/`); `fixer` staff (nemotron -> big-pickle fallback, see below for the new chain).
- **Phase 2 engineering pod (`04003de`):** tool loop parses native XML
  `<tool_call>` frames and malformed tool-call JSON; 7 engineering staff in
  `src/staffd/staff/eng.py` (`architect`, `frontend`, `backend`, `ml_prompt`,
  `qa`, `secops`, `sre`); explicit `eng_pod` pipeline in
  `src/staffd/pod_graphs/eng.py` (`architect -> Send(frontend, backend,
  ml_prompt) -> qa -> secops -> sre -> reviewer`, retry cap 2, approval
  short-circuit); `opencode_dispatch` restricted to the opencode `builder`
  agent; approval-gated `fleet_restart` tool.

### Phase 3-6 (implemented 2026-12-26, committed with this handoff)

- **P0 prerequisites:** `make_eng_node(..., allow_restart=False, mcp_allow=None)`
  + `make_staff_node` alias; `RoleRequirements.local_only` (router skips cloud
  for local-only roles); `staffd.tools.spend` (`spend_summary`, `spend_recent`)
  + `spend` toolset (supervisor/planner); `StaffState` keys `brand_status`,
  `growth_attempts`, `compliance_status`, `revenue_attempts`, `cs_status`.
- **Phase 3 Growth pod** (`src/staffd/staff/growth.py`, `pod_graphs/growth.py`):
  `market_intel`, `seo_docs`, `media`, `brand_guard`, `social`, `growth_paid`;
  `growth_pod.pipeline: growth`; `market_intel -> Send(seo_docs, media) ->
  brand_guard -> social -> growth_paid`, retry cap 2 on brand FAIL.
- **Phase 4 Revenue pod** (`src/staffd/staff/revenue.py`, `pod_graphs/revenue.py`):
  `intent_miner`, `persona_researcher`, `partner_affiliate`, `personalizer`,
  `sdr`, `deal_copilot`; all model roles `local_only: true` (customer PII);
  `revenue_pod.pipeline: revenue`; `intent_miner -> Send(persona_researcher,
  partner_affiliate) -> personalizer -> sdr -> deal_copilot`.
- **Phase 5 CS pod** (`src/staffd/staff/cs.py`, `pod_graphs/cs.py`,
  `tools/customer_usage.py`): `onboarding`, `support`, `health_upsell`;
  `cs_pod.pipeline: cs`; usage data contract
  `~/.xnch/chief-of-staff/state/customer_usage.json` (override env
  `STAFFD_CUSTOMER_USAGE_PATH`).
- **Phase 6 Executive & Governance:** `src/staffd/staff/exec.py` (`strategist`,
  `finops`, `compliance`), `src/staffd/compliance.py` deterministic scanner
  (`scan_text`, `scan_draft` for secrets/PII/policy markers).
- **Hardening:** node-b `ragd` (:8000) and `ctxd` (:4100) now bind `127.0.0.1`
  (unit backups `/etc/systemd/system/{ragd,ctxd}.service.bak-20261226-loopback`);
  `config/staff.yaml` `opencode.agents` includes `builder`.
- **Verification:** full suite **887 passed** at `e2b0aa5`; live staffd has 35 staff + 4 pods;
  live smokes passed for `eng_pod`, `growth_pod`, `revenue_pod`, `cs_pod`
  and direct `strategist` / `finops` / `compliance` runs, all cost $0.00.
- **A pre-existing uncommitted batch** (voice v2 controls, jobs UI stream
  tracking, doctor, web UI, skills catalog, mcp `env_allowlist`, assistant
  persona, ...) is still unstaged. Do not revert it.

### Added on top of `e2b0aa5` (2026-12-27)

- **Model routing (`config/models.yaml`)**: new `intellect` role
  (`prime-intellect/intellect-4:free`, OpenRouter, cost_tier 0, chat model);
  `fixer` now `nemotron -> intellect` (no longer `subq`); high-priority local
  roles fall back `ornith -> nemotron -> intellect` (GLM free avoided on the
  critical path because of 429s); low-priority roles (`post-ideator`,
  `market_intel`, `seo_docs`, `media`, `social`, `growth_paid`) fall back
  to `free-glm` first; `subq` role marked DEPRECATED (OpenCode Go tokens
  expiring) and unused.
- **Compliance gate (`src/staffd/approvals.py`)**: on an affirmative approval
  resume, the draft is scanned with `compliance.scan_text`; `secret:` and
  `policy:` findings block execution (draft `Status: blocked by compliance
  scan YYYY-MM-DD HH:MM`, no tool call, no receipt); `pii:` findings are logged
  as warnings only. Tests: `tests/test_approval_compliance.py` (6 tests).
- **Builder subprocess spend (`src/staffd/tools/opencode_dispatch.py`)**:
  `spend.check_budget` before running and `spend.record_call` after running
  (provider `opencode`, role = calling staff, model from `opencode.model`,
  char-based token estimate); `OpencodeConfig` gained `model` (default
  `opencode/builder`), `price_in_per_m`, `price_out_per_m`; `staff.yaml`
  sets `model: opencode/nemotron-3.5-lightning-free`, prices 0.0.
  Tests: `tests/test_opencode_dispatch.py` (+5).
- **Planner tool-call fix (`src/staffd/staff/planner.py`,
  `src/staffd/staff/tool_loop.py`, `src/staffd/models.py`)**: planner prompt
  now documents BOTH tool JSON shapes with `role` inside `args`, lists the
  planner's allowed `run_shell` patterns (dynamically from permissions.yaml) and
  says to hand off non-allow-listed checks to ops/executor; validation says
  `'role' must be 'planner' inside the "args" object`; invalid-tool correction
  names the exact tool and the args rule; `ChatOpenAI` now uses
  `timeout=180s` / `max_retries=0` so a hung free OpenRouter request cannot
  stall a job ~18 minutes (was observed in job `01edbb46032f`).
  Tests: `tests/test_planner.py` (+4), `tests/test_tool_loop.py` (+1),
  `tests/test_models.py` (+1).
- **Real data plumbing**: `~/.xnch/chief-of-staff/state/customer_usage.json`
  created as `{"customers": []}` (no real customer data exists on the machine;
  nothing fabricated); helper CLIs
  `~/.xnch/chief-of-staff/bin/customer_usage.py` (list/add/remove/validate) and
  `~/.xnch/chief-of-staff/bin/staffd_event.py` (POST /events/{source} with
  token from secrets.env, `--dry-run`, dedupe via `--event-id`).
- **GLM-primary draft roles (2026-12-27)**:
  `post-ideator`, `seo_docs`, `media`, `social` are now GLM-primary
  (`z-ai/glm-5.3:free`, `fallback: [supervisor-local]`, `max_prompt_chars:
  48000`, `cost_tier: 0`), with chain `glm -> ornith -> nemotron -> intellect`.
  `market_intel`, `growth_paid`, `brand_guard`, all critical-path/tool-loop/gate
  roles and all `local_only` PII roles are unchanged. Plan + CoS review:
  `~/.xnch/chief-of-staff/drafts/2026-12-27-glm-free-staffd-plan.md`.
  Tests: `tests/test_glm_primary.py` (new, 4), `tests/test_free_models.py`,
  `tests/test_growth_staff.py` updated.
- **Multi-provider free sources (read-only note)**:
  `~/.xnch/chief-of-staff/docs/2026-12-28-multi-provider-free-sources-in-staffd.md`
  explains Groq/Gemini/Cloudflare/Cerebras/Mistral sources, their status, and how
  they could be wired into staffd (`config/models.yaml` roles) - currently staffd
  does NOT use them.
- Full suite after these changes: **911 passed**.

### Next step

Read the handoff doc §4. Confirm the live state:
- `cd ~/xnchSystems/staffd && .venv/bin/pytest -q` (expect 911 passed)
- `curl -s http://127.0.0.1:4700/health` and `/agents` (expect 35 staff, 4 pods)
- `curl -s http://127.0.0.1:8765/status` (llm-stack stack 3, ornith + qwen3-14b)

### Watch-outs

- OpenCode Go tokens for SubQ are expiring; the `subq` role is deprecated and
  unused. Use the free chain (`nemotron` -> `intellect`, and `free-glm` for
  low-priority tasks) or repoint `roles.subq` in `config/models.yaml`.
- Free OpenRouter models are rate-limited (`429`) and may log prompts - never
  send secrets or customer PII; revenue/CS/strategist/finops/compliance roles
  use `requires.local_only: true` so the router never picks a cloud model
  for them.
- node-b llm-stack `reaper_lifespan` restores the persisted active stack on
  daemon start (uncommitted change in `~/llm-stack` on node-b); after a restart
  verify `curl -s http://127.0.0.1:8765/status` shows `active_stack 3` with
  `ornith` + `qwen3-14b` running.
- The opencode `builder` agent config (`~/.config/opencode/agents/builder.md`)
  was switched to `opencode/nemotron-3.5-lightning-free` because
  `prime-intellect/intellect-4:free` was upstream rate-limited.
- node-a control plane `:8001` is still down (known gap); Vite dev server stays
  on `*:5173` by user decision (API still requires `STAFFD_API_TOKEN`).

### Useful commands

```bash
cd ~/xnchSystems/staffd && .venv/bin/pytest -q          # 911 passed at pause
curl -s http://127.0.0.1:4700/health
curl -s -H "Authorization: Bearer $STAFFD_API_TOKEN" http://127.0.0.1:4700/agents
curl -s http://127.0.0.1:8765/status
launchctl kickstart -k gui/$(id -u)/com.xnch.staffd   # restart staffd
```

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

**GLM-primary draft roles (2026-12-27).** `post-ideator`, `seo_docs`, `media` and
`social` route to the free OpenRouter GLM model (`z-ai/glm-5.3:free`) first, with the
fallback chain `glm -> ornith -> nemotron -> intellect`. GLM free has the best prose
quality among the free models but is rate-limited (429) and slow (~48 s), so it is used
only for non-PII, human-reviewed prose drafts; a 429 or an open circuit degrades the run
to the local model instead of failing it. Critical-path, tool-loop and gate roles
(`supervisor`, `planner`, `architect`, `ops`, `executor`, `reviewer`, `brand_guard`,
`qa`, `secops`, `sre`, `frontend`, `backend`, `ml_prompt`, `fixer`, `market_intel`,
`growth_paid`) keep local-first chains. PII roles (revenue pod, CS pod, `strategist`,
`finops`, `compliance`) are `requires.local_only: true` and never use any cloud model.
The `free-glm` chat alias (`POST /chat` with `"agent": "free-glm"`) also uses GLM
directly; free-tier prompts may be logged, so never paste secrets or customer data.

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
| `env_allowlist` | Extra parent env var names this server may inherit, on top of the built-in minimal allowlist (optional; `None` = default) |
| `enabled` | Start this server (default `true`) |
| `read_only_tools` | Glob patterns for tools that may run immediately |
| `approval_tools` | Glob patterns for tools that require approval (`*` by default) |

**Environment isolation.** staffd runs with secrets exported from
`~/.xnch/config/env/secrets.env`, and MCP servers are third-party `uvx`/`npx`
processes. Each MCP child process therefore inherits only a minimal allowlist
(`PATH`, `HOME`, `TMPDIR`/`TMP`/`TEMP`, `LANG`, `LC_ALL`, `LC_CTYPE`, `USER`,
`LOGNAME`, `SHELL`, `TERM`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`,
`XDG_DATA_HOME`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `NODE_EXTRA_CA_CERTS`, and
the Windows equivalents) plus the server's own `env` from `mcp.yaml`. It never
inherits the full `os.environ`. Use `env_allowlist` to opt in to specific parent
variables when a server truly needs one.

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
pull a skill into the conversation with the `load_skill` tool, and its prompt includes a bounded catalog
of the available skills (name + one-line description, `skill_catalog()`, default 40 entries / 3000 chars)
so it knows what exists before choosing. `dispatch_agent` accepts an optional `skills` list: the named
skill bodies are resolved with `skill_blocks()` and prepended to the sub-agent's prompt (unknown names
are reported in a note instead of failing). Skill bodies are untrusted text: they can
inform the model but grant no permissions - every action still runs through the tool policy.

## Subagent dispatch

The supervisor can delegate to another staff agent with
`{"tool": "dispatch_agent", "args": {"agent": "<staff>", "prompt": "<task>"}}`. Each dispatch runs in an
isolated sub-thread (`<thread>:sub:<id>`), returns its result as a tool observation, and is depth-limited
(`MAX_DISPATCH_DEPTH = 2`) to prevent runaway recursion. An optional `"skills": ["<skill-name>", ...]`
argument loads those skills into the sub-agent's prompt (the catalog in the supervisor prompt lists what
exists).

## Tool loop behavior

Every staff node runs its model through `staff/tool_loop.py::run_tool_loop`:

- **Tool protocol**: the model replies with `{"tool": "<name>", "args": {...}}`; the loop parses the first
  allowed tool call, validates its arguments per role, runs it, and feeds the result back as a
  `Tool result:` message (up to `MAX_TOOL_ROUNDS = 6` rounds).
- **Output cap**: every tool observation is truncated centrally to `MAX_TOOL_OUTPUT_CHARS = 8000`
  characters (`truncate_tool_output`, appending `[truncated]`), regardless of which tool produced it -
  shell, fleet, web search, rag, MCP or toolset tools.
- **Correction turns**: an unknown tool name, invalid arguments, or a native XML `<tool_call>` frame
  does not end the turn immediately - the model is told exactly what was wrong and gets another round.
  If it never recovers, the loop ends with `invalid tool call: ...` (or the tool-round-limit message) and
  never hands a raw tool-call frame back as the answer.
- **Approvals and cancellation**: `ApprovalRequired` stops the loop and returns the pending approval;
  `JobCancelled` propagates; a plain final answer is returned as the result.
- **Anti-fabrication**: if no tool ran and the answer looks like command output, it is suffixed with
  `[unverified - no tool was executed in this turn]`.
- **opencode_dispatch spend recording**: the `opencode_dispatch` tool records a spend row
  (provider `opencode`, role = calling staff, model from `opencode.model`, input/output
  char-based token estimate) and checks the spend budget before running. If the daily/monthly
  budget cap would be exceeded, `BudgetExceeded` is raised and the runner is not called.
  The char-based token estimate uses `estimate_tokens(chars) = (chars + 3) // 4`.
- **Anti-fabrication**: if no tool ran and the answer looks like command output, it is suffixed with
  `[unverified - no tool was executed in this turn]`.

## Doctor

`python -m staffd.doctor` validates configuration and environment without starting the server:

```bash
cd ~/xnchSystems/staffd
.venv/bin/python -m staffd.doctor                 # uses ./config
.venv/bin/python -m staffd.doctor --config-dir /path/to/config
```

It loads every YAML config, checks that each staff `model_role` /
`models.default_role` / `chat_models` target exists, resolves each model role's
fallback chain against the current environment (reporting missing env var
names, never their values), probes `llm-stack` endpoints, checks permissions
roles, enabled MCP commands, skill discovery, cron expressions, toolset
assignments, workspace paths and the `opencode` binary. Lines are prefixed
`PASS` / `WARN` / `FAIL`; the exit code is `1` if anything failed, `0`
otherwise. `run_doctor()` is also importable and returns a `DoctorReport`.

## Approvals

When an approval-classified tool is invoked - e.g. an MCP tool matching `approval_tools` (the default for
anything not read-only) - the tool raises `ApprovalRequired` instead of executing. The graph routes to the
approval node, which writes `drafts/<slug>.md` with `Status: pending approval` and interrupts the job.
An affirmative resume (`POST /resume` with `yes`/`y`/`approve`) triggers a compliance scan
of the draft text via `src/staffd/compliance.py::scan_text` before any tool execution:

- **`secret:` / `policy:` findings block execution.** If the scan finds secret patterns
  (openai-style key `sk-...`, GitHub token, AWS key, private key block, bearer token, Slack token)
  or policy markers (`linkedin_send_message`, `connect_with_person`), the draft is marked
  `Status: blocked by compliance scan <timestamp>` and the tool **never executes**. No receipt
  file is written, and the job result returns `"blocked by compliance scan: <findings>"`. The
  registry's `execute_approved` is not called.

- **`pii:` findings are logged only.** If the scan finds PII patterns (email address, phone number)
  but no blocking secrets/policy, a warning is logged (`logger.warning("approval pii findings...")`)
  and execution proceeds normally. Recipient email addresses in outbound drafts are expected PII.

- **Clean drafts behave as before.** If no findings are raised, the draft is marked
  `Status: approved <timestamp>` and the tool executes exactly once through
  `McpRegistry.execute_approved`, with the result surfaced in the job result.

Forbidden tools (LinkedIn `send_message` / `connect_with_person` shapes) are never registered
and can never reach the approval node.

...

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

## A2A

staffd speaks A2A 1.0 over JSON-RPC 2.0, so another agent can research a question,
review work or draft something here without an operator in the loop. The adapter lives in
`src/staffd/a2a/` and is deliberately small: JSON-RPC plus SSE streaming, no push, text
parts only.

**Agent Card (discovery).** `GET /.well-known/agent-card.json` is public - no token - and
served with `Cache-Control: no-store`. It names the interface URL, the protocol version,
the exposed skills and the bearer scheme, and nothing else about the deployment (no hosts,
tools or paths). Its values come from `a2a.card` in config:

```yaml
a2a:
  card:
    card_name: staffd
    card_description: Research, review and drafting agents.
    card_version: 0.1.0
    public_url: http://127.0.0.1:4700/a2a   # the URL advertised in the card
    exposed_skills: [researcher, reviewer, drafter]  # skills a message may route to
    default_skill: researcher              # used when the message names none
    max_text_chars: 20000                  # cap on one message's text
    max_streams: 8                         # concurrent open SSE streams
```

**Endpoint.** `POST /a2a` takes one JSON-RPC 2.0 request. Two headers are required:

- `A2A-Version: 1.0` - checked first; anything else returns `-32009` before the body is
  validated.
- `Authorization: Bearer <token>` - the A2A token, `STAFFD_A2A_TOKEN`.

**Token split.** Operator routes (`/run`, `/jobs`, `/resume`, `/admin/reload`, ...) use
`STAFFD_API_TOKEN`; `/a2a` uses `STAFFD_A2A_TOKEN` only. The A2A token is rejected on
operator routes - with an operator token configured it gets the generic
`401 invalid or missing token`, and when `STAFFD_API_TOKEN` is unset the detail is
`401 the A2A token cannot authorize this route` - and the operator token does not
authorize `/a2a`. Give the A2A token only to agents you want to reach A2A, and keep the
operator token for humans and local tooling. Configure an operator token
(`STAFFD_API_TOKEN`) whenever you hand out the A2A token: with `allow_unauthenticated`
set and no operator token, a caller can simply omit the token and reach `/resume`.

| Method | Params | Result |
|---|---|---|
| `SendMessage` | `message` (`messageId`, `role: "user"`, `parts: [{text}]`, optional `contextId`, optional `metadata.skill`), optional `configuration.returnImmediately` | `{task}` |
| `GetTask` | `id` | `{task}` |
| `ListTasks` | optional `pageSize` (default 50, max 100), `pageToken` | `{tasks, nextPageToken}` |
| `CancelTask` | `id` | `{task}` |

```bash
curl -s http://127.0.0.1:4700/a2a \
  -H "A2A-Version: 1.0" \
  -H "Authorization: Bearer $STAFFD_A2A_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"SendMessage","params":{
        "message":{"messageId":"m-1","role":"user",
                   "parts":[{"text":"What does staffd do?"}],
                   "metadata":{"skill":"researcher"}},
        "configuration":{"returnImmediately":true}}}'
```

`SendMessage` waits up to 120 s for the task to reach a state that will not change by itself
(auth required, completed, failed, canceled) unless `returnImmediately` is true. A reply
retrying the same `messageId` returns the original task (dedupe). `contextId` continues an
existing thread. Tasks are scoped to the caller's origin (`a2a:<client>`): a request may set
top-level `params.metadata.clientId` (`[a-z0-9-]{1,32}`) to label its client, and
`GetTask`/`ListTasks`/`CancelTask` only ever see that label's tasks - anything else is
`TASK_NOT_FOUND`. All holders of the single A2A token share one trust domain: `clientId` is
a label, not an isolation boundary between callers.

**Error codes.** Errors come back as JSON-RPC `error` objects (`{code, message}`):

| Code | Name | Meaning |
|---|---|---|
| `-32600` | `INVALID_REQUEST` | Not a JSON-RPC 2.0 request (`jsonrpc`, `method`, `id`, `params` shape) |
| `-32601` | `METHOD_NOT_FOUND` | Unknown method |
| `-32602` | `INVALID_PARAMS` | Bad message, skill, context, page or cancel params (also a busy context) |
| `-32603` | `INTERNAL` | Unexpected server error - details are logged locally, never returned |
| `-32001` | `TASK_NOT_FOUND` | Unknown task, another client's task, or a non-A2A job |
| `-32002` | `TASK_NOT_CANCELABLE` | Task already terminal or no longer cancelable |
| `-32004` | `UNSUPPORTED_OPERATION` | `SubscribeToTask` on an already-terminal task |
| `-32005` | `CONTENT_TYPE_NOT_SUPPORTED` | A message part other than text |
| `-32009` | `VERSION_NOT_SUPPORTED` | Missing or wrong `A2A-Version` header |

`-32700` (parse) and `-32003` (push not supported) are reserved in `a2a/errors.py` but not
emitted yet; malformed JSON is rejected by the HTTP layer with a 422 before the RPC handler
runs.

**State mapping.** A2A task state is derived from the staffd job:

| staffd job | A2A state |
|---|---|
| `queued` | `TASK_STATE_SUBMITTED` |
| `running` | `TASK_STATE_WORKING` |
| `awaiting_approval` | `TASK_STATE_AUTH_REQUIRED` |
| `done` | `TASK_STATE_COMPLETED` |
| `failed` | `TASK_STATE_FAILED` |
| `cancelled` | `TASK_STATE_CANCELED` |

`TASK_STATE_AUTH_REQUIRED` means a tool needs approval: the task's status message names the
tool and draft slug, and a human decides on the staffd host (`POST /jobs/{id}/resume`) - A2A
cannot approve. Completed tasks carry the result file as an artifact (`text/markdown`).

**Streaming (SSE).** `POST /a2a/stream` is the streaming counterpart of `/a2a`: the same
`A2A-Version` and bearer headers, one JSON-RPC request, and a `text/event-stream` response
served with `Cache-Control: no-store`. Two methods are served there:

| Method | Params | Events |
|---|---|---|
| `SendStreamingMessage` | the same `message` (and optional `configuration`) as `SendMessage` | the task snapshot, then every event |
| `SubscribeToTask` | `id` | the current snapshot, then only events after it |

Each frame is `data: <json>` followed by a blank line; the payload is a JSON-RPC 2.0
response carrying the request's `id`. The `result` holds exactly one of three shapes:

- `{"task": ...}` - the task snapshot; always the first event.
- `{"statusUpdate": {taskId, contextId, seq, final, status}}` - one state transition,
  where `seq` is that event's durable sequence number.
- `{"artifactUpdate": {taskId, contextId, seq, lastChunk, artifact}}` - the result
  artifact, sent after a `COMPLETED` status update; `lastChunk: true` marks it as the
  final artifact chunk.

**Reconnect with the last seq.** `SubscribeToTask` re-opens a task you already have: it
starts with a fresh snapshot and tails from the snapshot's seq, so nothing after it is
skipped. Every `statusUpdate` carries its durable `seq`, so a client that persists the last
seq it processed can also resume the stream generator directly from it
(`event_stream(..., start_seq=last_seq)`). Resuming is exclusive of that seq - the next
event recorded for this task (a strictly greater seq), with no gap and no repeat. An event
committed between the snapshot and the resume point is repeated, never lost.

**Concurrency limit.** Each open stream holds one of `a2a.card.max_streams` permits
(default 8). A stream is a long-lived connection pinning a threadpool thread while it
polls, so the cap keeps a flood of idle streams (for example many `AUTH_REQUIRED` waits)
from starving the other routes. When every permit is taken, `/a2a/stream` answers HTTP
`429` (`Retry-After: 1`) before any SSE is started - the stream has not begun, so the
refusal is a plain HTTP status rather than an SSE error frame. A permit is returned when
its stream finishes, errors or the client disconnects.

**Keepalive.** While a task is idle the stream emits the SSE comment `: keepalive` every 15
seconds, so a proxy or client does not time the connection out, for example during an
`AUTH_REQUIRED` wait.

**Terminal semantics.** The stream closes after a terminal state - `TASK_STATE_COMPLETED`,
`TASK_STATE_FAILED` or `TASK_STATE_CANCELED` - with the final `statusUpdate`
(`final: true`), plus the artifact when completed. `TASK_STATE_AUTH_REQUIRED` is not
terminal: the stream stays open while a human decides on the host. `SubscribeToTask` on an
already-terminal task returns `-32004` (`UNSUPPORTED_OPERATION`); read it with `GetTask`.

**Disconnect never cancels.** The stream only reads the job store. Closing the connection
(or the generator) stops delivery, not the task: the job keeps running and its events stay
durable for the next subscriber. Cancellation is explicit, through `CancelTask`.

**Not supported yet.** Push notifications (`PushNotificationConfig` methods) and non-text
parts (file or data) - send text only. The Agent Card advertises `streaming` from config
(`a2a.card.streaming`, true by default) and `pushNotifications: false`. A2A work is also
capped by the `a2a` policy in config: `allowed_mcp_tools` (default `ddg__*`, `fetch__*`) and
`allow_shell`/`allow_fleet` (both off by default).

**Skills and the A2A ceiling.** A message selects its staff role with
`message.metadata.skill`; with no skill it goes to `a2a.card.default_skill`
(`researcher`), and a skill not listed in `a2a.card.exposed_skills` is rejected with
`-32602` (`skill '<name>' is not exposed`). The default exposed skills are `researcher`,
`reviewer` and `drafter`:

| Skill | Card name | What it can do under the A2A ceiling |
|---|---|---|
| `researcher` | Research | `web_search`, the local knowledge base (`rag_query`), and MCP tools matching `a2a.allowed_mcp_tools` (`ddg__*`, `fetch__*` by default) |
| `reviewer` | Review | Read-only critique of the work it is sent; its `run_shell` is refused because A2A does not allow shell |
| `drafter` | Draft | Composes drafts and briefings and returns them in the reply; `write_draft` and `run_shell` are refused because A2A allows neither writes nor shell |

Exposing a role never widens its ceiling. Every A2A job runs as origin `a2a:<clientId>`,
and the `a2a` policy applies on top of each role's own `config/permissions.yaml`
allow-list: MCP tools outside `allowed_mcp_tools` are denied, and shell, fleet and draft
writes are refused unless the policy enables them (`allow_shell`, `allow_fleet`; writes
have no switch). Turn `allow_shell` on only if you want A2A callers to run a role's
allow-listed commands.

**At-most-once approvals.** An approval-gated MCP tool runs at most once per decision and
never after a rejection or a cancel. The approval node first checks the job's
cancellation, then an on-disk execution receipt (`state/approvals/<slug>.executed`)
before calling the tool; the receipt is written just before execution, so a resumed task
that finds one does not run again. A2A cannot approve - the task parks at
`TASK_STATE_AUTH_REQUIRED` and a human decides on the host - but the guarantees cover
every resume path. The operation matrix in `tests/test_a2a_at_most_once.py` proves them
against the real graph:

| Operation | Sequence | Guarantee |
|---|---|---|
| approve | run -> `AUTH_REQUIRED` -> resume `yes` | executed exactly once; a second `/jobs/{id}/resume` is `409` and a thread `/resume` reaches the finished graph - no second execution |
| reject | run -> `AUTH_REQUIRED` -> resume `no` | never executed, no receipt |
| cancel | run -> `AUTH_REQUIRED` -> `CancelTask` -> resume `yes` | the resume is refused (`result: cancelled`) and the tool never executes; later resumes stay refused |
| restart | crash after execution but before the checkpoint (receipt on disk) -> a fresh app resumes | reports `already executed` and never runs again |

The receipt is claimed with an existence check, not an atomic create, so two truly
concurrent resumes of the same interrupt are outside what the matrix guarantees.

**Smoke script.** `scripts/a2a_smoke.py` is a stdlib-only live client: it sends one message,
polls `GetTask` and prints the final task JSON. The token is read from `STAFFD_A2A_TOKEN`
only - it is never a command-line argument.

```bash
STAFFD_A2A_TOKEN=... python scripts/a2a_smoke.py "Summarize what staffd can do."
STAFFD_A2A_TOKEN=... python scripts/a2a_smoke.py --base-url http://127.0.0.1:4700 \
  --skill reviewer --timeout 60 "Review the last diff."
```

`--base-url` defaults to `$STAFFD_URL` or `http://127.0.0.1:4700`. Progress goes to stderr,
the task JSON to stdout. Exit codes: `0` reached a stable state, `1` RPC/HTTP error, `2` poll
timeout.

**Delegation (calling a peer).** staffd is also an A2A client: with a peer configured, the
executor can hand a message to another A2A agent with the `a2a_delegate` tool. Delegation is
disabled by default - `a2a.card.delegate_urls` is empty, so the executor has no such tool.
To add a peer, list its endpoint and give staffd a bearer token the peer accepts (read from
`STAFFD_A2A_TOKEN` by default, the same env var the inbound side uses), then restart:

```yaml
a2a:
  card:
    delegate_urls: [http://192.168.1.9:4700/a2a]   # peer A2A endpoints
```

- **URL allow-list.** A URL is allowed only when its exact origin - scheme, host and port,
  default ports normalised - matches a configured entry; path and query are ignored, and a
  malformed URL never matches. The rule is enforced twice: the tool refuses anything else
  before approval, and the approved-action executor re-checks it before attaching the bearer
  token.
- **Approval.** An allow-listed delegation always needs a human: the job parks at
  `awaiting_approval` and someone resumes it with `POST /jobs/{id}/resume` (`"yes"` or
  `"no"`). The usual at-most-once receipt applies, so one decision runs at most one
  delegation. A2A callers cannot approve: inside a dispatched sub-run a delegation request
  is refused (`approval not available inside a dispatched sub-run`).
- **Untrusted output.** The peer's reply comes back as a tool observation - data, not
  instructions. It is never parsed into tool calls and cannot widen the caller's tools or
  allow-list, and it is truncated to `a2a.card.max_text_chars` (marked `[truncated]`)
  before it enters the prompt. Treat it as text from a remote system however it is phrased.
- **Identity and skill.** The peer sees the caller as `clientId: staffd`. `skill` is
  optional and rides in the message metadata; the peer's `default_skill` applies when it
  is omitted.

## Trace capture

Every model turn is recorded to the `turns` table in `state/jobs.db`
(job id, role, model, messages, completion, tool calls, tokens, latency).
Export for training or debugging:

    python -m staffd.traces export --db <workspace>/state/jobs.db --out traces.jsonl
    python -m staffd.traces prune --db <workspace>/state/jobs.db --days 30

Retention is applied by an operator-run prune: `service.trace_retention_days: 30` in
`config/staff.yaml` is the documented default for `--days`, and automatic pruning is a
follow-up. Streaming runs (`/run/stream`, `/chat/stream`) are not traced yet - `/run/stream`
executes the graph synchronously in a worker thread, so the trace context must be set inside
that thread.
