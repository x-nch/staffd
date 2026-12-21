# staffd Toolsets - Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `toolsets.yaml` lets the operator define named toolsets (python entry points, templated bash tools, MCP tools) and assign them to staff roles, with a reload endpoint.

**Architecture:** `src/staffd/toolsets.py` holds pydantic models, a python entry-point resolver, a bash-tool factory that reuses `run_shell` (so every existing permission/timeout/cap check applies), and a `ToolsetRegistry` that resolves toolsets per role at startup and on `POST /admin/reload`.

**Tech Stack:** Python 3.13, pydantic, importlib, langchain BaseTool, pytest.

**Spec:** this plan's Design section (approved in conversation 2026-12-20); it extends `docs/superpowers/specs/2026-12-19-staffd-fleet-architecture-design.md`.

## Global Constraints

- Work in `~/xnchSystems/staffd` on the Mac; no git commits (AGENTS.md).
- No new dependencies.
- Backward compatible: no `toolsets.yaml` -> empty registry, nodes behave exactly as today.
- A toolset grants nothing by itself: bash goes through `run_shell` (role shell policy), MCP approval tools still interrupt, python tools are only what the operator listed.
- Never import from model output - only from operator config.
- Tests: `.venv/bin/python -m pytest` when `.venv` exists.

## File Structure

- Modify: `src/staffd/config.py` (toolsets config), `src/staffd/api.py` (registry wiring, reload endpoint, `_cfg`), `src/staffd/staff/{ops,executor,researcher}.py` (merge toolset tools).
- Create: `src/staffd/toolsets.py`, `config/toolsets.yaml.example`, tests `tests/test_toolsets.py`, `tests/test_toolsets_api.py`.

---

### Task 1: Toolsets config

**Files:**
- Modify: `src/staffd/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:

```python
class BashParam(BaseModel):
    type: str = "string"          # string | integer | number | boolean
    required: bool = True
    description: str = ""

class BashToolSpec(BaseModel):
    name: str
    description: str = ""
    command: str                                  # "df -h {path}"
    params: dict[str, BashParam] = Field(default_factory=dict)

class ToolsetSpec(BaseModel):
    python: list[str] = Field(default_factory=list)      # "module:function"
    bash: list[BashToolSpec] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)         # "server__tool"

class ToolsetAssignments(BaseModel):
    roles: dict[str, list[str]] = Field(default_factory=dict)

class ToolsetsConfig(BaseModel):
    toolsets: dict[str, ToolsetSpec] = Field(default_factory=dict)
    agents: ToolsetAssignments = Field(default_factory=ToolsetAssignments)
```

- `AppConfig` gains `toolsets: ToolsetsConfig = Field(default_factory=ToolsetsConfig)`; `load_config` reads `toolsets.yaml` (dict form) if present.

- [ ] **Step 1: Failing test** (in `tests/test_config.py`, extend `_load` with a `toolsets=` param)

```python
def test_toolsets_parse_and_default(tmp_path):
    cfg = _load(tmp_path, toolsets={
        "toolsets": {
            "research": {
                "python": ["staffd.tools.web:web_search_tool"],
                "bash": [{"name": "disk", "command": "df -h {path}",
                          "params": {"path": {"type": "string"}}}],
                "mcp": ["ddg__search"],
            },
        },
        "agents": {"roles": {"researcher": ["research"]}},
    })
    ts = cfg.toolsets.toolsets["research"]
    assert ts.python == ["staffd.tools.web:web_search_tool"]
    assert ts.bash[0].params["path"].required is True
    assert cfg.toolsets.agents.roles["researcher"] == ["research"]
    # no file -> empty
    assert _load(tmp_path / "other").toolsets.toolsets == {}
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** the models + loader branch (`if (p := config_dir / "toolsets.yaml").exists(): raw = _load_yaml(p); toolsets = ToolsetsConfig(**raw) if isinstance(raw, dict) else ToolsetsConfig()`).
- [ ] **Step 4: Verify pass.**

---

### Task 2: Python entry-point resolver

**Files:**
- Create: `src/staffd/toolsets.py`
- Test: `tests/test_toolsets.py`

**Interfaces:**
- Produces:

```python
class ToolsetError(RuntimeError): ...

def resolve_python_tool(ref: str) -> BaseTool: ...
```

Rules: `module:function` (exactly one colon); importlib.import_module + getattr; result must be a `BaseTool` or a no-arg factory returning one; anything else (missing module, missing attr, wrong type) raises `ToolsetError` naming the ref.

- [ ] **Step 1: Failing tests**

