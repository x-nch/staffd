# staffd Phase 5 - MCP Integrations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** staffd consumes MCP servers declared in `mcp.yaml` through a minimal stdio client; read-only tools are auto-allowed, write/external tools always go through the approval gate; wired into researcher/executor.

**Architecture:** `src/staffd/mcp/` package: `client.py` (JSON-RPC 2.0 over stdio, stdlib only), `registry.py` (server lifecycle + LangChain tool wrappers + policy classification). `config.py` parses `mcp.yaml`. Nodes get MCP tools alongside built-ins.

**Tech Stack:** Python 3.13, pydantic, subprocess/json (JSON-RPC), LangChain BaseTool, pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-staffd-fleet-architecture-design.md` (section "Integrations")

## Global Constraints

- Work in `~/xnchSystems/staffd` on the Mac; no git commits (AGENTS.md).
- No new dependencies.
- Backward compatible: no `mcp.yaml` → no MCP tools, everything else unchanged.
- LinkedIn is read-only, ALWAYS: any `send_message` / `connect_with_person` shaped tool is never executable, even if a file or server asks.
- External actions (send/create/update/delete) always route through the approval gate - never auto-run.
- Tests never spawn real MCP servers except the local fake under `tests/fakes/`.
- Tests: `.venv/bin/python -m pytest` when `.venv` exists, else `python3 -m pytest`.

**Ruling (recorded):** the spec names `langchain-mcp-adapters`; it is not installed and the no-new-deps rule stands, so this plan implements a minimal MCP stdio client with stdlib only. Remote HTTP MCP servers are out of scope and documented.

---

### Task 1: mcp.yaml config

**Files:**
- Modify: `src/staffd/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:

```python
class McpServerSpec(BaseModel):
    name: str
    command: list[str]                      # e.g. ["uvx", "mcp-server-fetch"]
    env: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    read_only_tools: list[str] = Field(default_factory=list)   # fnmatch globs
    approval_tools: list[str] = Field(default_factory=lambda: ["*"])  # everything else defaults here

class McpConfig(BaseModel):
    servers: list[McpServerSpec] = Field(default_factory=list)
```

- `AppConfig` gains `mcp: McpConfig = Field(default_factory=McpConfig)`; `load_config` reads `mcp.yaml` (`servers:` list) if present.

- [ ] **Step 1: Failing test** (append to `tests/test_config.py`, reuse the `_load` helper - extend it with an `mcp=` param if needed)

```python
def test_mcp_servers_parse_and_default(tmp_path):
    cfg = _load(tmp_path, mcp={"servers": [
        {"name": "fetch", "command": ["uvx", "mcp-server-fetch"],
         "read_only_tools": ["fetch*"]},
    ]})
    s = cfg.mcp.servers[0]
    assert s.command == ["uvx", "mcp-server-fetch"]
    assert s.read_only_tools == ["fetch*"]
    assert s.approval_tools == ["*"]      # default: everything else needs approval
    assert s.enabled is True


def test_no_mcp_file_is_empty(tmp_path):
    assert _load(tmp_path).mcp.servers == []
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** the models and loader branch.
- [ ] **Step 4: Verify pass.**

---

### Task 2: Minimal MCP stdio client

**Files:**
- Create: `src/staffd/mcp/__init__.py`, `src/staffd/mcp/client.py`
- Create: `tests/fakes/mcp_server.py`
- Test: `tests/test_mcp_client.py`

**Interfaces:**
- Produces:

```python
class McpError(RuntimeError): ...

class McpClient:
    def __init__(self, command: list[str], env: dict[str, str] | None = None,
                 timeout: float = 10.0) -> None: ...
    def start(self) -> None: ...          # spawn + initialize handshake (protocolVersion "2025-03-26")
    def list_tools(self) -> list[dict]: ...   # [{"name","description","inputSchema"}]
    def call_tool(self, name: str, arguments: dict) -> str: ...  # concatenated text content
    def stop(self) -> None: ...           # close stdin, terminate, wait
    def _request(self, method: str, params: dict | None = None) -> dict: ...  # jsonrpc id-matched
```

Wire format: one JSON object per line on stdin/stdout (`json.dumps(...) + "\n"`), JSON-RPC 2.0 with incrementing `id`; notifications (`initialized`) get no id and no reply. Errors: any `{"error": ...}` response raises `McpError`.

`tests/fakes/mcp_server.py` is a 40-line stdlib script reading lines from stdin: answers `initialize` (echoing protocolVersion, capabilities, serverInfo), `tools/list` with one tool `echo` (inputSchema `{"type":"object","properties":{"text":{"type":"string"}}}`), and `tools/call` returning `{"content":[{"type":"text","text": <text arg>}]}`.

- [ ] **Step 1: Failing tests**

```python
import sys
from pathlib import Path
from staffd.mcp.client import McpClient

