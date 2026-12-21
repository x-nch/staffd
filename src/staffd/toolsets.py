"""Resolve tool refs from toolset configuration into LangChain tools."""

import importlib
import logging
from string import Formatter
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict, Field, create_model

from .config import BashToolSpec, ToolsetSpec, ToolsetsConfig
from .permissions import PermissionDenied
from .tools.shell import run_shell

logger = logging.getLogger(__name__)


class ToolsetError(RuntimeError):
    """A toolset entry could not be resolved."""


_PARAM_TYPES: dict[str, type] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}


def resolve_python_tool(ref: str) -> BaseTool:
    """Resolve a ``module:function`` ref to a BaseTool or a no-arg factory's BaseTool."""
    module_name, sep, attr_name = ref.partition(":")
    if not sep or not module_name or not attr_name or ":" in attr_name:
        raise ToolsetError(f"invalid python tool ref {ref!r}: expected 'module:function'")
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise ToolsetError(f"cannot import module {module_name!r} for tool ref {ref!r}: {exc}") from exc
    try:
        obj = getattr(module, attr_name)
    except AttributeError as exc:
        raise ToolsetError(f"module {module_name!r} has no attribute {attr_name!r} for tool ref {ref!r}") from exc
    if isinstance(obj, BaseTool):
        return obj
    if not callable(obj):
        raise ToolsetError(
            f"tool ref {ref!r} is not a BaseTool or a no-arg factory returning one "
            f"(got {type(obj).__name__})"
        )
    try:
        result = obj()
    except Exception as exc:
        raise ToolsetError(f"factory for tool ref {ref!r} failed when called with no arguments: {exc}") from exc
    if isinstance(result, BaseTool):
        return result
    raise ToolsetError(
        f"factory for tool ref {ref!r} did not return a BaseTool (got {type(result).__name__})"
    )


def _declared_arg_names(tool: BaseTool) -> set[str]:
    """Names of the arguments a tool exposes to the model, best effort."""
    try:
        args = tool.args
    except Exception:
        return set()
    return set(args) if isinstance(args, dict) else set()


def _placeholder_names(template: str) -> set[str]:
    """Names of the ``{field}`` placeholders used in a command template."""
    names: set[str] = set()
    for _, field_name, _, _ in Formatter().parse(template):
        if field_name is not None:
            names.add(field_name.split(".")[0].split("[")[0])
    return names


def _args_schema(spec: BashToolSpec) -> type[BaseModel]:
    """Build the pydantic args model declaring exactly ``spec.params``."""
    fields: dict[str, Any] = {}
    for name, param in spec.params.items():
        py_type = _PARAM_TYPES.get(param.type, str)
        if param.required:
            fields[name] = (py_type, Field(..., description=param.description))
        else:
            fields[name] = (py_type | None, Field(None, description=param.description))
    return create_model(
        f"{spec.name}_args", __config__=ConfigDict(extra="forbid"), **fields
    )


def make_bash_tool(spec: BashToolSpec, role: str) -> BaseTool:
    """Build a named shell tool from a declarative spec, bound to a staff role.

    Execution delegates to ``run_shell`` so the role's shell policy (forbidden
    tokens, allow-list, timeout, output cap) applies unchanged.
    """
    undeclared = _placeholder_names(spec.command) - set(spec.params)
    if undeclared:
        raise ValueError(
            f"bash tool {spec.name!r} command uses undeclared params: "
            f"{', '.join(sorted(undeclared))}"
        )
    args_model = _args_schema(spec)

    def _run(**kwargs: Any) -> str:
        values = args_model.model_validate(kwargs).model_dump(exclude_none=True)
        rendered = spec.command.format(**{name: str(value) for name, value in values.items()})
        try:
            return run_shell.invoke({"command": rendered, "role": role})
        except PermissionDenied:
            return f"permission denied: {rendered}"

    return StructuredTool.from_function(
        func=_run,
        name=spec.name,
        description=spec.description or f"Run `{spec.command}` as staff role {role!r}.",
        args_schema=args_model.model_json_schema(),
    )


class ToolsetRegistry:
    """Resolve configured toolsets into per-role tool dicts.

    ``build`` resolves everything once and caches the result. An assignment
    naming an unknown toolset is a configuration error and raises
    ``ToolsetError``; a single broken entry (missing MCP tool, bad python ref,
    bad bash spec) is logged and skipped so it never kills startup.
    """

    def __init__(self, cfg: ToolsetsConfig, mcp_tools: dict[str, BaseTool]) -> None:
        self._cfg = cfg
        self._mcp_tools = mcp_tools
        self._roles: dict[str, dict[str, BaseTool]] = {}

    def build(self) -> None:
        for role, assigned in self._cfg.agents.roles.items():
            for name in assigned:
                if name not in self._cfg.toolsets:
                    raise ToolsetError(
                        f"role {role!r} is assigned unknown toolset {name!r}"
                    )
        roles: dict[str, dict[str, BaseTool]] = {}
        for role, assigned in self._cfg.agents.roles.items():
            merged: dict[str, BaseTool] = {}
            for name in assigned:
                for tool_name, tool in self._resolve(self._cfg.toolsets[name], role).items():
                    if tool_name in merged:
                        logger.warning(
                            "role %r: duplicate tool %r from toolset %r ignored; "
                            "keeping the first one",
                            role, tool_name, name,
                        )
                        continue
                    merged[tool_name] = tool
            roles[role] = merged
        self._roles = roles

    def tools_for(self, role: str) -> dict[str, BaseTool]:
        return dict(self._roles.get(role, {}))

    def all_tools(self) -> dict[str, BaseTool]:
        tools: dict[str, BaseTool] = {}
        for role_tools in self._roles.values():
            for name, tool in role_tools.items():
                tools.setdefault(name, tool)
        return tools

    def _resolve(self, spec: ToolsetSpec, role: str) -> dict[str, BaseTool]:
        resolved: dict[str, BaseTool] = {}
        for ref in spec.python:
            try:
                tool = resolve_python_tool(ref)
            except Exception as exc:
                logger.warning("role %r: skipping python tool %r: %s", role, ref, exc)
                continue
            if "role" in _declared_arg_names(tool):
                logger.warning(
                    "role %r: skipping python tool %r: it exposes a "
                    "model-controlled 'role' argument; bind the role by wrapping "
                    "the tool or renaming that parameter",
                    role, ref,
                )
                continue
            resolved.setdefault(tool.name, tool)
        for bash_spec in spec.bash:
            try:
                tool = make_bash_tool(bash_spec, role)
            except Exception as exc:
                logger.warning(
                    "role %r: skipping bash tool %r: %s", role, bash_spec.name, exc
                )
                continue
            resolved.setdefault(tool.name, tool)
        for name in spec.mcp:
            tool = self._mcp_tools.get(name)
            if tool is None:
                logger.warning("role %r: MCP tool %r is not available; skipping", role, name)
                continue
            resolved.setdefault(name, tool)
        return resolved
