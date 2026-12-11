import json
from collections.abc import Callable

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import BaseTool

from ..permissions import PermissionDenied

MAX_TOOL_ROUNDS = 2


def parse_tool_call(text: str, allowed: frozenset[str]) -> tuple[str, dict] | None:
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
        and data.get("tool") in allowed
        and isinstance(data.get("args"), dict)
    ):
        return data["tool"], data["args"]
    return None


def run_tool_loop(
    model: BaseChatModel,
    prompt: str,
    messages: list[BaseMessage],
    tools: dict[str, BaseTool],
    validate: Callable[[str, dict], str | None],
) -> dict:
    msgs = [SystemMessage(prompt), *messages]
    produced: list[BaseMessage] = []
    reply = model.invoke(msgs)
    for _ in range(MAX_TOOL_ROUNDS):
        call = parse_tool_call(reply.content or "", frozenset(tools))
        if call is None:
            break
        name, args = call
        reason = validate(name, args)
        if reason is not None:
            text = f"invalid tool call: {reason}"
            return {"result": text, "messages": [AIMessage(text)]}
        try:
            observation = tools[name].invoke(args)
        except PermissionDenied as exc:
            observation = f"permission denied: {exc}"
        except Exception as exc:
            observation = f"tool error: {exc}"
        observation_msg = HumanMessage(f"Tool result: {observation}")
        msgs += [reply, observation_msg]
        produced += [reply, observation_msg]
        reply = model.invoke(msgs)
    text = reply.content or ""
    return {"result": text, "messages": [*produced, AIMessage(text)]}
