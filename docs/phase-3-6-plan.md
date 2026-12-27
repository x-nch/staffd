# staffd Phases 3–6 — detailed plan, split for subagent execution

- **Date:** 2026-12-26
- **Baseline:** commit `04003de` (`feat(eng): Phase 2 - engineering pod staff and pipeline`) on `feat/staffd-spine`, pushed.
- **Test baselines:** working tree `810 passed`; committed tree `788 passed` (the difference is the pre-existing uncommitted voice/UI batch, which is not part of Phase 2).
- **Related:** `~/.xnch/chief-of-staff/docs/2026-12-25-mental-model-and-mapping.md`, `~/.xnch/chief-of-staff/journal/2026-12-26.md`.
- **Purpose:** finish the remaining 18 of the 25 agent roles from the AI-company diagram, and split the work so subagents running models of any quality can build correct, tested code.

---

## 0. What is already built (reuse, do not rebuild)

| Piece | Where | Notes |
|---|---|---|
| Staff node factory | `src/staffd/staff/eng.py` → `make_eng_node(role, prompt, *, allow_builder=False, fleet=False)` | tools: `run_shell`, `write_draft`, optional `fleet_exec`, optional `opencode_dispatch` (builder-only), MCP tools, toolset tools; validates `role`; maps approvals to `pending_approval` |
| Verdict parser | `src/staffd/staff/eng.py` → `verdict_from_result(text)` | first PASS/FAIL word, tolerant of `**PASS:**`, `Final Answer: PASS`; no verdict = `fail` |
| Explicit pod pipelines | `src/staffd/pod_graphs/eng.py`, registry `PIPELINES = {"eng": build_eng_pod_graph}` in `pod_graphs/__init__.py`; selected by `PodSpec.pipeline` | `config/staff.yaml` `eng_pod.pipeline: eng` |
| Generic pod loop | `src/staffd/pods.py` → `build_pod_graph(name, spec, member_nodes)` | `pod_supervisor` → member loop → FINISH; used by all pods without `pipeline` |
| Graph registration | `src/staffd/graph.py` → `staff_nodes` dict + pod registration | **new staff nodes must be added to `staff_nodes`** |
| Supervisor roster | `src/staffd/supervisor.py` → `ROSTER` (base staff) + pod names from `cfg.pods` | new pod roles are reached through their pod; direct `/run agent=<role>` works for any staff in `config/staff.yaml` |
| State | `src/staffd/state.py` → `StaffState` (messages, next, task, result, pending_approval, dispatch_depth, direct_agent, chat_model, style, stream_tokens, eng_attempts, qa_status, secops_status) | keep it small: IDs and verdicts, never business data |
| Event router | `POST /events/{source}` (token), dedupe `(source, event_id)` in `jobs.event_jobs`; `JobStore.create_event_job` | `tests/test_events_api.py` |
| CRM | `src/staffd/crm.py` (`CrmStore`), `src/staffd/tools/crm.py` (10 `crm_*` tools), `GET/POST /crm/deals`, `GET /crm/deals/{id}`, sqlite `~/.xnch/chief-of-staff/state/crm.db` | tables: companies, contacts, deals, activities, signals |
| Spend ledger + caps | `src/staffd/spend.py`, `GET /spend`, `BudgetExceeded` → HTTP 402; `config/staff.yaml` `budget: {daily_usd: 1.00, monthly_usd: 4.00, job_usd: 0.25}`; `ModelSpec.price_in_per_m/price_out_per_m`; `Capabilities.cost_tier` | `tests/test_spend.py` |
| Model routing | `src/staffd/routing.py` `ModelRouter` (fallback chain, circuit breaker, health probe) | see `config/models.yaml` |
| MCP (staffd) | `config/mcp.yaml`: `fetch`, `ddg`, `gmail` (write tools need approval), `calendar` (write tools need approval), `openrouter-admin` (read-only `or_*`, write disabled) | `openrouter-admin__or_overview`, `or_credits`, `or_models_user`, `or_activity`, `or_keys_list` also in `openrouter` toolset |
| Toolsets | `config/toolsets.yaml`: `pentagi`, `openrouter` (supervisor, planner), `crm` (supervisor, planner, researcher, drafter) | |
| Builtin tools | `run_shell` (allow-listed, no chaining/redirection), `write_draft` (drafts/, briefings/ only), `fleet_exec` (read-only allowlist per role), `fleet_restart` (approval-gated, sre only), `opencode_dispatch` (builder only) | |
| Local models | node-b llm-stack `:8765` → `ornith` (9B, ctx 65536), `qwen3-14b` (ctx 65536), stack 3; free OpenRouter: `free-glm` (`z-ai/glm-5.3:free`), `nemotron` (`nvidia/nemotron-3.5-lightning:free`); paid `subq` (`big-pickle` via opencode gateway) | 1× RTX 3090 24GB, ~18-21GB used with both local models + ragd |
| Current staff (17) | architect, backend, drafter, executor, fixer, frontend, ml_prompt, ops, planner, post-ideator, qa, recon, researcher, reviewer, secops, sre, supervisor | |
| Current pods | `eng_pod` (pipeline: eng), `growth_pod`, `revenue_pod`, `cs_pod` | |

