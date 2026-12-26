import subprocess
from pathlib import Path

import pytest
import yaml

from staffd.approval_protocol import ApprovalRequired
from staffd.config import FleetHost, FleetTarget, HostPolicy, PermissionSet, load_config
from staffd.permissions import PermissionDenied
from staffd.tools import fleet
from staffd.tools.fleet import (
    FleetDenied,
    build_ssh_argv,
    configure_fleet,
    execute_approved_restart,
    fleet_exec,
    fleet_restart_tool,
)

CONFIG_DIR = Path(__file__).parents[1] / "config"


def _policy(hosts=("node-b",), allow=("df -h*",)):
    configure_fleet(FleetTarget(
        defaults={"node-b": FleetHost(address="192.168.50.2", jump="x-nch@192.168.1.10")},
        roles={"ops": list(hosts)},
    ))
    return PermissionSet(shell_allow=[], fleet=HostPolicy(shell_allow=list(allow)))


def _runner(calls, rc=0, out="ok"):
    def run(argv, timeout):
        calls.append((argv, timeout))
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="")
    return run


def test_ssh_argv_with_and_without_jump():
    h = FleetHost(address="192.168.50.2", jump="x-nch@192.168.1.10")
    argv = build_ssh_argv(h, "uptime")
    assert argv[:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    assert "-J" in argv and argv[-1] == "uptime"
    assert "-J" not in build_ssh_argv(FleetHost(address="192.168.1.10"), "uptime")


def test_exec_runs_allowed_command():
    calls = []
    out = fleet_exec("node-b", "df -h", "ops", runner=_runner(calls), policy=_policy())
    assert out == "ok"
    assert calls[0][0][-1] == "df -h"


def test_exec_denies_host_not_allowed_for_role():
    with pytest.raises(FleetDenied):
        fleet_exec("node-b", "df -h", "researcher", runner=_runner([]), policy=_policy())


def test_exec_denies_command_not_allowlisted():
    with pytest.raises(FleetDenied):
        fleet_exec("node-b", "rm -rf /", "ops", runner=_runner([]), policy=_policy())


def test_exec_denies_chaining_tokens():
    with pytest.raises(FleetDenied):
        fleet_exec("node-b", "df -h; reboot", "ops", runner=_runner([]), policy=_policy(allow=("df -h*",)))


def test_exec_truncates_output():
    out = fleet_exec("node-b", "df -h", "ops", runner=_runner([], out="x" * 9000),
                     policy=_policy(), max_output=100)
    assert len(out) <= 120 and "[truncated]" in out


def test_exec_returns_nonzero_exit_instead_of_raising():
    out = fleet_exec("node-b", "df -h", "ops", runner=_runner([], rc=2, out="partial"),
                     policy=_policy())
    assert out.startswith("exit 2")
    assert "partial" in out


def test_exec_timeout_returns_message():
    def timed_out(argv, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    out = fleet_exec("node-b", "df -h", "ops", runner=timed_out, policy=_policy(), timeout=5.0)
    assert out == "timeout after 5.0s on node-b"


def test_exec_uses_configured_policy_when_omitted():
    calls = []
    configure_fleet(FleetTarget(
        defaults={"node-b": FleetHost(address="192.168.50.2", jump="x-nch@192.168.1.10")},
        roles={"ops": ["node-b"]},
    ))
    from staffd.config import PermissionsConfig
    from staffd.tools import fleet

    fleet.configure_permissions(
        PermissionsConfig(roles={"ops": PermissionSet(fleet=HostPolicy(shell_allow=["df -h*"]))})
    )
    assert fleet_exec("node-b", "df -h", "ops", runner=_runner(calls)) == "ok"
    assert calls[0][1] == 30.0


def _configure_sre_fleet() -> None:
    configure_fleet(FleetTarget(
        defaults={
            "node-a": FleetHost(address="192.168.1.10"),
            "node-b": FleetHost(address="192.168.50.2", jump="x-nch@192.168.1.10"),
        },
        roles={"sre": ["node-a", "node-b"]},
    ))


def test_restart_tool_raises_approval_required_for_sre():
    _configure_sre_fleet()
    with pytest.raises(ApprovalRequired) as info:
        fleet_restart_tool.invoke(
            {"host": "node-a", "unit": "llm-stack.service", "role": "sre"}
        )
    assert info.value.tool == "fleet_restart"
    assert info.value.arguments == {"host": "node-a", "unit": "llm-stack.service"}


def test_restart_tool_rejects_non_sre_role():
    _configure_sre_fleet()
    with pytest.raises(PermissionDenied):
        fleet_restart_tool.invoke(
            {"host": "node-a", "unit": "llm-stack.service", "role": "ops"}
        )


def test_restart_tool_rejects_unknown_host():
    _configure_sre_fleet()
    with pytest.raises(PermissionDenied):
        fleet_restart_tool.invoke(
            {"host": "node-z", "unit": "llm-stack.service", "role": "sre"}
        )


@pytest.mark.parametrize("unit", ["", "bad unit", "llm-stack; rm -rf /", "../x", "a/b"])
def test_restart_tool_rejects_bad_unit(unit):
    _configure_sre_fleet()
    with pytest.raises(PermissionDenied):
        fleet_restart_tool.invoke({"host": "node-a", "unit": unit, "role": "sre"})


def test_execute_approved_restart_builds_ssh_argv():
    _configure_sre_fleet()
    calls = []
    out = execute_approved_restart(
        {"host": "node-b", "unit": "llm-stack.service"},
        runner=_runner(calls, out="restarted"),
    )
    assert out == "restarted"
    argv, timeout = calls[0]
    assert timeout == 30.0
    assert argv[:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    assert argv[-2] == "x-nch@192.168.50.2"
    assert argv[-1] == "sudo systemctl restart llm-stack.service"
    assert "-J" in argv


def test_execute_approved_restart_reports_nonzero_exit():
    _configure_sre_fleet()
    out = execute_approved_restart(
        {"host": "node-a", "unit": "staffd.service"},
        runner=_runner([], rc=5, out="denied"),
    )
    assert out.startswith("exit 5")
    assert "denied" in out


@pytest.mark.parametrize(
    "arguments",
    [
        {"host": "node-z", "unit": "staffd.service"},
        {"host": "node-a", "unit": "bad;unit"},
        {"host": "", "unit": "staffd.service"},
        {"host": "node-a", "unit": ""},
        {"host": "node-a"},
    ],
)
def test_execute_approved_restart_rejects_bad_args(arguments):
    _configure_sre_fleet()
    calls = []
    with pytest.raises(FleetDenied):
        execute_approved_restart(arguments, runner=_runner(calls))
    assert calls == []


def test_real_config_allows_sre_and_qa_on_both_nodes():
    cfg = load_config(CONFIG_DIR)
    for role in ("qa", "sre"):
        assert "node-a" in cfg.permissions.hosts.roles[role]
        assert "node-b" in cfg.permissions.hosts.roles[role]
    assert "node-a" in cfg.permissions.hosts.roles["ops"]


def test_api_approved_action_routes_fleet_restart(tmp_path, monkeypatch):
    from langgraph.checkpoint.memory import InMemorySaver

    from staffd.api import create_app

    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    app = create_app(config_dir=dst, checkpointer=InMemorySaver())
    approved = app.state.pool.config_for("t-1")["configurable"]["approved_actions"]
    calls = []
    monkeypatch.setattr(
        fleet,
        "execute_approved_restart",
        lambda arguments: calls.append(arguments) or "restarted",
    )
    out = approved("fleet_restart", {"host": "node-a", "unit": "llm-stack.service"})
    assert out == "restarted"
    assert calls == [{"host": "node-a", "unit": "llm-stack.service"}]
