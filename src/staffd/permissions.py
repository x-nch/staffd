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
    "..",
)


def forbidden_token(command: str) -> str | None:
    return next((tok for tok in _FORBIDDEN if tok in command), None)


def check_shell(policy: PermissionSet, command: str) -> None:
    if forbidden_token(command) is not None:
        raise PermissionDenied(f"shell chaining/redirection not allowed: {command!r}")
    if not any(fnmatch.fnmatch(command, pat) for pat in policy.shell_allow):
        raise PermissionDenied(f"command not allow-listed for this role: {command!r}")