### Known Phase 2 gaps to fix in P0
1. `config/staff.yaml` `opencode.agents` is `[chief-of-staff, night-shift]` — **`builder` is missing**, so `frontend`/`backend`/`ml_prompt` do not get the `opencode_dispatch` tool (`allow_builder and "builder" in cfg.opencode.agents`). Add `builder`.
2. `make_eng_node` hardcodes `if role == "sre": fleet_restart` and has no MCP filter; generalize before adding 18 roles.
3. No `local_only` privacy switch: all local roles chain to free OpenRouter models; revenue/CS roles handle customer email/contacts and must not send them to free cloud models.

---

## 1. Phase map

| Phase | Pod | Roles | Pipeline | Depends on | Est. effort |
|---|---|---|---|---|---|
| **P0** | Shared prerequisites | — | — | — | 1–1.5 d |
| **Phase 3** | Growth, Brand & Demand | 6 | `growth` | P0 | 4–7 d |
| **Phase 4** | BizDev, Partnerships & Revenue | 6 | `revenue` | P0 + CRM | 5–8 d |
| **Phase 5** | Post-sale Retention & Expansion | 3 | `cs` | P0 + usage data contract | 3–5 d |
| **Phase 6** | Executive & Governance + hardening | 3 | direct staff (no pod needed; optional `exec_pod`) | all above | 3–5 d |

Total remaining: **~16–27 engineering days**, 18 agent roles.

---

## 2. P0 — shared prerequisites (do first, sequentially)

### P0.1 Generalize the staff node factory

**Files:** `src/staffd/staff/eng.py`, `tests/test_eng_staff.py`

- Keep `make_eng_node(role, prompt, *, allow_builder=False, fleet=False)` name/behavior (existing tests monkeypatch `eng.invoke_with_resilience`), add:
  - `mcp_allow: tuple[str, ...] | None = None` — when set, keep only MCP tools whose server prefix is allowed: `{name: tool for name, tool in mcp_tools.items() if name.split("__", 1)[0] in mcp_allow}`. `None` = all (current behavior).
  - `allow_restart: bool = False` — add `fleet_restart` tool when True (instead of the hardcoded `if role == "sre"`).
- Export `make_staff_node = make_eng_node` (alias) so growth/revenue/cs modules can `from .eng import make_staff_node, verdict_from_result`.
- Also export `mcp_allow` filtering in the prompt's tool list (automatic since `mcp_tools` is filtered first).
- Tests: `make_staff_node` with `mcp_allow=("ddg","fetch")` exposes only those servers, with `allow_restart=False` no `fleet_restart` for sre? (sre passes `allow_restart=True` in `eng.py`). Update `sre_node = make_eng_node("sre", SRE_PROMPT, fleet=True, allow_restart=True)`.

**Done when:** `cd ~/xnchSystems/staffd && .venv/bin/pytest tests/test_eng_staff.py -q` passes and existing tests are untouched except added ones.

### P0.2 Privacy switch `local_only`

**Files:** `src/staffd/config.py`, `src/staffd/routing.py`, `tests/test_routing.py`

- `RoleRequirements`: add `local_only: bool = False`.
- In `ModelRouter.chain`, when `req.local_only` and `spec.provider is Provider.cloud` → skip that spec (before prompt-budget/key checks).
- Tests:
  - `local_only` role whose chain would otherwise include `free-glm`/`nemotron` returns only llm-stack specs.
  - A role without the flag still follows cloud fallbacks (existing behavior).
  - `load_config` parses `requires: {min_context: 8192, local_only: true}`.

**Used by:** all revenue and CS roles (customer PII), `strategist`, `finops`, `compliance`.

