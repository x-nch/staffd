"""Trust context for dispatched work: origin tagging and A2A scoping."""

from collections.abc import Callable
from contextvars import ContextVar, Token
from fnmatch import fnmatchcase

from .config import A2aPolicy
from .permissions import PermissionDenied


class JobCancelled(Exception):
    """Raised when work belonging to a cancelled job tries to continue."""


_current_origin: ContextVar[str] = ContextVar("staffd_origin", default="")
_cancel_check: ContextVar[Callable[[], bool] | None] = ContextVar(
    "staffd_cancel_check", default=None
)
_in_subagent: ContextVar[bool] = ContextVar("staffd_in_subagent", default=False)
_policy: A2aPolicy = A2aPolicy()


def a2a_origin(client_id: str) -> str:
    """The job origin tag for an A2A client, e.g. ``a2a:alpha``."""
    return f"a2a:{client_id}"


def configure_a2a(policy: A2aPolicy) -> None:
    """Install the A2A policy; called once from ``create_app``."""
    global _policy
    _policy = policy


def set_origin(origin: str) -> None:
    _current_origin.set(origin)


def current_origin() -> str:
    return _current_origin.get()


def is_a2a() -> bool:
    return current_origin().startswith("a2a:")


def set_cancel_check(fn: Callable[[], bool] | None) -> Token:
    """Install (or clear) the cancellation predicate for the current context.

    Returns the contextvar token so a caller can restore the previous check
    with ``reset_cancel_check`` - nested use must not clobber an outer check.
    """
    return _cancel_check.set(fn)


def reset_cancel_check(token: Token) -> None:
    """Restore the cancellation predicate that was active before ``token``."""
    _cancel_check.reset(token)


def set_in_subagent(value: bool) -> Token:
    """Mark the current context as a dispatched sub-run; returns a reset token."""
    return _in_subagent.set(value)


def reset_in_subagent(token: Token) -> None:
    """Restore the sub-run marker that was active before ``token``."""
    _in_subagent.reset(token)


def in_subagent() -> bool:
    return _in_subagent.get()


def ensure_active() -> None:
    """Raise ``JobCancelled`` when the installed check reports cancellation."""
    check = _cancel_check.get()
    if check is not None and check():
        raise JobCancelled("job cancelled")


def ensure_mcp_allowed(tool_name: str) -> None:
    """Reject an MCP tool outside the A2A ceiling; a no-op for local origins."""
    if not is_a2a():
        return
    if any(fnmatchcase(tool_name, pattern) for pattern in _policy.allowed_mcp_tools):
        return
    raise PermissionDenied(
        f"MCP tool {tool_name!r} is not allowed for A2A origin {current_origin()!r}"
    )


def ensure_local_action(kind: str) -> None:
    """Reject shell/fleet/write work for A2A origins unless the policy allows it."""
    if not is_a2a():
        return
    if kind == "shell" and _policy.allow_shell:
        return
    if kind == "fleet" and _policy.allow_fleet:
        return
    raise PermissionDenied(
        f"{kind} is not allowed for A2A origin {current_origin()!r}"
    )
