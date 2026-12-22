import logging

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import run_shell
from ..tools.fleet import fleet_exec_tool
from .. import trust
from ..approvals import SUBAGENT_APPROVAL_REFUSED, pending_from_tool_loop
from .tool_loop import run_tool_loop

logger = logging.getLogger(__name__)

PROMPT = (
    "You have exactly these tools: run_shell, fleet_exec. Never invent tool names. "
    "You are the ops staff member. You can run allow-listed local shell checks with role='ops' "
    "and allow-listed commands on fleet hosts. "
    "To run a local check, reply with ONLY a JSON object of the form "
    '{"tool": "run_shell", "args": {"command": "<command>", "role": "ops"}}. '
    "To run a command on a fleet host, reply with ONLY a JSON object of the form "
    '{"tool": "fleet_exec", "args": {"host": "<host>", "command": "<command>", "role": "ops"}}. '
    "Otherwise reply with plain prose as your final answer. Report findings briefly. Never invent command output: if you need data, call the tool; if a tool failed, say it failed; answer only from actual Tool result messages."
)


def _validate(name: str, args: dict) -> str | None:
    if name == "fleet_exec":
        host = args.get("host")
        command = args.get("command")
        if not isinstance(host, str) or not host.strip():
            return "missing or non-string 'host'"
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if args.get("role") != "ops":
            return "'role' must be 'ops'"
        return None
    command = args.get("command")
    role = args.get("role")
    if not isinstance(command, str) or not command.strip():
        return "missing or non-string 'command'"
    if not isinstance(role, str) or not role.strip():
        return "missing or non-string 'role'"
    if role != "ops":
        return "'role' must be 'ops'"
    return None


def ops_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    configured: dict[str, BaseTool] = (
        config["configurable"].get("toolset_tools", {}).get("ops", {})
    )
    tools: dict[str, BaseTool] = {"run_shell": run_shell, "fleet_exec": fleet_exec_tool}
    toolset_tools: dict[str, BaseTool] = {}
    for name, tool in configured.items():
        if name in tools:
            # Shadowing a builtin would also skip its role check in _validate.
            logger.warning("toolset tool %r shadows a builtin tool; skipping", name)
            continue
        toolset_tools[name] = tool
    tools = {**tools, **toolset_tools}

    def invoke(messages):
        return invoke_with_resilience("ops", cfg.models, messages)

    def validate(name: str, args: dict) -> str | None:
        if name in toolset_tools:
            return None  # toolset tools validate args against their own schema
        return _validate(name, args)

    prompt = PROMPT
    if toolset_tools:
        prompt += " You can also call these toolset tools the same JSON way: " + "; ".join(
            f"{name} - {tool.description}" for name, tool in toolset_tools.items()
        )
    out = run_tool_loop(invoke, prompt, state.get("messages", []), tools, validate)
    pending = pending_from_tool_loop(out)
    out.pop("approval", None)
    if pending and trust.is_a2a() and trust.in_subagent():
        return {**out, "result": SUBAGENT_APPROVAL_REFUSED}
    return {**out, "pending_approval": pending} if pending else out
