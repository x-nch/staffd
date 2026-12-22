"""MCP tool registry + policy: classification, registration, and approval gating."""

import sys
from pathlib import Path

import pytest

from staffd.config import McpServerSpec
from staffd.mcp.client import McpClient
from staffd.mcp.registry import McpRegistry, ToolClass, classify_tool

FAKE = [sys.executable, str(Path(__file__).parent / "fakes" / "mcp_server.py")]


def _make_spec(**overrides) -> McpServerSpec:
    data: dict = {"name": "fake", "command": [sys.executable]}
    data.update(overrides)
    return McpServerSpec(**data)


def _fake_server(counter: Path | None = None, extra_tools: tuple[str, ...] = ()) -> list[str]:
    """Inline MCP server exposing `echo` (+ extra tools) and optionally counting calls."""
    tools = [
        {
            "name": "echo",
            "description": "Echo the given text back",
            "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
        },
        *(
            {"name": name, "description": f"{name} tool", "inputSchema": {"type": "object"}}
            for name in extra_tools
        ),
    ]
    code = (
        "import json, sys\n"
        f"counter = {(str(counter) if counter is not None else None)!r}\n"
        f"tools = {tools!r}\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('id') is None:\n"
        "        continue\n"
        "    method = msg.get('method')\n"
        "    if method == 'initialize':\n"
        "        result = {'protocolVersion': '2025-03-26', 'capabilities': {'tools': {}},"
        " 'serverInfo': {'name': 'fake', 'version': '0.1.0'}}\n"
        "    elif method == 'tools/list':\n"
        "        result = {'tools': tools}\n"
        "    elif method == 'tools/call':\n"
        "        if counter:\n"
        "            with open(counter, 'a') as f:\n"
        "                f.write('call\\n')\n"
        "        result = {'content': [{'type': 'text', 'text': 'called ' + msg['params']['name']}]}\n"
        "    else:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'],"
        " 'error': {'code': -32601, 'message': 'method not found'}}), flush=True)\n"
        "        continue\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result}), flush=True)\n"
    )
    return [sys.executable, "-c", code]


def _started(servers: list[McpServerSpec]) -> McpRegistry:
    registry = McpRegistry(servers)
    registry.start()
    return registry


def test_classify_forbidden_shapes():
    spec = _make_spec()
    assert classify_tool(spec, "send_message") is ToolClass.forbidden
    assert classify_tool(spec, "connect_with_person") is ToolClass.forbidden


def test_classify_forbidden_beats_read_only_glob():
    spec = _make_spec(read_only_tools=["*"])
    assert classify_tool(spec, "send_message") is ToolClass.forbidden


def test_classify_read_only_glob():
    spec = _make_spec(read_only_tools=["fetch*"])
    assert classify_tool(spec, "fetch_page") is ToolClass.read_only


def test_classify_read_only_beats_approval_glob():
    spec = _make_spec(read_only_tools=["get_*"], approval_tools=["*"])
    assert classify_tool(spec, "get_event") is ToolClass.read_only


def test_classify_defaults_to_approval():
    spec = _make_spec()
    assert classify_tool(spec, "create_event") is ToolClass.approval


def test_classify_approval_glob():
    spec = _make_spec(read_only_tools=[], approval_tools=["create_*"])
    assert classify_tool(spec, "create_event") is ToolClass.approval


def test_registry_registers_fake_server_tools():
    registry = _started([_make_spec(name="fake", command=FAKE)])
    try:
        assert "fake__echo" in registry.tools()
    finally:
        registry.stop()


def test_registry_approval_tool_raises_without_calling_server(tmp_path):
    import pytest
    from staffd.approval_protocol import ApprovalRequired

    counter = tmp_path / "calls.txt"
    registry = _started([_make_spec(name="fake", command=_fake_server(counter))])
    try:
        with pytest.raises(ApprovalRequired) as exc:
            registry.tools()["fake__echo"].invoke({"text": "hi"})
        assert exc.value.tool == "fake__echo"
        assert exc.value.arguments == {"text": "hi"}
        assert not counter.exists()
    finally:
        registry.stop()


