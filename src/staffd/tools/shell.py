import subprocess

from langchain_core.tools import tool

from ..config import PermissionsConfig
from ..permissions import check_shell

_permissions: PermissionsConfig | None = None


def configure_permissions(perms: PermissionsConfig) -> None:
    global _permissions
    _permissions = perms


@tool
def run_shell(command: str, role: str) -> str:
    """Run an allow-listed local shell command as a staff role."""
    if _permissions is None:
        raise RuntimeError("permissions not configured")
    check_shell(_permissions.roles[role], command)
    proc = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=60)
    return (proc.stdout + proc.stderr)[:8000]