### P0.3 Add `builder` to staffd's opencode allow-list

**Files:** `config/staff.yaml`, `tests/test_api.py`

- `opencode.agents: [chief-of-staff, night-shift, builder]`
- Update `tests/test_api.py::test_agents_lists_staff_and_opencode` expected list.
- Verify `cd ~/xnchSystems/staffd && .venv/bin/pytest tests/test_api.py -q`.

### P0.4 Spend tools for agents

**Files:** `src/staffd/tools/spend.py` (new), `config/toolsets.yaml`, `tests/test_spend_tools.py` (new)

- `@tool def spend_summary() -> str` → `json.dumps(spend.summary(), sort_keys=True)`
- `@tool def spend_recent(limit: int = 20) -> str` → JSON list of the newest `limit` entries from `summary()["recent"]`
- Toolset `spend` in `config/toolsets.yaml` with both tools; assign `supervisor: [openrouter, crm, spend]`, `planner: [openrouter, crm, spend]`, and later `finops: [spend, openrouter]`.
- Tests: tools return JSON, missing spend config returns zeros (never raise).

### P0.5 State keys

**Files:** `src/staffd/state.py`, `tests/test_state.py` or existing state tests

Add to `StaffState`:
```python
    brand_status: str
    growth_attempts: int
    compliance_status: str
    revenue_attempts: int
    cs_status: str
```

**P0 done when:** full suite passes (`~/.venv/bin/pytest -q`) and `builder` appears in `/agents` `opencode` after a staffd restart.

---

## 3. Phase 3 — Growth, Brand & Demand pod (6 roles)

### 3.1 Roles

All new model roles: `provider: llm-stack`, `context_limit: 65536`, `max_prompt_chars: 48000`, `cost_tier: 0`, `requires: {min_context: 8192}`. Fallback `[supervisor-local]` (→ `free-glm` → `nemotron`). Public marketing data only, so cloud free fallback is allowed.

| Staff | Mission | Tools | Output contract |
|---|---|---|---|
| `market_intel` | Research a market/competitor question; trends, pricing shifts, audience notes. Cite URLs. | `web_search`, `rag_query`, `write_draft`; MCP `ddg`, `fetch` | `drafts/intel-<slug>.md`; final answer `INTEL: <path>` + 3 bullet findings with sources |
| `seo_docs` | Turn intel into SEO/docs drafts (page outline, copy, FAQ, internal links). No publishing. | `web_search`, `rag_query`, `write_draft`; MCP `ddg`, `fetch` | `drafts/seo-<slug>.md`; final answer `DRAFT: <path>` |
| `media` | Script/storyboard/asset brief for video/audio/visual. Does NOT render media. | `write_draft`, `rag_query` | `drafts/media-<slug>.md`; final answer `BRIEF: <path>` |
| `brand_guard` | Gate: check brand voice + factual consistency of drafts against cited sources. | `run_shell` (read drafts), `web_search`, `write_draft` | `brand_status` = `pass`/`fail`; final answer starts `PASS:` or `FAIL:` with reasons; notes in `drafts/brand-review-<slug>.md` |
| `social` | Draft community/social posts (X, LinkedIn, Reddit, Discord) ready for a human to post. Never posts. | `web_search`, `rag_query`, `write_draft` | `drafts/social-<slug>.md` |
| `growth_paid` | Conversion/paid-growth analysis and campaign drafts (copy, segments, A/B ideas). No ad account actions. | `web_search`, `rag_query`, `write_draft` | `drafts/ads-<slug>.md` |

MCP filter: `mcp_allow=("ddg", "fetch")` for `market_intel`, `seo_docs`, `brand_guard`, `social`, `growth_paid`, `media` (media may use none).

Permissions roles (in `config/permissions.yaml`): all 6 get `write_roots: [~/.xnch/chief-of-staff/drafts, ~/.xnch/chief-of-staff/briefings]`, `external: []`, read-only shell allowlist (`git status*`, `git log --oneline*`, `git diff*`, `ls *`, scoped `cat /Users/xnch/.xnch/chief-of-staff/*`, `cat /Users/xnch/.agents/skills/xnch-blog-publisher/*`); `brand_guard` also `cat /Users/xnch/.xnch/chief-of-staff/drafts/*`; no fleet needed.

