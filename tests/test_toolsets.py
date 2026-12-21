"""Tests for resolving python tool refs from toolset configuration."""

import pytest
from langchain_core.tools import tool

from staffd.config import (
    BashParam,
    BashToolSpec,
    ToolsetAssignments,
    ToolsetSpec,
    ToolsetsConfig,
)
from staffd.toolsets import ToolsetError, ToolsetRegistry, resolve_python_tool


@tool
def ping() -> str:
    """Ping."""
    return "pong"


@tool
def echo_tool(text: str) -> str:
    """Echo."""
    return text


@pytest.fixture(autouse=True)
def _restore_shell_permissions():
    from staffd.tools import shell

    saved = shell._permissions
    yield
    shell._permissions = saved


def _make_tool():
    return ping


def _make_not_a_tool():
    return "not a tool"


def test_resolve_tool_and_factory():
    assert resolve_python_tool("staffd.tools.workspace:write_draft").name == "write_draft"
    # load_skill_tool is a factory: it needs an arg, so it must be rejected
    with pytest.raises(ToolsetError):
        resolve_python_tool("staffd.tools.skills:load_skill_tool")


def test_resolve_no_arg_factory():
    assert resolve_python_tool(f"{__name__}:_make_tool").name == "ping"


def test_resolve_rejects_bad_refs():
    for ref in ("nocolon", "a:b:c", "no.such.module:x", "staffd.tools.workspace:nope"):
        with pytest.raises(ToolsetError):
            resolve_python_tool(ref)


def test_resolve_rejects_non_tool_factory():
    with pytest.raises(ToolsetError):
        resolve_python_tool(f"{__name__}:_make_not_a_tool")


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


def test_bash_tool_rejects_undeclared_placeholder():
    from staffd.config import BashToolSpec
    from staffd.toolsets import make_bash_tool

    with pytest.raises(ValueError):
        make_bash_tool(BashToolSpec(name="x", command="echo {missing}"), role="ops")


def _registry(
    toolsets: dict[str, ToolsetSpec],
    roles: dict[str, list[str]],
    mcp_tools: dict | None = None,
) -> ToolsetRegistry:
    cfg = ToolsetsConfig(
        toolsets=toolsets,
        agents=ToolsetAssignments(roles=roles),
    )
    return ToolsetRegistry(cfg, mcp_tools or {})


def test_registry_builds_role_tools_with_real_entries():
    registry = _registry(
        toolsets={
            "research": ToolsetSpec(
                python=[f"{__name__}:echo_tool"],
                bash=[BashToolSpec(name="disk", command="df -h {path}",
                                   params={"path": BashParam()})],
                mcp=["fake__echo"],
            ),
        },
        roles={"researcher": ["research"]},
        mcp_tools={"fake__echo": ping},
    )
    registry.build()
    assert set(registry.tools_for("researcher")) == {"echo_tool", "disk", "fake__echo"}
    assert set(registry.all_tools()) == {"echo_tool", "disk", "fake__echo"}
    assert registry.tools_for("nobody") == {}


def test_registry_unknown_toolset_assignment_raises():
    registry = _registry(toolsets={}, roles={"researcher": ["missing"]})
    with pytest.raises(ToolsetError):
        registry.build()


def test_registry_skips_missing_mcp_tool_without_raising(caplog):
    registry = _registry(
        toolsets={"research": ToolsetSpec(mcp=["nope__tool"])},
        roles={"researcher": ["research"]},
        mcp_tools={"fake__echo": ping},
    )
    with caplog.at_level("WARNING", logger="staffd.toolsets"):
        registry.build()
    assert registry.tools_for("researcher") == {}
    assert any("nope__tool" in record.getMessage() for record in caplog.records)


def test_registry_skips_python_tool_exposing_role_argument(caplog):
    registry = _registry(
        toolsets={"research": ToolsetSpec(python=["staffd.tools.shell:run_shell"])},
        roles={"researcher": ["research"]},
    )
    with caplog.at_level("WARNING", logger="staffd.toolsets"):
        registry.build()
    assert registry.tools_for("researcher") == {}
    assert any(
        "run_shell" in record.getMessage() and "role" in record.getMessage()
        for record in caplog.records
    )


def test_registry_keeps_role_free_python_tool(caplog):
    registry = _registry(
        toolsets={"research": ToolsetSpec(python=[f"{__name__}:ping"])},
        roles={"researcher": ["research"]},
    )
    with caplog.at_level("WARNING", logger="staffd.toolsets"):
        registry.build()
    assert set(registry.tools_for("researcher")) == {"ping"}
    assert not [record for record in caplog.records if record.levelname == "WARNING"]


def test_registry_skips_broken_python_and_bash_entries(caplog):
    registry = _registry(
        toolsets={
            "research": ToolsetSpec(
                python=["no.such.module:x", f"{__name__}:echo_tool"],
                bash=[BashToolSpec(name="bad", command="echo {missing}")],
            ),
        },
        roles={"researcher": ["research"]},
    )
    with caplog.at_level("WARNING", logger="staffd.toolsets"):
        registry.build()
    assert set(registry.tools_for("researcher")) == {"echo_tool"}
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) >= 2


def test_registry_duplicate_tool_keeps_first_and_logs(caplog):
    registry = _registry(
        toolsets={
            "a": ToolsetSpec(bash=[BashToolSpec(name="dup", command="echo A")]),
            "b": ToolsetSpec(bash=[BashToolSpec(name="dup", command="echo B")]),
        },
        roles={"researcher": ["a", "b"]},
    )
    with caplog.at_level("WARNING", logger="staffd.toolsets"):
        registry.build()
    assert "echo A" in registry.tools_for("researcher")["dup"].description
    assert any("dup" in record.getMessage() for record in caplog.records)
