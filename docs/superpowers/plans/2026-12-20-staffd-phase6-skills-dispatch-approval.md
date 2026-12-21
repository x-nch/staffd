# staffd Phase 6 - Skills, Subagent Dispatch, Approval Wiring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** staffd gains (1) skill discovery + a `load_skill` tool, (2) a `dispatch_agent` tool that runs another staff agent as an isolated subgraph, and (3) a real approval interrupt in the graph so approval-classified MCP tools execute only after a human "yes".

**Architecture:** `skills.py` (discovery/frontmatter), `dispatch.py` (subgraph runner behind an injectable callable), and a neutral `approval_protocol.py` exception consumed by `tool_loop`, the staff nodes, `approvals.py` and `graph.py`. The MCP registry raises `ApprovalRequired` instead of returning a bare marker string.

**Tech Stack:** Python 3.13, pydantic, LangGraph (StateGraph, interrupt, Command), LangChain messages, pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-staffd-fleet-architecture-design.md`

## Global Constraints

- Work in `~/xnchSystems/staffd` on the Mac; no git commits (AGENTS.md).
- No new dependencies.
- Backward compatible: no skills dirs / no MCP / no dispatch usage → behavior unchanged; existing 227 tests stay green.
- Security: skill bodies and dispatched-agent output are untrusted text observations - they can inform the model but never bypass tool permissions; approval-classified tools execute ONLY after an affirmative resume.
- Approval decisions are `yes/y/approve` (affirmative) vs anything else (rejected) - reuse the existing `approval_node` semantics.

---

### Task 1: Skill discovery + load_skill tool

**Files:**
- Create: `src/staffd/skills.py`, `src/staffd/tools/skills.py`
- Modify: `src/staffd/config.py` (SkillsConfig), `src/staffd/api.py` (wire dirs), `src/staffd/supervisor.py` (tool)
- Test: `tests/test_skills.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class SkillInfo:
    name: str
    description: str
    path: Path
    body: str

def parse_skill_md(text: str) -> tuple[dict, str]: ...   # frontmatter dict, body
def discover_skills(dirs: list[Path]) -> dict[str, SkillInfo]: ...  # first dir wins on name

class SkillsConfig(BaseModel):
    dirs: list[Path] = Field(default_factory=list)
    max_chars: int = 8000

def load_skill_tool(skills: dict[str, SkillInfo], max_chars: int = 8000) -> BaseTool: ...
```

`load_skill` returns `f"# Skill: {name}\n{body[:max_chars]}"`; unknown name returns `"unknown skill: <name> (available: ...)"` (an observation, not an exception - the model chooses).

- [ ] **Step 1: Failing tests** (`tests/test_skills.py`)

```python
from pathlib import Path
from staffd.skills import discover_skills, parse_skill_md


SKILL = "---\nname: demo\ndescription: A demo skill\ntags: [a, b]\n---\n\n# Demo\n\nDo the thing.\n"


def test_parse_frontmatter_and_body():
    meta, body = parse_skill_md(SKILL)
    assert meta["name"] == "demo"
    assert meta["tags"] == ["a", "b"]
    assert body.lstrip().startswith("# Demo")


def test_discover_first_dir_wins(tmp_path):
    (tmp_path / "a" / "demo").mkdir(parents=True)
    (tmp_path / "a" / "demo" / "SKILL.md").write_text(SKILL)
    (tmp_path / "b" / "demo").mkdir(parents=True)
    (tmp_path / "b" / "demo" / "SKILL.md").write_text(SKILL.replace("A demo skill", "second"))
    skills = discover_skills([tmp_path / "a", tmp_path / "b"])
    assert skills["demo"].description == "A demo skill"


def test_load_skill_tool_truncates_and_reports_unknown(tmp_path):
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "SKILL.md").write_text(SKILL + "x" * 100)
    skills = discover_skills([tmp_path])
    tool = load_skill_tool(skills, max_chars=50)
    assert "unknown skill" in tool.invoke({"name": "nope"})
    out = tool.invoke({"name": "demo"})
    assert out.startswith("# Skill: demo")
    assert len(out) <= 50 + 20
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** `skills.py`:

```python
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class SkillInfo:
    name: str
    description: str
    path: Path
    body: str


def parse_skill_md(text: str) -> tuple[dict, str]:
    if text.startswith("---"):
        _, fm, body = text.split("---", 2)
        return yaml.safe_load(fm) or {}, body
    return {}, text


def discover_skills(dirs: list[Path]) -> dict[str, SkillInfo]:
    found: dict[str, SkillInfo] = {}
    for d in dirs:
        for path in sorted(Path(d).glob("*/SKILL.md")):
            meta, body = parse_skill_md(path.read_text())
            name = meta.get("name") or path.parent.name
            found.setdefault(name, SkillInfo(name, meta.get("description", ""), path, body))
    return found
```

and `tools/skills.py` with a `@tool load_skill(name: str) -> str` closure factory (follow the existing tool style in `tools/`).

- [ ] **Step 4: Wire** - `staff.yaml` may add `skills: {dirs: [...]}` (default: `[~/.agents/skills]` when the key is absent? NO - keep explicit: empty default; the real dirs land in Task 5-equivalent config edits only if the user asks). In `api.py` discover once at startup and pass the tool into the supervisor's tools dict; the supervisor prompt gains one line: "You can load a skill with {\"tool\": \"load_skill\", \"args\": {\"name\": \"<skill>\"}}."
- [ ] **Step 5: Full suite green.**

---

### Task 2: Subagent dispatch tool

**Files:**
- Create: `src/staffd/dispatch.py`
- Modify: `src/staffd/supervisor.py`, `src/staffd/state.py` (dispatch_depth)
- Test: `tests/test_dispatch.py`