FAKE = [sys.executable, str(Path(__file__).parent / "fakes" / "mcp_server.py")]


def test_client_lists_and_calls_tools():
    c = McpClient(FAKE)
    c.start()
    try:
        tools = c.list_tools()
        assert [t["name"] for t in tools] == ["echo"]
        assert c.call_tool("echo", {"text": "hi"}) == "hi"
    finally:
        c.stop()


def test_client_errors_raise_mcp_error():
    import pytest
    from staffd.mcp.client import McpError
    c = McpClient(FAKE)
    c.start()
    try:
        with pytest.raises(McpError):
            c.call_tool("nope", {})
    finally:
        c.stop()
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** `client.py` and the fake server.
- [ ] **Step 4: Verify pass.**

---

### Task 3: MCP tool registry + policy

**Files:**
- Create: `src/staffd/mcp/registry.py`
- Test: `tests/test_mcp_registry.py`

**Interfaces:**
- Consumes: `McpClient`, `McpServerSpec`.
- Produces:

```python
class ToolClass(StrEnum):
    read_only = "read_only"
    approval = "approval"
    forbidden = "forbidden"

def classify_tool(server: McpServerSpec, tool_name: str) -> ToolClass: ...
# forbidden if the name matches send_message/connect_with_person shapes (linkedin rule, always);
# read_only if it matches read_only_tools globs; approval if it matches approval_tools; else approval.

class McpRegistry:
    def __init__(self, servers: list[McpServerSpec]) -> None: ...
    def start(self) -> None: ...     # starts enabled servers; a failing server logs and is skipped
    def stop(self) -> None: ...
    def tools(self) -> dict[str, BaseTool]: ...  # key "<server>__<tool>"
```

Each BaseTool's `_run` calls `client.call_tool`. For `approval` tools the tool returns a string `APPROVAL_REQUIRED: <server>__<tool> <json args>` instead of executing; `forbidden` tools are not registered at all.

- [ ] **Step 1: Failing tests** - classify: `send_message` → forbidden, `connect_with_person` → forbidden; `fetch*` glob → read_only; `create_event` → approval (default). Registry with the fake server: tools() contains `fake__echo`; calling an approval-classified tool returns the APPROVAL_REQUIRED string without hitting the server (assert via a counting fake).
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** `registry.py`.
- [ ] **Step 4: Verify pass.**

---

### Task 4: Wire into API lifespan + researcher/executor nodes

**Files:**
- Modify: `src/staffd/api.py`, `src/staffd/staff/researcher.py`, `src/staffd/staff/executor.py`
- Test: `tests/test_api.py`, `tests/test_researcher.py`

- [ ] **Step 1: Failing test** - with an `mcp.yaml` containing the fake server, `GET /mcp` (new endpoint) lists `fake__echo` and the researcher node's tools dict includes it; without `mcp.yaml`, `/mcp` returns `{"servers": [], "tools": []}`.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** - build `McpRegistry` in `create_app`, start in the lifespan, stop on shutdown, expose `GET /mcp` (behind `require_token` like others), pass `registry.tools()` into researcher/executor nodes (node functions read it from `config["configurable"]` - follow how `app_config` is passed today).
- [ ] **Step 4: Full suite green.**

---

### Task 5: Real mcp.yaml + README

**Files:**
- Create: `config/mcp.yaml`
- Modify: `README.md`

- [ ] **Step 1:** Write the real config with the stdio servers that exist on this Mac (from the opencode config), read-only classifications conservative:

```yaml
servers:
  - name: fetch
    command: [uvx, mcp-server-fetch]
    read_only_tools: ["fetch"]
  - name: ddg
    command: [uvx, --from, "duckduckgo-mcp-server[browser]", duckduckgo-mcp-server]
    read_only_tools: ["search"]
  - name: gmail
    command: [npx, -y, "@gongrzhe/server-gmail-autoauth-mcp"]
    read_only_tools: ["search_emails", "read_email", "list_*", "get_*"]
    approval_tools: ["send_*", "draft_*", "delete_*", "modify_*"]
  - name: calendar
    command: [npx, -y, "@gongrzhe/server-calendar-autoauth-mcp"]
    read_only_tools: ["list_*", "get_*"]
    approval_tools: ["create_*", "update_*", "delete_*"]
  # - name: linkedin
  #   command: [uvx, mcp-server-linkedin@latest]   # READ-ONLY: send_message/connect_with_person are always forbidden
```

- [ ] **Step 2:** Load-check `load_config(Path("config"))` → 4 servers.
- [ ] **Step 3:** README "MCP integration" section: mcp.yaml format, read_only vs approval vs forbidden, the LinkedIn read-only rule, stdio-only scope (remote HTTP MCP out of scope), how a tool call flows to approval.
- [ ] **Step 4:** Full suite green.