`config/staff.yaml` staff entries (missions):
- `market_intel`: `Research markets, competitors, pricing and trends with cited sources.`
- `seo_docs`: `Draft SEO and documentation content from market intel; never publish.`
- `media`: `Write video, audio and visual scripts or asset briefs; never render heavy media.`
- `brand_guard`: `Gate drafts for brand voice and factual consistency; verdict PASS or FAIL.`
- `social`: `Draft social and community posts for human review; never post or message.`
- `growth_paid`: `Analyse conversion and paid growth; draft campaigns; never touch ad accounts.`

`pods.growth_pod.members: [market_intel, seo_docs, media, brand_guard, social, growth_paid]`, `pipeline: growth`.

### 3.2 Growth pipeline (`src/staffd/pod_graphs/growth.py`)

```
START -> market_intel -> Send(seo_docs, media) -> join brand_guard
brand_guard --pass--> social -> growth_paid -> END
brand_guard --fail & growth_attempts < 2--> retry -> Send(seo_docs, media)
brand_guard --fail & attempts >= 2--> END
any node pending_approval -> END (parent route_staff -> approval)
```
- `MAX_GROWTH_ATTEMPTS = 2`; `retry` increments `growth_attempts` and clears `brand_status`.
- Register `"growth": build_growth_pod_graph` in `src/staffd/pod_graphs/__init__.py`.
- Note: `_get_next` helper can be copied from `pod_graphs/eng.py` (`_gate_route`, `_unless_pending` style).

### 3.3 Work packages (each is one subagent task)

| ID | Task | Files | Tests | Acceptance |
|---|---|---|---|---|
| T3.1 | Prompts + nodes for `market_intel`, `seo_docs`, `media` | `src/staffd/staff/growth.py` (new), `config/models.yaml` (3 roles), `config/staff.yaml` (3 staff), `config/permissions.yaml` (3 roles), `src/staffd/graph.py` (register 3 in `staff_nodes`) | `tests/test_growth_staff.py` (new) | role nodes execute mocked `web_search` / `write_draft` with role check, reject wrong role, MCP filter only ddg/fetch |
| T3.2 | Prompts + nodes for `brand_guard`, `social`, `growth_paid` | same files | `tests/test_growth_staff.py` | `brand_guard` sets `brand_status` from `**PASS:**`, `PASS:`, `FAIL:`, prose -> `fail`; social/growth_paid have no send/post tools; prompts say draft-only |
| T3.3 | Growth pipeline | `src/staffd/pod_graphs/growth.py` (new), `pod_graphs/__init__.py`, `config/staff.yaml` (`growth_pod.pipeline: growth`, members) | `tests/test_growth_pod.py` (new) | supervisor -> growth_pod runs intel -> parallel branches -> brand_guard -> social -> growth_paid; brand FAIL triggers retry (architect-style) and stops after cap; approval bubbles; 6+ tests like `tests/test_eng_pod.py` |
| T3.4 | Live smoke | — | — | staffd restarted; `/agents` 4 pods; background `/run agent=growth_pod` with harmless prompt completes; spend rows show 6 roles; only drafts written; no email/post/calendar created |

**Phase 3 done when:** full suite green, live growth run completes end-to-end, all outputs only in `drafts/`, and a brand FAIL prevents `social`/`growth_paid` (unit test with scripted replies).

---

## 4. Phase 4 — BizDev, Partnerships & Revenue pod (6 roles)

### 4.1 Roles

**All 6 roles: `requires: {min_context: 8192, local_only: true}`** (customer PII: emails, contacts, CRM). Model role on local `ornith` only, no cloud fallback.

| Staff | Mission | Tools | Output contract |
|---|---|---|---|
| `intent_miner` | Find buying signals (hiring, funding, tech-stack changes), record signals in CRM | `web_search`, `rag_query`, `write_draft`; MCP `ddg`, `fetch`; toolset `crm` | `crm_add_signal` + `drafts/intent-<slug>.md` |
| `persona_researcher` | Research a person/company (public sources only) — pain points, context, conversation hooks | `web_search`, `rag_query`, `write_draft`; toolset `crm` | `drafts/persona-<slug>.md` |
| `partner_affiliate` | Find channel partners, affiliates, influencers, VCs; draft an approach | `web_search`, `rag_query`, `write_draft`; toolset `crm` | `drafts/partners-<slug>.md` |
| `personalizer` | Draft personalized outreach (email text, LinkedIn DM copy, voice-note script) for human approval | `rag_query`, `write_draft`; toolset `crm` | `drafts/outreach-<slug>.md`; never sends |
| `sdr` | Triage inbound, draft replies, propose calendar slots, log CRM activity | `write_draft`; toolset `crm`; MCP `gmail`, `calendar` (read-only calls run directly; send/create/update need approval) | `drafts/sdr-<slug>.md` + `crm_log_activity` |
| `deal_copilot` | Demo plan, ROI model, objection handling, redline notes for enterprise deals | `web_search`, `rag_query`, `write_draft`; toolset `crm` | `drafts/deal-<slug>.md` |