**Interfaces:**
- Produces:

```python
DispatchRunner = Callable[[str, str, dict], str]   # (agent, prompt, config) -> result text
MAX_DISPATCH_DEPTH = 2

def make_dispatch_tool(agent_names: list[str], runner: DispatchRunner,
                       depth: int) -> BaseTool: ...
```

- `StaticState` gains `dispatch_depth: int` (default 0).
- The supervisor node builds the tool per invocation: `make_dispatch_tool(sorted(cfg.staff), runner, state.get("dispatch_depth", 0))`.
- Default runner (in `api.py` wiring, where the compiled graph lives):

```python
def _run_subgraph(agent: str, prompt: str, parent_cfg: dict) -> str:
    thread = f"{parent_cfg['configurable']['thread_id']}:sub:{uuid.uuid4().hex[:8]}"
    sub_cfg = {"configurable": {**parent_cfg["configurable"], "thread_id": thread,
                                "dispatch_depth": parent_cfg["configurable"].get("dispatch_depth", 0) + 1}}
    out = graph.invoke({"messages": [HumanMessage(prompt)], "dispatch_depth": sub_cfg["configurable"]["dispatch_depth"]}, config=sub_cfg)
    return out.get("result") or (out["messages"][-1].content if out.get("messages") else "")
```

- Depth guard: `depth >= MAX_DISPATCH_DEPTH` → tool returns `"dispatch refused: max depth reached"`.
- Unknown agent → `"unknown agent: <name> (available: ...)"`.

- [ ] **Step 1: Failing tests** - fake runner recording calls; assert: known agent dispatches once and returns runner text; unknown agent refused without calling runner; depth == MAX refused; depth forwarded to runner config.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** `dispatch.py` and the supervisor wiring (the tool joins the supervisor's tools dict; the supervisor prompt gains the JSON shape).
- [ ] **Step 4: Full suite green.**

---

### Task 3: Approval protocol - typed signal from MCP tools

**Files:**
- Create: `src/staffd/approval_protocol.py`
- Modify: `src/staffd/mcp/registry.py`, `src/staffd/staff/tool_loop.py`
- Test: `tests/test_tool_loop.py`, `tests/test_mcp_registry.py`

**Interfaces:**
- Produces:

```python
class ApprovalRequired(Exception):
    def __init__(self, tool: str, arguments: dict) -> None: ...
```

- Registry: approval-classified tools raise `ApprovalRequired(tool_name, args)` from `_run` instead of returning the marker string (read_only still executes; forbidden still unregistered).
- `tool_loop.run_tool_loop`: when `tools[name].invoke(args)` raises `ApprovalRequired`, stop the loop and return:

```python
{"result": f"approval required for {exc.tool}",
 "approval": {"tool": exc.tool, "arguments": exc.arguments},
 "messages": [*produced, AIMessage(f"approval required for {exc.tool}")]}
```

- [ ] **Step 1: Failing tests** - tool_loop with a tool raising ApprovalRequired returns the approval dict and does not call the model again; registry approval tool raises with name+args (counting fake: server not hit).
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Full suite green** (update tests that asserted the marker string).

---

### Task 4: Approval node in the graph + execution on resume

**Files:**
- Modify: `src/staffd/approvals.py`, `src/staffd/graph.py`, `src/staffd/api.py`, `src/staffd/staff/executor.py`, `src/staffd/staff/ops.py`, `src/staffd/staff/researcher.py`
- Test: `tests/test_approval_roundtrip.py`, `tests/test_graph_routing.py`

**Interfaces:**
- `pending_approval` dict gains `tool: str | None` and `arguments: dict | None`.
- `approval_node` behavior: write the draft, `interrupt(...)`; on an affirmative resume, if `tool` is set, execute it through the registry obtained from `config["configurable"]["mcp_registry"]` (call the underlying client, bypassing the approval policy since a human said yes - expose `McpRegistry.execute_approved(tool, arguments) -> str`), append the tool output as a `HumanMessage("Tool result: ...")`, and set `result`. On rejection: mark the draft rejected, no execution.
- Node wiring: every staff node that can receive an `approval` from `run_tool_loop` sets `pending_approval = {"slug": f"mcp-{tool}-{timestamp}", "action": f"MCP tool {tool}", "target": tool.split('__')[0], "body": json.dumps(arguments), "tool": tool, "arguments": arguments}`.
- `graph.py`: add an `approval` node; each staff node gets a conditional edge: `pending_approval` set → `approval`, else → `supervisor`; `approval` → `supervisor`.
- `api.py` `_cfg`: add `"mcp_registry": registry` (and `"dispatch_depth": 0` default for top-level runs).

- [ ] **Step 1: Failing tests** - graph-level with a fake registry tool classified approval: run job → interrupt with pending_approval (draft file exists, status pending) → `Command(resume="yes")` → tool executed exactly once (counting fake) → final result contains the tool output → draft marked approved. Resume "no" → not executed, draft rejected. Forbidden tool never produces an approval interrupt.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** per the interfaces, keeping the existing `approval_node` draft semantics.
- [ ] **Step 4: Full suite green.**

---

### Task 5: Docs + real config

**Files:**
- Modify: `README.md`, `config/staff.yaml` (skills dirs commented, not enabled)

- [ ] **Step 1:** README sections: "Skills" (dirs, first-dir-wins, untrusted-body rule), "Subagent dispatch" (depth limit 2, isolated thread, result as observation), "Approvals" (marker → typed exception → interrupt → resume executes exactly once; forbidden tools never reach it).
- [ ] **Step 2:** Add commented example lines in `staff.yaml`:
  `# skills dirs: [~/.agents/skills]` - not enabled by default.
- [ ] **Step 3:** Full suite green.
