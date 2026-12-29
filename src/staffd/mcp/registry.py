"""MCP tool registry: starts configured servers and exposes their tools under policy.

Every tool is classified before it is registered:

- ``forbidden`` tools are never registered (LinkedIn-style message/connection
  requests, whatever the server's globs say),
- ``read_only`` tools run straight through to the MCP server,
- ``approval`` tools are registered but never execute on their own: they raise
  ``ApprovalRequired``, the graph routes that to the approval node, which
  interrupts for a human decision and executes the call exactly once
  (``execute_approved``) on an affirmative resume.
"""

import logging
from enum import StrEnum
from fnmatch import fnmatchcase
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import PrivateAttr

from ..approval_protocol import ApprovalRequired
from ..config import McpServerSpec
from ..trust import ensure_mcp_allowed
from .client import McpClient, McpError

logger = logging.getLogger(__name__)

# Shapes that must never be automated: LinkedIn's User Agreement forbids sending
# messages and connection requests on someone's behalf. Matched as globs so that
# prefixed/suffixed variants (e.g. "linkedin_send_message") are caught too.
_FORBIDDEN_TOOL_SHAPES = ("*send_message*", "*connect_with_person*")

# Used when an MCP server does not publish an input schema for a tool.
_OPEN_INPUT_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": True}


class ToolClass(StrEnum):
    read_only = "read_only"
    approval = "approval"
    forbidden = "forbidden"


def _matches(tool_name: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(tool_name, pattern) for pattern in patterns)


def classify_tool(server: McpServerSpec, tool_name: str) -> ToolClass:
    """Classify one MCP tool name using the server's policy globs.

    Precedence: forbidden shapes (always) > read_only globs > approval globs >
    approval. The final fallback is approval, so approval_tools only ever narrows
    nothing today, but it documents intent for future defaults.
    """
    if _matches(tool_name, _FORBIDDEN_TOOL_SHAPES):
        return ToolClass.forbidden
    if _matches(tool_name, server.read_only_tools):
        return ToolClass.read_only
    if _matches(tool_name, server.approval_tools):
        return ToolClass.approval
    return ToolClass.approval


class _McpTool(BaseTool):
    """LangChain adapter for one MCP tool, gated by its classification."""

    _client: McpClient = PrivateAttr()
    _server: str = PrivateAttr()
    _tool_name: str = PrivateAttr()
    _tool_class: ToolClass = PrivateAttr()

    def __init__(
        self,
        *,
        server: str,
        tool_name: str,
        description: str,
        client: McpClient,
        tool_class: ToolClass,
        input_schema: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            name=f"{server}__{tool_name}",
            description=description,
            args_schema=input_schema or _OPEN_INPUT_SCHEMA,
        )
        self._client = client
        self._server = server
        self._tool_name = tool_name
        self._tool_class = tool_class

    def execute_approved(self, arguments: dict) -> str:
        """Run after a human approved this exact call; policy already satisfied."""
        return self._client.call_tool(self._tool_name, arguments)

    def _run(self, **kwargs: Any) -> str:
        ensure_mcp_allowed(self.name)
        if self._tool_class is ToolClass.approval:
            raise ApprovalRequired(self.name, kwargs)
        return self._client.call_tool(self._tool_name, kwargs)


class McpRegistry:
    """Starts enabled MCP servers and registers their policy-filtered tools."""

    def __init__(self, servers: list[McpServerSpec]) -> None:
        self._servers = servers
        self._clients: dict[str, McpClient] = {}
        self._tools: dict[str, BaseTool] = {}

    def start(self) -> None:
        """Start enabled servers; a server that fails to start is logged and skipped."""
        for spec in self._servers:
            if not spec.enabled or spec.name in self._clients:
                continue
            client = McpClient(
                spec.command,
                env=spec.env or None,
                env_allowlist=spec.env_allowlist,
            )
            try:
                client.start()
                listed = client.list_tools()
            except FileNotFoundError as exc:
                logger.warning(
                    "MCP server %r command not found (%s); check PATH - skipping",
                    spec.name, spec.command[0] if spec.command else exc,
                )
                continue
            except Exception as exc:
                # A server can fail in many ways (McpError, OSError from Popen, bad
                # protocol data): log it and keep the other servers going.
                logger.warning("MCP server %r failed to start, skipping: %s", spec.name, exc)
                try:
                    client.stop()
                except Exception as stop_exc:
                    logger.warning(
                        "MCP server %r failed to stop cleanly: %s", spec.name, stop_exc
                    )
                continue
            self._clients[spec.name] = client
            for raw in listed:
                tool_name = raw.get("name") if isinstance(raw, dict) else None
                if not isinstance(tool_name, str) or not tool_name:
                    continue
                tool_class = classify_tool(spec, tool_name)
                if tool_class is ToolClass.forbidden:
                    logger.warning(
                        "MCP tool %s__%s is forbidden by policy and was not registered",
                        spec.name,
                        tool_name,
                    )
                    continue
                schema = raw.get("inputSchema")
                self._tools[f"{spec.name}__{tool_name}"] = _McpTool(
                    server=spec.name,
                    tool_name=tool_name,
                    description=raw.get("description") or "",
                    client=client,
                    tool_class=tool_class,
                    input_schema=schema if isinstance(schema, dict) else None,
                )

    def execute_approved(self, tool_name: str, arguments: dict) -> str:
        """Execute an approval-classified tool after a human approved this exact call."""
        ensure_mcp_allowed(tool_name)
        descriptor = self._tools.get(tool_name)
        if descriptor is None:
            raise McpError(f"unknown MCP tool: {tool_name}")
        return descriptor.execute_approved(arguments)

    def stop(self) -> None:
        for name, client in self._clients.items():
            try:
                client.stop()
            except Exception as exc:
                # One wedged server must not leave the others running.
                logger.warning("MCP server %r failed to stop cleanly: %s", name, exc)
        self._clients.clear()
        self._tools.clear()

    def tools(self) -> dict[str, BaseTool]:
        return dict(self._tools)
