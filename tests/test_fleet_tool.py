import subprocess

import pytest

from staffd.config import FleetHost, FleetTarget, HostPolicy, PermissionSet
from staffd.tools.fleet import FleetDenied, build_ssh_argv, configure_fleet, fleet_exec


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