```python
from staffd.toolsets import ToolsetError, resolve_python_tool


def test_resolve_tool_and_factory():
    assert resolve_python_tool("staffd.tools.workspace:write_draft").name == "write_draft"
    # load_skill_tool is a factory: it needs an arg, so it must be rejected
    import pytest
    with pytest.raises(ToolsetError):
        resolve_python_tool("staffd.tools.skills:load_skill_tool")


def test_resolve_rejects_bad_refs():
    import pytest
    for ref in ("nocolon", "a:b:c", "no.such.module:x", "staffd.tools.workspace:nope"):
        with pytest.raises(ToolsetError):
            resolve_python_tool(ref)
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** (importlib; `isinstance(obj, BaseTool)` else try `obj()` and check again; wrap every failure in `ToolsetError`).
- [ ] **Step 4: Verify pass.**

---

### Task 3: Templated bash tool

**Files:**
- Modify: `src/staffd/toolsets.py`
- Test: `tests/test_toolsets.py`

**Interfaces:**
- Consumes: `BashToolSpec`, `run_shell` (`staffd.tools.shell`).
- Produces: `make_bash_tool(spec: BashToolSpec, role: str) -> BaseTool`

Behavior: the tool's args schema is built from `spec.params` (pydantic `create_model`); the command is `spec.command.format(**{name: str(value) for declared params only})`; undeclared placeholders or extra args raise a validation error; execution delegates to `run_shell.invoke({"command": rendered, "role": role})`, so forbidden tokens, shell_allow, timeout and output cap all apply unchanged.

- [ ] **Step 1: Failing tests**

```python
def test_bash_tool_renders_and_runs_through_shell_policy():
    from staffd.config import BashParam, BashToolSpec, PermissionSet
    from staffd.tools import shell
    from staffd.toolsets import make_bash_tool

    shell.configure_permissions(PermissionSet(shell_allow=["df -h *"]))
    tool = make_bash_tool(
        BashToolSpec(name="disk", command="df -h {path}",
                     params={"path": BashParam(description="path")}), role="ops")
    out = tool.invoke({"path": "/"})
    assert "Filesystem" in out or "/" in out


def test_bash_tool_rejects_undeclared_param():
    import pytest
    from staffd.config import BashToolSpec
    from staffd.toolsets import make_bash_tool

    tool = make_bash_tool(BashToolSpec(name="x", command="uptime"), role="ops")
    with pytest.raises(Exception):
        tool.invoke({"bogus": "1"})


def test_bash_tool_inherits_shell_policy():
    from staffd.config import BashParam, BashToolSpec, PermissionSet
    from staffd.tools import shell
    from staffd.toolsets import make_bash_tool

    shell.configure_permissions(PermissionSet(shell_allow=["echo *"]))
    tool = make_bash_tool(
        BashToolSpec(name="disk", command="df -h {path}",
                     params={"path": BashParam()}), role="ops")
    out = tool.invoke({"path": "/; reboot"})     # chaining token + not allowlisted
    assert "denied" in out.lower() or "not allowed" in out.lower()
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** with `pydantic.create_model` for the args schema and `langchain_core.tools.StructuredTool.from_function`.
- [ ] **Step 4: Verify pass.**

---

### Task 4: ToolsetRegistry

**Files:**
- Modify: `src/staffd/toolsets.py`
- Test: `tests/test_toolsets.py`

**Interfaces:**
- Consumes: `ToolsetsConfig`, `resolve_python_tool`, `make_bash_tool`, `mcp_tools: dict[str, BaseTool]`.
- Produces:

```python
class ToolsetRegistry:
    def __init__(self, cfg: ToolsetsConfig, mcp_tools: dict[str, BaseTool]) -> None: ...
    def build(self) -> None: ...                       # resolve everything once
    def tools_for(self, role: str) -> dict[str, BaseTool]: ...
    def all_tools(self) -> dict[str, BaseTool]: ...
```

Rules: unknown toolset name in an assignment raises `ToolsetError` at build; duplicate tool name across toolsets for one role keeps the first and logs; a missing MCP tool is logged and skipped; a python/bash entry that fails is logged and skipped (a broken toolset must not kill startup).

- [ ] **Step 1: Failing test** - build with a fake MCP dict and a real toolset (`staffd.tools.workspace:write_draft` + one bash tool); assert `tools_for("researcher")` keys; assert an unknown assignment raises; assert a missing MCP name is skipped without raising.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Verify pass.**

---

### Task 5: API wiring + reload endpoint

**Files:**
- Modify: `src/staffd/api.py`, `src/staffd/staff/{ops,executor,researcher}.py`
- Test: `tests/test_toolsets_api.py`

**Interfaces:**
- `_cfg` gains `"toolset_tools": {role: registry.tools_for(role) for role in cfg.staff}`.
- Nodes merge: `tools = {**builtin, **config["configurable"].get("toolset_tools", {}).get("<role>", {})}`.
- `POST /admin/reload` (behind `require_token`): re-reads `toolsets.yaml` from the config dir, rebuilds the registry, swaps `app.state.toolsets`; returns `{"toolsets": [...], "tools": [...]}`. In-flight jobs keep their captured dict.

- [ ] **Step 1: Failing tests** - with a tmp config containing one toolset assigned to researcher: `GET` a run's tools indirectly (e.g. assert `app.state.toolsets.tools_for("researcher")` non-empty after startup); edit toolsets.yaml (add a tool), `POST /admin/reload`, assert the new tool appears and the old ones remain.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Full suite green.**

---

### Task 6: Example config + README

**Files:**
- Create: `config/toolsets.yaml.example`
- Modify: `README.md`

- [ ] **Step 1:** Write the example file with all three tool kinds and comments (it is an example - not loaded by default).
- [ ] **Step 2:** README "Toolsets" section: file format, precedence, safety rules (bash through the role's shell policy; MCP approvals still interrupt; python only from operator config), reload semantics.
- [ ] **Step 3:** Full suite green.