Rules baked into prompts:
- **LinkedIn is read-only forever** — never send messages or connection requests; never call `linkedin_send_message` / `linkedin_connect_with_person`. The LinkedIn MCP server is not enabled in `config/mcp.yaml` (commented out); persona research uses web search.
- **Email/calendar** actions only through staffd MCP tools; `mcp.yaml` classifies `send_*`, `draft_*`, `delete_*`, `modify_*` (Gmail) and `create_*`, `update_*`, `delete_*` (Calendar) as approval tools → they park in the approval node. Read-only (`search_emails`, `read_email`, `list_*`, `get_*`) run directly.
- Never print secrets or full customer data; keep summaries short; store artifacts in `drafts/`.

Permissions: `write_roots: [drafts, briefings]`; shell allowlist read-only (`ls *`, `cat /Users/xnch/.xnch/chief-of-staff/*`); no fleet.

`config/staff.yaml` staff entries and mission strings (exact):
- `intent_miner`: `Find buying-intent signals (hiring, funding, tech stack) and record them in the CRM.`
- `persona_researcher`: `Research prospects from public sources and produce persona notes.`
- `partner_affiliate`: `Find ecosystem, affiliate, influencer and investor partners; draft approaches.`
- `personalizer`: `Draft hyper-personalized outreach for human approval; never send.`
- `sdr`: `Triage inbound, draft replies, propose calendar slots and log CRM activity.`
- `deal_copilot`: `Support enterprise deals with demo plans, ROI models and redline notes.`

`pods.revenue_pod.members: [intent_miner, persona_researcher, partner_affiliate, personalizer, sdr, deal_copilot]`, `pipeline: revenue`.

### 4.2 Revenue pipeline (`src/staffd/pod_graphs/revenue.py`)

```
START -> intent_miner -> Send(persona_researcher, partner_affiliate)
      -> join personalizer -> sdr -> deal_copilot -> END
```
- If `intent_miner` returns `NO-OP`/no signals, the pipeline still runs the drafts with existing CRM data (safe).
- Any pending_approval (e.g. `sdr` calls `gmail__send_email` or `calendar__create_event`) ends the pod subgraph so the global approval node handles it; parent `route_staff` already routes `pending_approval` → `approval`.

### 4.3 Work packages

| ID | Task | Files | Tests | Acceptance |
|---|---|---|---|---|
| T4.1 | `local_only` flag tests + real config assertion for revenue roles | `tests/test_routing.py`, `tests/test_revenue_staff.py` | real config: all 6 revenue roles have `requires.local_only` and their chain has no cloud specs |
| T4.2 | Nodes/prompts for `intent_miner`, `persona_researcher`, `partner_affiliate`; `crm` toolset assignment | `src/staffd/staff/revenue.py` (new), configs, `graph.py` | `tests/test_revenue_staff.py` | tool call to `crm_add_signal` runs, wrong role rejected, mcp filter correct |
| T4.3 | Nodes/prompts for `personalizer`, `sdr`, `deal_copilot` | same | same | `sdr` calling `gmail__search_emails` read-only runs; `gmail__send_email` produces `pending_approval` (uses fake MCP or existing fake pattern); personalizer never sends |
| T4.4 | Revenue pipeline + live smoke | `src/staffd/pod_graphs/revenue.py`, `__init__.py`, `staff.yaml` | `tests/test_revenue_pod.py` | pipeline routes all 6; approval bubble test; live run writes drafts + CRM signal |

---

## 5. Phase 5 — Post-sale Retention & Expansion pod (3 roles)

### 5.1 Data contract (build first)

Customers/usage are not in any system yet. Define the single input:

