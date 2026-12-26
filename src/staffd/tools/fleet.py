import fnmatch
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from langchain_core.tools import tool

from ..approval_protocol import ApprovalRequired
from ..config import FleetHost, FleetTarget, PermissionsConfig, PermissionSet
from ..permissions import PermissionDenied, forbidden_token
from ..trust import ensure_local_action


class FleetDenied(Exception):
    pass


@dataclass
class FleetResult:
    host: str
    command: str
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[list[str], float], subprocess.CompletedProcess]

_SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]

_fleet: FleetTarget | None = None
_permissions: PermissionsConfig | None = None


def configure_fleet(target: FleetTarget) -> None:
    global _fleet
    _fleet = target


def configure_permissions(perms: PermissionsConfig) -> None:
    global _permissions
    _permissions = perms


def build_ssh_argv(host: FleetHost, command: str) -> list[str]:
    argv = ["ssh", *_SSH_OPTS]
    if host.jump:
        argv += ["-J", host.jump]
    argv += [f"{host.user}@{host.address}", command]
    return argv


def _default_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def _truncate(text: str, max_output: int) -> str:
    if len(text) <= max_output:
        return text
    return text[:max_output] + "[truncated]"


def fleet_exec(
    host: str,
    command: str,
    role: str,
    runner: Runner | None = None,
    timeout: float = 30.0,
    max_output: int = 8000,
    policy: PermissionSet | None = None,
) -> str:
    ensure_local_action("fleet")
    target = _fleet
    if target is None:
        raise FleetDenied("fleet hosts not configured")
    host_spec = target.defaults.get(host)
    if host_spec is None:
        raise FleetDenied(f"unknown fleet host: {host!r}")
    if host not in target.roles.get(role, []):
        raise FleetDenied(f"host {host!r} not allowed for role {role!r}")

    if policy is None:
        if _permissions is None:
            raise FleetDenied("fleet permissions not configured")
        policy = _permissions.roles.get(role)
        if policy is None:
            raise FleetDenied(f"unknown role: {role!r}")

    if forbidden_token(command) is not None:
        raise FleetDenied(f"shell chaining/redirection not allowed: {command!r}")
    if not any(fnmatch.fnmatch(command, pat) for pat in policy.fleet.shell_allow):
        raise FleetDenied(f"command not allow-listed for fleet in this role: {command!r}")

    argv = build_ssh_argv(host_spec, command)
    run = runner or _default_runner
    try:
        proc = run(argv, timeout)
    except subprocess.TimeoutExpired:
        return _truncate(f"timeout after {timeout}s on {host}", max_output)

    result = FleetResult(
        host=host,
        command=command,
        returncode=proc.returncode,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
    )
    if result.returncode != 0:
        return _truncate(
            f"exit {result.returncode}\n{result.stdout}\n{result.stderr}", max_output
        )
    return _truncate(result.stdout, max_output)


@tool
def fleet_exec_tool(host: str, command: str, role: str) -> str:
    """Run an allow-listed command on a fleet host over ssh."""
    try:
        return fleet_exec(host, command, role)
    except FleetDenied as exc:
        raise PermissionDenied(str(exc)) from exc


_UNIT_PATTERN = re.compile(r"^[A-Za-z0-9_.@-]+$")


def _restart_host(host: str) -> FleetHost:
    target = _fleet
    if target is None:
        raise FleetDenied("fleet hosts not configured")
    host_spec = target.defaults.get(host)
    if host_spec is None:
        raise FleetDenied(f"unknown fleet host: {host!r}")
    if host not in target.roles.get("sre", []):
        raise FleetDenied(f"host {host!r} not allowed for role 'sre'")
    return host_spec


def _validate_unit(unit: str) -> None:
    if not isinstance(unit, str) or not _UNIT_PATTERN.fullmatch(unit):
        raise FleetDenied(f"invalid systemd unit name: {unit!r}")


@tool
def fleet_restart_tool(host: str, unit: str, role: str) -> str:
    """Restart one systemd unit on a fleet host; requires human approval."""
    if role != "sre":
        raise PermissionDenied(
            f"only the 'sre' role may request fleet restarts, got {role!r}"
        )
    try:
        _restart_host(host)
        _validate_unit(unit)
    except FleetDenied as exc:
        raise PermissionDenied(str(exc)) from exc
    raise ApprovalRequired("fleet_restart", {"host": host, "unit": unit})


def execute_approved_restart(
    arguments: dict, runner: Runner | None = None, timeout: float = 30.0
) -> str:
    ensure_local_action("fleet")
    host = arguments.get("host")
    unit = arguments.get("unit")
    if not isinstance(host, str) or not host.strip():
        raise FleetDenied("missing or non-string 'host'")
    if not isinstance(unit, str) or not unit.strip():
        raise FleetDenied("missing or non-string 'unit'")
    host_spec = _restart_host(host)
    _validate_unit(unit)
    argv = build_ssh_argv(host_spec, f"sudo systemctl restart {unit}")
    run = runner or _default_runner
    try:
        proc = run(argv, timeout)
    except subprocess.TimeoutExpired:
        return f"timeout after {timeout}s on {host}"
    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    if proc.returncode != 0:
        return f"exit {proc.returncode}\n{stdout}\n{stderr}"
    return stdout + stderr