def test_registry_read_only_tool_calls_server(tmp_path):
    counter = tmp_path / "calls.txt"
    registry = _started(
        [_make_spec(name="fake", command=_fake_server(counter), read_only_tools=["echo"])]
    )
    try:
        assert registry.tools()["fake__echo"].invoke({"text": "hi"}) == "called echo"
        assert counter.read_text().splitlines() == ["call"]
    finally:
        registry.stop()


def test_execute_approved_respects_a2a_ceiling():
    from staffd import trust
    from staffd.permissions import PermissionDenied

    registry = _started([_make_spec(name="fake", command=_fake_server())])
    try:
        trust.set_origin("a2a:alpha")
        try:
            with pytest.raises(PermissionDenied):
                registry.execute_approved("fake__echo", {"text": "hi"})
        finally:
            trust.set_origin("")
        assert registry.execute_approved("fake__echo", {"text": "hi"}) == "called echo"
    finally:
        registry.stop()


def test_registry_never_registers_forbidden_tools():
    registry = _started(
        [_make_spec(name="fake", command=_fake_server(extra_tools=("send_message",)))]
    )
    try:
        tools = registry.tools()
        assert "fake__send_message" not in tools
        assert "fake__echo" in tools
    finally:
        registry.stop()


@pytest.mark.parametrize(
    "command",
    [
        [sys.executable, "-c", "pass"],
        ["definitely-not-a-real-mcp-binary"],
    ],
)
def test_registry_skips_server_that_fails_to_start(command):
    registry = _started([_make_spec(name="broken", command=command), _make_spec(command=FAKE)])
    try:
        tools = registry.tools()
        assert "fake__echo" in tools
        assert not any(name.startswith("broken__") for name in tools)
    finally:
        registry.stop()


def test_registry_skips_disabled_server():
    registry = _started([_make_spec(name="fake", command=FAKE, enabled=False)])
    try:
        assert registry.tools() == {}
    finally:
        registry.stop()


def test_registry_stop_clears_tools():
    registry = _started([_make_spec(name="fake", command=FAKE)])
    registry.stop()
    assert registry.tools() == {}


def test_registry_stop_survives_client_stop_failure(monkeypatch):
    registry = _started(
        [_make_spec(name="one", command=FAKE), _make_spec(name="two", command=FAKE)]
    )
    real_stop = McpClient.stop
    calls: list[McpClient] = []

    def flaky_stop(self):
        calls.append(self)
        real_stop(self)
        if len(calls) == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr(McpClient, "stop", flaky_stop)
    registry.stop()
    assert len(calls) == 2
    assert registry.tools() == {}
    assert registry._clients == {}


def test_registry_start_survives_stop_failure_of_broken_server(monkeypatch):
    real_stop = McpClient.stop

    def flaky_stop(self):
        real_stop(self)
        if self.command[-1] == "pass":
            raise RuntimeError("boom")

    monkeypatch.setattr(McpClient, "stop", flaky_stop)
    registry = _started(
        [_make_spec(name="broken", command=[sys.executable, "-c", "pass"]), _make_spec(command=FAKE)]
    )
    try:
        assert "fake__echo" in registry.tools()
    finally:
        registry.stop()


def test_registry_logs_missing_command_clearly(caplog):
    import logging
    from staffd.config import McpServerSpec
    from staffd.mcp.registry import McpRegistry

    reg = McpRegistry([McpServerSpec(name="ghost", command=["definitely-not-a-real-cmd-xyz"])])
    with caplog.at_level(logging.WARNING):
        reg.start()
    assert reg.tools() == {}
    assert "command not found" in caplog.text
    assert "definitely-not-a-real-cmd-xyz" in caplog.text
