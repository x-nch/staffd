import shlex
import subprocess

from langchain_core.tools import tool

from ..config import PermissionSet, PermissionsConfig
from ..permissions import PermissionDenied, check_shell
from ..trust import ensure_local_action

_permissions: PermissionsConfig | PermissionSet | None = None


def configure_permissions(perms: PermissionsConfig | PermissionSet) -> None:
    """Configure the shell policy; a bare PermissionSet applies to every role."""
    global _permissions
    _permissions = perms


def _policy_for(role: str) -> PermissionSet | None:
    if isinstance(_permissions, PermissionSet):
        return _permissions
    if _permissions is None:
        return None
    return _permissions.roles.get(role)


@tool
def run_shell(command: str, role: str) -> str:
    """Run an allow-listed local shell command as a staff role."""
    ensure_local_action("shell")
    if _permissions is None:
        raise RuntimeError("permissions not configured")
    policy = _policy_for(role)
    if policy is None:
        raise PermissionDenied(f"unknown role: {role!r}")
    check_shell(policy, command)
    proc = subprocess.run(
        shlex.split(command), shell=False, capture_output=True, text=True, timeout=60
    )
    return (proc.stdout + proc.stderr)[:8000]
