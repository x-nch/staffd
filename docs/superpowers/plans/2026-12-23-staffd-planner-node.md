# staffd planner node Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a `planner` staff member to the staffd supervisor graph so ambiguous or multi-step requests get decomposed into an ordered, staff-assigned plan before execution.

**Architecture:** A new `staff/planner.py` node modeled on `drafter.py` (tool loop over `write_draft` + `run_shell`, role `planner`). It is registered in the LangGraph, added to the supervisor ROSTER with one routing sentence, and backed by role entries in `models.yaml`, `staff.yaml` and `permissions.yaml`. Plans are saved to `~/.xnch/chief-of-staff/drafts/` and returned as the node result, which flows back into the supervisor loop via `messages`.

**Tech Stack:** Python 3.13, LangGraph, LangChain fake chat models for tests, pytest (`asyncio_mode=auto`).

**Spec:** `docs/superpowers/specs/2026-12-23-staffd-planner-node-design.md`

## Global Constraints

- No new dependencies; stdlib-first (repo rule).
- Do not commit or push unless explicitly asked (repo rule overrides the plan's usual commit steps).
- Full suite (`pytest` from `~/xnchSystems/staffd`) must stay green: 300+ existing tests.
- Follow repo style: annotated signatures, lowercase generics, no comments unless they explain non-obvious constraints.
- The planner never takes external actions: its only tools are `write_draft` and read-only `run_shell`.
- Plans live in `drafts/` only; `kind: briefings` is rejected for the planner.

---

### Task 1: Planner staff node

**Files:**
- Create: `src/staffd/staff/planner.py`
- Test: `tests/test_planner.py`

**Interfaces:**
- Consumes: `invoke_with_resilience` from `..models`, `run_shell`/`write_draft` from `..tools`, `merge_toolset_tools`/`run_tool_loop` from `.tool_loop`.
- Produces: `planner_node(state: StaffState, config: RunnableConfig) -> dict` (returns `run_tool_loop`'s `{"result", "messages"}` dict). Later tasks reference the module as `staffd.staff.planner` and the role name `"planner"`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_planner.py
"""Planner staff node: decompose a request into a plan saved under drafts/."""

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage

from staffd.config import (
    AppConfig,
    ModelsConfig,
    ModelSpec,
    PermissionSet,
    PermissionsConfig,
    Provider,
    ServiceConfig,
    StaffSpec,
)
from staffd.staff import planner  # noqa: F401 - registers the submodule as staff.planner
from staffd.tools import workspace


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def make_cfg() -> AppConfig:
    return AppConfig(
        staff={"planner": StaffSpec(mission="plan", model_role="planner")},
        models=ModelsConfig(
            default_role="planner",
            roles={
                "planner": ModelSpec(
                    provider=Provider.llm_stack, model="ornith", base_url="http://x"
                )
            },
        ),
        permissions=PermissionsConfig(roles={"planner": PermissionSet()}),
        service=ServiceConfig(),
    )


def _configure(tmp_path) -> None:
    workspace.configure_permissions(
        PermissionsConfig(
            roles={"planner": PermissionSet(write_roots=[tmp_path / "drafts"])}
        )
    )


def test_planner_node_writes_plan_file(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    call = (
        '{"tool": "write_draft", "args": {"slug": "plan-recon", '
        '"content": "1. ops: check node-a\\n2. executor: implement", "role": "planner"}}'
    )
    model = _scripted([call, "saved drafts/plan-recon.md"])
    monkeypatch.setattr(
        staff.planner,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("plan the recon work")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"] == "saved drafts/plan-recon.md"
    assert "executor" in (tmp_path / "drafts/plan-recon.md").read_text()


def test_planner_node_rejects_non_planner_role(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    call = (
        '{"tool": "write_draft", "args": {"slug": "x", '
        '"content": "y", "role": "ops"}}'
    )
    model = _scripted([call])
    monkeypatch.setattr(
        staff.planner,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("plan it")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "role" in out["result"]
    assert not (tmp_path / "drafts/x.md").exists()


def test_planner_node_rejects_briefings_kind(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    call = (
        '{"tool": "write_draft", "args": {"slug": "x", "content": "y", '
        '"role": "planner", "kind": "briefings"}}'
    )
    model = _scripted([call])
    monkeypatch.setattr(
        staff.planner,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("plan it")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "kind" in out["result"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_planner.py -v`
Expected: FAIL - `AttributeError: module 'staffd.staff' has no attribute 'planner'` (or import error).

- [ ] **Step 3: Write the minimal implementation**

```python
# src/staffd/staff/planner.py
from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import run_shell, write_draft
from .tool_loop import merge_toolset_tools, run_tool_loop

PROMPT = (
    "You have exactly these tools: write_draft, run_shell. Never invent tool names. "
    "You can read workspace files with run_shell limited to your shell allowlist. "
    "You are the planner staff member: turn the request into a short ordered plan "
    "before the staff executes it. Each step names exactly one staff member (ops, "
    "researcher, drafter, executor, reviewer) and its acceptance check; resolve "
    "unknowns as explicit first steps; at most 10 steps; if the request is already "
    "single-step, say so in one line. Save the plan first with write_draft: "
    '{"tool": "write_draft", "args": {"slug": "plan-<short-kebab-slug>", '
    '"content": "<markdown plan>", "role": "planner", "kind": "drafts"}}. '
    "The slug must be a single filename component: no slashes, no '..'. Then reply "
    "with the plan itself. You never take external actions."
)


def _validate(name: str, args: dict) -> str | None:
    if name == "run_shell":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if args.get("role") != "planner":
            return "'role' must be 'planner'"
        return None
    slug = args.get("slug")
    if not isinstance(slug, str) or not slug.strip():
        return "missing or non-string 'slug'"
    content = args.get("content")
    if not isinstance(content, str) or not content.strip():
        return "missing or non-string 'content'"
    if args.get("role") != "planner":
        return "'role' must be 'planner'"
    kind = args.get("kind", "drafts")
    if not isinstance(kind, str) or not kind.strip():
        return "non-string 'kind'"
    if kind != "drafts":
        return "'kind' must be 'drafts' for the planner"
    return None


def planner_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]

    def invoke(messages):
        return invoke_with_resilience("planner", cfg.models, messages)

    configured = config["configurable"].get("toolset_tools", {}).get("planner", {})
    tools, extra = merge_toolset_tools(
        {"write_draft": write_draft, "run_shell": run_shell}, configured
    )
    prompt = PROMPT
    if extra:
        prompt += " You can also call these toolset tools the same JSON way: " + "; ".join(
            f"{name} - {tool.description}" for name, tool in extra.items()
        )

    def validate(name: str, args: dict) -> str | None:
        if name in extra:
            return None
        return _validate(name, args)

    return run_tool_loop(invoke, prompt, state.get("messages", []), tools, validate)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_planner.py -v`
Expected: 3 passed.

- [ ] **Step 5: Regression check the sibling node**

Run: `pytest tests/test_drafter.py tests/test_tool_loop.py -q`
Expected: all pass (no shared behavior changed).

No commit step - repo rule: never commit unless asked.

---

### Task 2: Graph and supervisor wiring

**Files:**
- Modify: `src/staffd/supervisor.py:17` (`ROSTER`) and `src/staffd/supervisor.py:19-29` (`PROMPT`)
- Modify: `src/staffd/graph.py:7` (import), `:24-30` (node registration), `:31` (`nodes`), `:44-50` (route map), `:51` (staff loop)
- Test: `tests/test_graph_routing.py`

**Interfaces:**
- Consumes: `planner.planner_node` from Task 1, role name `"planner"`.
- Produces: supervisor may route to `"planner"`; `planner` is a valid graph entry via `direct_agent`; nothing else changes for existing routes.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_graph_routing.py` (after `test_supervisor_routes_to_researcher_then_finishes`):

```python
def test_supervisor_routes_to_planner_then_executor_then_finishes(monkeypatch):
    from staffd import staff, supervisor

    cfg = make_cfg()
    sup_model = _scripted(["planner", "executor", "FINISH"])
    planner_model = _scripted(["1. executor: list the staff module files"])
    executor_model = _scripted(["listed: planner.py is present"])
    _patch_invoke(monkeypatch, supervisor, sup_model)
    _patch_invoke(monkeypatch, staff.planner, planner_model)
    _patch_invoke(monkeypatch, staff.executor, executor_model)
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("plan and do it")]},
        config={"configurable": {"thread_id": "t-plan", "app_config": cfg}},
    )
    assert "planner.py is present" in out["result"]
    plan_seen = any(
        "executor: list the staff module files" in m.content
        for m in out["messages"]
        if isinstance(m, AIMessage)
    )
    assert plan_seen
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `pytest tests/test_graph_routing.py::test_supervisor_routes_to_planner_then_executor_then_finishes -v`
Expected: FAIL - `AttributeError: module 'staffd.staff' has no attribute 'planner'`.

- [ ] **Step 3: Implement the wiring**

`src/staffd/supervisor.py` - ROSTER:

```python
ROSTER = ("ops", "researcher", "drafter", "executor", "reviewer", "planner")
```

`src/staffd/supervisor.py` - add one sentence to `PROMPT` right after the roster sentence:

```python
    "If the request is ambiguous, multi-step, or needs decomposition, choose planner "
    "first; then dispatch each step it names. "
```

`src/staffd/graph.py`:

```python
from .staff import assistant, drafter, executor, ops, planner, post_ideator, researcher, reviewer
```

```python
    g.add_node("planner", planner.planner_node)
```

```python
    nodes = {name: name for name in ("supervisor", "ops", "researcher", "drafter", "executor", "reviewer", "planner", "post-ideator")}
```

```python
            "reviewer": "reviewer",
            "planner": "planner",
            "FINISH": END,
```

```python
    for name in ("ops", "researcher", "drafter", "executor", "reviewer", "planner", "post-ideator"):
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_graph_routing.py -v`
Expected: all pass, including the new planner test.

- [ ] **Step 5: Regression check dispatch and entry routing**

Run: `pytest tests/test_dispatch.py tests/test_routing.py tests/test_api.py -q`
Expected: all pass.

No commit step - repo rule.

---

### Task 3: Role configuration (models, staff, permissions)

**Files:**
- Modify: `config/models.yaml` (add `planner` role after `reviewer`)
- Modify: `config/staff.yaml` (add `planner` staff entry after `reviewer`)
- Modify: `config/permissions.yaml` (add `planner` role after `reviewer`)
- Test: `tests/test_permissions.py`

**Interfaces:**
- Consumes: role name `"planner"` from Tasks 1-2.
- Produces: production config so `invoke_with_resilience("planner", ...)` resolves a model, the supervisor can dispatch `planner`, and `write_draft`/`check_shell` enforce the planner policy.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_permissions.py`:

```python
@pytest.fixture(scope="module")
def planner_policy():
    return load_config(CONFIG_DIR).permissions.roles["planner"]


@pytest.mark.parametrize(
    "cmd",
    [
        "ls ~/.xnch/chief-of-staff",
        "cat ~/.xnch/chief-of-staff/tasks.md",
        "cat ~/.xnch/chief-of-staff/commitments.md",
        "cat ~/.xnch/chief-of-staff/inbox.md",
        "git status -sb",
        "git log --oneline -5",
    ],
)
def test_planner_config_allows_workspace_reads(planner_policy, cmd):
    check_shell(planner_policy, cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "rm -rf ~/.xnch",
        "ssh node-b systemctl restart llm-stack",
        "curl http://evil",
    ],
)
def test_planner_config_denies_writes_and_fleet(planner_policy, cmd):
    with pytest.raises(PermissionDenied):
        check_shell(planner_policy, cmd)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_permissions.py -k planner -v`
Expected: FAIL - `KeyError: 'planner'`.

- [ ] **Step 3: Add the configuration**

`config/models.yaml` - add after the `reviewer` block:

```yaml
  planner:
    provider: llm-stack
    model: ornith
    base_url: http://127.0.0.1:8765
    api_key_env: null
    fallback: [supervisor-local]
    capabilities: {native_tools: false, context_limit: 65536, max_prompt_chars: 24000}
    requires: {min_context: 8192}
```

`config/staff.yaml` - add after the `reviewer` entry:

```yaml
  planner:
    mission: Decompose ambiguous or multi-step requests into an ordered staff-assigned plan.
    model_role: planner
```

`config/permissions.yaml` - add after the `reviewer` block:

```yaml
  planner:
    shell_allow:
    - ls ~/.xnch/chief-of-staff*
    - cat ~/.xnch/chief-of-staff/tasks.md
    - cat ~/.xnch/chief-of-staff/commitments.md
    - cat ~/.xnch/chief-of-staff/inbox.md
    - git status*
    - git log --oneline*
    write_roots:
    - ~/.xnch/chief-of-staff/drafts
    external: []
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_permissions.py tests/test_config.py -v`
Expected: all pass.

- [ ] **Step 5: Run the full suite**

Run: `pytest -q` from `~/xnchSystems/staffd`
Expected: all tests pass (300+).

No commit step - repo rule. Live rollout (owner-approved staffd restart + one real request through the console) follows after the suite is green.

---

## Self-review notes

- Spec coverage: node (Task 1), routing/graph (Task 2), config/permissions/rollout precondition (Task 3), tests (all tasks). Live rollout requires owner approval and is intentionally outside the plan's executable steps.
- No placeholders: every code step contains full code.
- Type consistency: `planner_node`, role `"planner"`, `staff.planner` used identically in every task.
