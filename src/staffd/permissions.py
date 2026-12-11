import fnmatch

from .config import PermissionSet


class PermissionDenied(Exception):
    pass


_FORBIDDEN = (
    ";",
    "&",
    "|",
    "`",
    "$(",
    ">",
    "<",
    "\\",
    "\n",
    "\r",
    "rm ",
    "--output",
)


def check_shell(policy: PermissionSet, command: str) -> None:
    if any(tok in command for tok in _FORBIDDEN):
        raise PermissionDenied(f"shell chaining/redirection not allowed: {command!r}")
    if not any(fnmatch.fnmatch(command, pat) for pat in policy.shell_allow):
        raise PermissionDenied(f"command not allow-listed for this role: {command!r}")
