import json
import logging
from collections.abc import Callable

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import BaseTool

from .. import traces
from ..approval_protocol import ApprovalRequired
from ..permissions import PermissionDenied
from ..trust import ensure_active

logger = logging.getLogger("staffd.tool_loop")

MAX_TOOL_ROUNDS = 6
MAX_HISTORY_CHARS = 12000


def trim_messages(messages: list[BaseMessage], max_chars: int = MAX_HISTORY_CHARS) -> list[BaseMessage]:
    """Keep the original task and the newest messages within a char budget."""
    total = sum(len(m.content) for m in messages if isinstance(m.content, str))
    if total <= max_chars:
        return messages
    kept: list[BaseMessage] = []
    used = 0
    for message in reversed(messages):
        size = len(message.content) if isinstance(message.content, str) else 0
        if kept and used + size > max_chars:
            break
        kept.append(message)
        used += size
    kept.reverse()
    dropped = len(messages) - len(kept)
    note = HumanMessage(f"[{dropped} earlier message(s) trimmed to fit the prompt budget]")
    first = messages[:1]
    if first and first[0] not in kept:
        return [*first, note, *kept]
    return [note, *kept]

# Some chat templates (ornith) treat a conversation ending on an assistant turn as
# "continue the assistant text" and echo it back instead of answering. Always give
# the model a user turn to respond to.
CONTINUE_NUDGE = "Continue with the next step, or give your final answer."


def _ensure_user_turn(msgs: list[BaseMessage]) -> None:
    if msgs and isinstance(msgs[-1], AIMessage):
        msgs.append(HumanMessage(CONTINUE_NUDGE))


def parse_tool_call(text: str, allowed: frozenset[str]) -> tuple[str, dict] | None:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
    for data in _json_objects(text):
        if (
            isinstance(data, dict)
            and data.get("tool") in allowed
            and isinstance(data.get("args"), dict)
        ):
            return data["tool"], data["args"]
    return None


def parse_attempted_tool(text: str) -> str | None:
    """Best-effort tool name from a tool-call-shaped reply, even if unknown."""
    for data in _json_objects(text.strip()):
        if isinstance(data, dict) and isinstance(data.get("tool"), str):
            return data["tool"]
    return None


def _json_objects(text: str):
    """Yield every JSON value embedded in the text, outermost-first."""
    decoder = json.JSONDecoder()
    idx = text.find("{")
    while idx != -1:
        try:
            data, end = decoder.raw_decode(text[idx:])
        except json.JSONDecodeError:
            idx = text.find("{", idx + 1)
            continue
        yield data
        idx = text.find("{", idx + end)


_OUTPUT_HINTS = ("```", "Filesystem", "Mounted on", "$ ")


def looks_like_command_output(text: str) -> bool:
    return any(hint in text for hint in _OUTPUT_HINTS)


def merge_toolset_tools(
    builtin: dict[str, BaseTool], configured: dict[str, BaseTool]
) -> tuple[dict[str, BaseTool], dict[str, BaseTool]]:
    """Merge toolset tools over builtin tools, refusing to shadow them.

    Shadowing a builtin would also bypass its role check in _validate, so the
    builtin wins and the collision is logged. Returns (tools, merged_toolset_tools).
    """
    extra: dict[str, BaseTool] = {}
    for name, tool in configured.items():
        if name in builtin:
            logger.warning("toolset tool %r shadows a builtin tool; skipping", name)
            continue
        extra[name] = tool
    return {**builtin, **extra}, extra


def run_tool_loop(
    invoke: Callable[[list[BaseMessage]], BaseMessage],
    prompt: str,
    messages: list[BaseMessage],
    tools: dict[str, BaseTool],
    validate: Callable[[str, dict], str | None],
) -> dict:
    msgs = [SystemMessage(prompt), *trim_messages(messages)]
    produced: list[BaseMessage] = []
    _ensure_user_turn(msgs)
    reply = invoke(msgs)
    tool_ran = False
    for _ in range(MAX_TOOL_ROUNDS):
        call = parse_tool_call(reply.content or "", frozenset(tools))
        if call is None:
            attempted = parse_attempted_tool(reply.content or "")
            if attempted is None:
                break
            available = ", ".join(sorted(tools))
            correction = HumanMessage(
                f"Tool result: unknown tool {attempted!r}; available tools: {available}. "
                "Reply with one of the available tool names or a final answer."
            )
            msgs += [reply, correction]
            produced += [reply, correction]
            reply = invoke(msgs)
            continue
        name, args = call
        reason = validate(name, args)
        if reason is not None:
            text = f"invalid tool call: {reason}"
            return {"result": text, "messages": [AIMessage(text)]}
        ensure_active()
        tool_ran = True
        traces.record_tool_call(name, args)
        try:
            observation = tools[name].invoke(args)
        except ApprovalRequired as exc:
            text = f"approval required for {exc.tool}"
            return {
                "result": text,
                "approval": {"tool": exc.tool, "arguments": exc.arguments},
                "messages": [*produced, AIMessage(text)],
            }
        except PermissionDenied as exc:
            observation = f"permission denied: {exc}"
        except Exception as exc:
            observation = f"tool error: {exc}"
        observation_msg = HumanMessage(f"Tool result: {observation}")
        msgs += [reply, observation_msg]
        produced += [reply, observation_msg]
        reply = invoke(msgs)
    if (
        parse_tool_call(reply.content or "", frozenset(tools)) is not None
        or parse_attempted_tool(reply.content or "") is not None
    ):
        # Ran out of rounds while the model still wants a tool: never hand raw
        # tool-call JSON back as the final answer (the graph would route it back
        # to the same staff member and loop).
        text = (
            "stopped after the tool-round limit without a final answer; "
            "last result: " + (produced[-1].content if produced else "")
        )
        return {"result": text, "messages": [*produced, AIMessage(text)]}
    text = reply.content or ""
    if not tool_ran and looks_like_command_output(text):
        text += "\n\n[unverified - no tool was executed in this turn]"
    return {"result": text, "messages": [*produced, AIMessage(text)]}
