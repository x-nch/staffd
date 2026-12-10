import json

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
from ..models import build_chat_model
from ..state import StaffState
from ..tools import run_shell

PROMPT = (
    "You are the ops staff member. You can run allow-listed local shell checks with role='ops'. "
    "To run a check, reply with ONLY a JSON object of the form "
    '{"tool": "run_shell", "args": {"command": "<command>", "role": "ops"}}. '
    "Otherwise reply with plain prose as your final answer. Report findings briefly."
)

MAX_TOOL_ROUNDS = 2


def _parse_tool_args(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    if (
        isinstance(data, dict)
        and data.get("tool") == "run_shell"
        and isinstance(data.get("args"), dict)
    ):
        return data["args"]
    return None


def _validate_tool_args(args: dict) -> str | None:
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
    msgs = [SystemMessage(PROMPT), *state.get("messages", [])]
    produced: list[BaseMessage] = []
    reply = model.invoke(msgs)
    for _ in range(MAX_TOOL_ROUNDS):
        args = _parse_tool_args(reply.content or "")
        if args is None:
            break
        reason = _validate_tool_args(args)
        if reason is not None:
            text = f"invalid tool call: {reason}"
            return {"result": text, "messages": [AIMessage(text)]}
        observation = run_shell.invoke(args)
        observation_msg = HumanMessage(f"Tool result: {observation}")
        msgs += [reply, observation_msg]
        produced += [reply, observation_msg]
        reply = model.invoke(msgs)
    text = reply.content or ""
    return {"result": text, "messages": [*produced, AIMessage(text)]}
