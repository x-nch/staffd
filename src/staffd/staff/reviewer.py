from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import run_shell
from .tool_loop import run_tool_loop

PROMPT = (
    "You are the reviewer staff member. You critique work before it ships: read the diff, "
    "the files and the test output, then give a verdict. You can run allow-listed "
    "read-only local commands with run_shell. "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "reviewer"}}. '
    "Your final answer must be a short review: what is good, what is wrong (most severe "
    "first), and a verdict - APPROVE or CHANGES NEEDED. You never modify anything and "
    "never take external actions."
)


def _validate(name: str, args: dict) -> str | None:
    command = args.get("command")
    role = args.get("role")
    if not isinstance(command, str) or not command.strip():
        return "missing or non-string 'command'"
    if role != "reviewer":
        return "'role' must be 'reviewer'"
    return None


def reviewer_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]

    def invoke(messages):
        return invoke_with_resilience("reviewer", cfg.models, messages)

    return run_tool_loop(invoke, PROMPT, state.get("messages", []), {"run_shell": run_shell}, _validate)
