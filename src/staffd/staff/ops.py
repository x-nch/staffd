from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import run_shell
from ..tools.fleet import fleet_exec_tool
from ..approvals import pending_from_tool_loop
from .tool_loop import run_tool_loop

PROMPT = (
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

    def invoke(messages):
        return invoke_with_resilience("ops", cfg.models, messages)

    tools = {"run_shell": run_shell, "fleet_exec": fleet_exec_tool}
    out = run_tool_loop(invoke, PROMPT, state.get("messages", []), tools, _validate)
    pending = pending_from_tool_loop(out)
    out.pop("approval", None)
    return {**out, "pending_approval": pending} if pending else out