`~/.xnch/chief-of-staff/state/customer_usage.json` (new, optional):
```json
{
  "customers": [
    {
      "company_id": "acme",
      "plan": "starter",
      "mrr_usd": 500.0,
      "active_users_30d": 12,
      "tickets_30d": 2,
      "last_seen": "2026-12-20",
      "notes": ""
    }
  ]
}
```
- `health_upsell` reads this file with `cat` (permission pattern `cat /Users/xnch/.xnch/chief-of-staff/state/customer_usage.json`).
- If missing or empty: it must answer `NO DATA:` and not invent numbers.
- Future: `/events/product` can update the CRM `signals`/`activities` tables instead; the JSON stays the fallback.

### 5.2 Roles (all `local_only: true`, local `ornith` only)

| Staff | Mission | Tools | Output |
|---|---|---|---|
| `onboarding` | Build an onboarding checklist and first-week messages for a new customer | `rag_query`, `write_draft`; toolset `crm`; MCP `gmail`, `calendar` (writes need approval) | `drafts/onboarding-<slug>.md` |
| `support` | L1/L2 triage: read support mail, draft replies, log ticket activity | `write_draft`; toolset `crm`; MCP `gmail`, `calendar` | `drafts/support-<slug>.md` + `crm_log_activity` |
| `health_upsell` | Score customer health from usage JSON + CRM, suggest upsell/care actions | `run_shell` (cat usage JSON), `write_draft`; toolset `crm` | `drafts/health-<slug>.md` |

Permissions: same read-only shell + drafts/briefings write roots; no fleet required (or read-only fleet if needed).

### 5.3 Pipeline (`pipeline: cs`)

```
START -> onboarding -> support -> health_upsell -> END
```
- `cs_status` state key set by `health_upsell`? Not required; set `cs_status` = "ok" on final answer, or leave for later.

### 5.4 Work packages

| ID | Task | Files | Tests | Acceptance |
|---|---|---|---|---|
| T5.1 | `customer_usage.json` contract + read helper (optional tool `customer_usage` python tool instead of shell) | `src/staffd/tools/customer_usage.py` (new), `toolsets.yaml` | `tests/test_cs_staff.py` | `cat` or tool returns JSON; missing file -> clear message |
| T5.2 | Nodes/prompts for `onboarding`, `support`, `health_upsell` | `src/staffd/staff/cs.py` (new), configs, `graph.py` | `tests/test_cs_staff.py` | each node runs with scripted model; support can call gmail read-only tool; send parks for approval |
| T5.3 | CS pipeline + live smoke | `src/staffd/pod_graphs/cs.py`, `__init__.py`, `staff.yaml` | `tests/test_cs_pod.py` | pipeline routes 3 roles, live run completes, no external sends |

---

## 6. Phase 6 — Executive & Governance + hardening

### 6.1 Roles

| Staff | Mission | Model role | Tools | Output |
|---|---|---|---|---|
| `strategist` | Decompose goals into OKRs, priorities and resource allocation | `strategist`: `qwen3-14b` local, `local_only: true` (business data) | `write_draft`, `run_shell` read-only (cat tasks/commitments/briefings), toolset `spend`, `crm` read | `briefings/okr-<date>.md`; final answer `OKR: <path>` |
| `finops` | Measure model spend, explain burn, recommend budget/model routing changes | `finops`: `qwen3-14b` local, `local_only: true` | `spend_summary`, `spend_recent`, toolset `openrouter` (read-only), `write_draft` | `drafts/finops-<date>.md` |
| `compliance` | Mandatory pre-outbound gate: PII/secrets, policy, legal claims, hallucination audit | `compliance`: `qwen3-14b` local, `local_only: true` | `run_shell` read-only, `write_draft`, deterministic scan helper | `compliance_status` pass/fail; `drafts/compliance-<slug>.md` |

### 6.2 Compliance helper (code, not prompt)

New `src/staffd/compliance.py`:
- `scan_text(text: str) -> list[str]` — returns findings for:
  - secret patterns: `sk-[A-Za-z0-9]{16,}`, `ghp_[A-Za-z0-9]{20,}`, `AKIA[0-9A-Z]{16}`, `-----BEGIN .*PRIVATE KEY-----`, `Bearer [A-Za-z0-9._-]{20,}`, `xox[baprs]-...`
  - obvious PII: email addresses, phone-like `+?[0-9][0-9 -]{8,}`
  - policy markers: `linkedin_send_message`, `connect_with_person`
