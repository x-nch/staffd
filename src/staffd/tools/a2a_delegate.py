"""The ``a2a_delegate`` tool: hand work to an allow-listed peer A2A agent.

The tool never calls the network itself. For a URL whose origin is
allow-listed it raises ``ApprovalRequired`` so a human decides; the approved
call runs later through the approval node's approved-actions executor. Any
other URL is refused with plain denial text.
"""

from urllib.parse import urlsplit

from langchain_core.tools import BaseTool, tool

from ..approval_protocol import ApprovalRequired

_DEFAULT_PORTS = {"http": 80, "https": 443}


def url_origin(url: str) -> tuple[str, str, int] | None:
    """Return the (scheme, host, port) origin of ``url``, or None if unusable."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if not parts.scheme or not parts.hostname:
        return None
    scheme = parts.scheme.lower()
    host = parts.hostname.lower()
    if scheme not in {"http", "https"}:
        return None
    if scheme == "http" and host not in {"127.0.0.1", "localhost", "::1"}:
        return None  # cleartext only on loopback; peers must use https
    if port is None:
        port = _DEFAULT_PORTS.get(scheme, 0)
    return scheme, host, port


def is_allowlisted(url: str, allowed_urls: list[str]) -> bool:
    """True when ``url``'s exact origin is one of the allow-listed origins.

    The single allow-list rule: the tool gates before approval and the
    approved-action executor re-checks before any network call.
    """
    origin = url_origin(url)
    return origin is not None and any(
        url_origin(allowed) == origin for allowed in allowed_urls
    )


def a2a_delegate_tool(allowed_urls: list[str]) -> BaseTool:
    """Build the ``a2a_delegate`` tool, allow-listing exactly these origins."""

    @tool
    def a2a_delegate(url: str, message: str, skill: str = "") -> str:
        """Delegate a message to an allow-listed A2A agent (needs human approval)."""
        if not is_allowlisted(url, allowed_urls):
            return f"delegation denied: {url} is not allow-listed"
        raise ApprovalRequired(
            "a2a_delegate", {"url": url, "message": message, "skill": skill}
        )

    return a2a_delegate
