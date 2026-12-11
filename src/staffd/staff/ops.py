from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
from ..models import build_chat_model
from ..state import StaffState
from ..tools import run_shell
from .tool_loop import run_tool_loop

PROMPT = (
    "You are the ops staff member. You can run allow-listed local shell checks with role='ops'. "
    "To run a check, reply with ONLY a JSON object of the form "
    '{"tool": "run_shell", "args": {"command": "<command>", "role": "ops"}}. '
    "Otherwise reply with plain prose as your final answer. Report findings briefly."
)


def _validate(name: str, args: dict) -> str | None:
    command = args.get("command")
    role = args.get("role")
    if not isinstance(command, str) or not command.strip():
        return "missing or non-string 'command'"
    if not isinstance(role, str) or not role.strip():
        return "missing or non-string 'role'"
    return None


def ops_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    model = build_chat_model("ops", cfg.models)
    return run_tool_loop(
        model, PROMPT, state.get("messages", []), {"run_shell": run_shell}, _validate
    )