- `scan_draft(path: Path) -> dict` → `{"path": ..., "findings": [...]}`
- `compliance_node` uses `scan_draft` on any draft paths mentioned in state messages/result and adds findings to its prompt/résult; final verdict via `verdict_from_result`.
- Tests: `tests/test_compliance.py` with fake strings; no real secrets.
- Wire into `approval_node`? **Optional**: in Phase 6, add a check in `apis` before marking a draft approved if `scan_draft` finds a secret → log warning and return 409? Keep this out unless requested; at minimum the `compliance` staff is a gate and the scan helper is available to it.

### 6.3 Hardening tasks

| ID | Task | Files | Tests | Acceptance |
|---|---|---|---|---|
| T6.1 | `strategist` staff + prompt | `staff/exec.py` (new) or reuse factory, configs, `graph.py` | `tests/test_exec_staff.py` | node runs with scripted model, writes briefing draft, role check |
| T6.2 | `finops` staff + spend tools assignment | same | same | finops node can call `spend_summary` (toolset tool), reads openrouter toolset |
| T6.3 | `compliance` staff + `compliance.py` scan helper | `src/staffd/compliance.py`, `staff/exec.py`, configs | `tests/test_compliance.py` | regex findings for test tokens/emails; PASS/FAIL verdict parsing |
| T6.4 | Eval/observability pass | docs + maybe `scripts/eval_smoke.sh` | manual | `/spend` and `state/jobs.db` `turns` table show saved turns (`sqlite3 ~/.xnch/chief-of-staff/state/jobs.db "SELECT COUNT(*) FROM turns"`); grep log shows no errors on a smoke run |
| T6.5 | Security/config hardening | node-b `ragd`/`ctxd` bind to 127.0.0.1 (needs restart decision); `config/staff.yaml` check `allow_unauthenticated` stays loopback-only; `vite` host decision documented (user chose LAN) | manual | `ss -ltnp` on node-b shows ragd/ctxd loopback only (if changed) |

### 6.4 Phase 6 done when
- All 3 executive staff exist and are unit-tested.
- `compliance` helper catches test secret/PII strings and passes clean text.
- `/spend` shows per-role totals; a finops run cites actual values.
- Full staffd suite green; live staffd restarted; all 4 pods + 3 executive staff visible in `/health` and `/agents`.

---

## 7. Subagent-driven execution protocol (mandatory)

### 7.1 Task card template

Give every subagent exactly this structure (fill the brackets):

```
TASK: <T3.1 ...>
REPO: /Users/xnch/xnchSystems/staffd (branch feat/staffd-spine)
BASELINE: run `cd /Users/xnch/xnchSystems/staffd && .venv/bin/pytest -q` first and note `<N> passed`
TOUCH ONLY: <exact file list>
DO NOT: git commit/push; restart staffd; ssh/docker/systemctl on hosts; touch other files; print secrets.
CONTRACT:
  <exact staff role name, model role, tools, state keys, config snippets, prompt rules>
TESTS TO ADD (file + exact test names + key assertions):
  - <...>
VERIFY (report exact output, both commands):
  cd /Users/xnch/xnchSystems/staffd && .venv/bin/pytest tests/<file> -q
  cd /Users/xnch/xnchSystems/staffd && .venv/bin/pytest -q
REPORT: files changed, exact pytest outputs, no commit.
```

### 7.2 Sequencing and parallelization

- **Sequential only** (shared files): P0.1 → P0.2 → P0.3 → P0.4 → P0.5; then each phase's staff/config work; then its pipeline; then live smoke.
- Shared files that must never be edited by two subagents at once: `src/staffd/graph.py`, `src/staffd/config.py`, `src/staffd/state.py`, `config/staff.yaml`, `config/models.yaml`, `config/permissions.yaml`, `config/toolsets.yaml`, `src/staffd/pod_graphs/__init__.py`, `tests/test_api.py`.
- **Can be parallel** (separate new files): a new `staff/<pod>.py` module + its `tests/test_<pod>_staff.py`; a new `pod_graphs/<pod>.py` + its `tests/test_<pod>_pod.py`; documentation.
- Always run the full suite after each task before dispatching the next.

### 7.3 Definition of done for every task (mechanically checked)

1. Only the listed files changed (`git status --short` reviewed by orchestrator).
2. New tests exist and pass; full suite passes with no regression from baseline.
3. Exact pytest outputs pasted in the report.
4. No secret values in code, config, tests, or logs.
5. No external action performed (no email/calendar/post/purchase); no service restart without user approval.

### 7.4 Guarantees that make any-quality-model output safe

- **Safety is code, not prompts:** permissions allowlists (`permissions.yaml`), approval protocol (`approvals.py` + `approval_protocol.py`), MCP tool classification (`mcp/registry.py`: forbidden > read_only > approval), budget caps (`spend.py`), `local_only` routing, role validation in every staff node.
- **Weak models cannot widen their own access:** every builtin tool call must pass `role` matching the staff node; toolset/MCP args are validated against their own schema; shell chaining/redirection tokens are rejected; write roots are limited to drafts/briefings; `linkedin_send_message`/`connect_with_person` are never registered.
- **Deterministic gates:** every gate parses a verdict with `verdict_from_result` (first PASS/FAIL word); absence of a verdict = `fail`; retry caps (`MAX_FIX_ATTEMPTS=2`) prevent infinite loops; `pending_approval` bubbles to the global approval node.
- **Small blast radius per task:** one file/module per subagent, explicit contract, explicit test assertions; the orchestrator reviews the diff and runs the suite.
- **Model quality is not assumed:** prompts must list exact JSON tool-call forms and available tools; no implicit knowledge; if the model emits XML frames/malformed JSON, `tool_loop.py` now parses XML or re-prompts and never surfaces raw tool JSON.

### 7.5 Model guidance (cost + privacy)

- Engineering / Growth (public data): local `ornith`/`qwen3-14b` first; free OpenRouter (`free-glm`, `nemotron`) as fallback; paid `subq` only as last resort. Note: `subq`/OpenCode Go tokens are expiring — if `subq` stops working, point its role (or fallbacks) to `free-glm`/`nemotron` or remove it; no code depends on the `subq` name except config.
- Revenue / CS / strategist / finops / compliance (PII or business data): `local_only: true` → local `ornith`/`qwen3-14b` only, never free cloud.
- Free OpenRouter tiers: rate-limited (`429`) and may log prompts; never send secrets or customer PII. Local models have no per-token cost; single RTX 3090 runs at most `ornith` + `qwen3-14b` together (ctx 65536), leave reservation for ragd embeddings.

### 7.6 Completion checklist per new staff role

- [ ] `<pod>.py` module with `make_staff_node(...)` node(s) and explicit prompt(s)
- [ ] `config/models.yaml` role (cost_tier 0; `local_only: true` for PII roles; fallbacks)
- [ ] `config/staff.yaml` staff entry (mission + model_role) and pod member list
- [ ] `config/permissions.yaml` role: least-privilege `shell_allow`, `write_roots` drafts/briefings, `external: []`, fleet only if needed + hosts.roles
- [ ] `src/staffd/graph.py` `staff_nodes` entry (all nodes, even pod members)
- [ ] `config/toolsets.yaml` assignment if CRM/gmail/spend/openrouter needed
- [ ] `tests/test_<pod>_staff.py` covering role/config/tool
- [ ] Pod pipeline + `tests/test_<pod>_pod.py` (if explicit pipeline)
- [ ] Full suite green, live staffd restart + `/health` + `/agents` + smoke run

---

## 8. Effort summary

| Work | Packages | Effort |
|---|---|---|
| P0 shared prerequisites | 5 | 1–1.5 d |
| Phase 3 Growth pod | 4 | 4–7 d |
| Phase 4 Revenue pod | 4 | 5–8 d |
| Phase 5 CS pod | 3 | 3–5 d |
| Phase 6 Executive/Governance + hardening | 5 | 3–5 d |
| **Total** | **21** | **16–27 engineering days** |

---

## 9. Open decisions

1. **Phase order:** 3 → 4 → 5 → 6 as planned (recommended; Growth needs no PII and no CRM dependencies, Revenue uses CRM, CS needs usage data, Executive last).
2. **`subq` replacement:** user said OpenCode Go tokens for SubQ are expiring and will be handled with another model. Confirm whether to (a) keep the `subq` role name but change its `model`/`base_url`/`api_key_env`, (b) replace `fallback: [subq]` with `[free-glm, nemotron]`, or (c) remove `subq` entirely. No code changes are needed for this; it's config only. Default recommendation: (b) for all Phase 3+ roles and fixer (`fixer.fallback: [subq]` → `[free-glm]`) until a paid model is configured.
3. **`builder` allow-list:** confirm adding `builder` to `config/staff.yaml` `opencode.agents` (required for the Phase 2 coder roles to actually edit code via opencode).
4. **Commit docs:** whether to commit this plan to the staffd repo (`docs/phase-3-6-plan.md`) or keep it only in the chief-of-staff workspace.
