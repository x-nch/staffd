import json
import logging
import re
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
# Hard cap on one tool observation entering the conversation, applied centrally
# in run_tool_loop so every tool (shell, fleet, web, rag, MCP, toolsets) is
# bounded regardless of what it returns.
MAX_TOOL_OUTPUT_CHARS = 8000
TRUNCATED_MARKER = "\n[truncated]"

# Native XML tool frames (e.g. `<tool_call><function run_shell>{...}`) are not
# the JSON protocol the staff prompts describe; when a reply uses one, re-prompt
# once with the JSON form instead of treating the raw frame as the answer.
_NATIVE_TOOL_FRAME_HINTS = ("<tool_call>", "</tool_call>", "<function=", "<function>", "</function>")


def truncate_tool_output(text: str, max_chars: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    """Cap a tool observation at ``max_chars`` characters, marking the cut."""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(TRUNCATED_MARKER):
        return text[:max_chars]
    return text[: max_chars - len(TRUNCATED_MARKER)] + TRUNCATED_MARKER


def looks_like_native_tool_frame(text: str) -> bool:
    """True when a reply is an XML-style native tool call instead of the JSON protocol."""
    return any(hint in text for hint in _NATIVE_TOOL_FRAME_HINTS)


def _frame_name(tag: str) -> str | None:
    """Tool name carried by a ``<function ...>`` opening tag."""
    match = re.match(r"<function\s*=\s*([^\s>/]+)", tag)
    if match:
        return match.group(1)
    match = re.search(r"""name\s*=\s*["']([^"']*)["']""", tag)
    if match:
        return match.group(1)
    match = re.search(r"name\s*=\s*([^\s>/]+)", tag)
    return match.group(1) if match else None


def _function_frames(text: str, base: int = 0) -> list[tuple[int, str | None, str]]:
    """Every ``<function ...>...</function>`` frame as (start, name, body), left to right."""
    frames: list[tuple[int, str | None, str]] = []
    pos = 0
    while True:
        fn = text.find("<function", pos)
        if fn == -1:
            break
        close = text.find("</function>", fn)
        if close == -1:
            break
        tag_end = text.find(">", fn)
        if tag_end == -1 or tag_end > close:
            pos = fn + len("<function")
            continue
        frames.append(
            (base + fn, _frame_name(text[fn : tag_end + 1]), text[tag_end + 1 : close])
        )
        pos = close + len("</function>")
    return frames


def _native_candidates(text: str) -> list[tuple[int, str | None, str, bool]]:
    """Native frames in document order as (start, name, body, json_style).

    ``json_style`` marks a ``<tool_call>{"name": ..., "arguments": {...}}</tool_call>``
    wrapper whose body is JSON instead of a nested ``<function>`` tag.
    """
    cands: list[tuple[int, str | None, str, bool]] = []
    pos = 0
    while pos < len(text):
        tc = text.find("<tool_call", pos)
        fn = text.find("<function", pos)
        if tc == -1 and fn == -1:
            break
        if fn != -1 and (tc == -1 or fn < tc):
            close = text.find("</function>", fn)
            if close == -1:
                pos = fn + len("<function")
                continue
            tag_end = text.find(">", fn)
            if tag_end == -1 or tag_end > close:
                pos = fn + len("<function")
                continue
            cands.append(
                (fn, _frame_name(text[fn : tag_end + 1]), text[tag_end + 1 : close], False)
            )
            pos = close + len("</function>")
        else:
            close = text.find("</tool_call>", tc)
            if close == -1:
                pos = tc + len("<tool_call")
                continue
            inner = text[tc + len("<tool_call>") : close]
            base = tc + len("<tool_call>")
            cands.append((tc, None, inner, True))
            cands.extend((s, n, b, False) for s, n, b in _function_frames(inner, base))
            pos = close + len("</tool_call>")
    return cands


def _decode_json_object(text: str) -> dict | None:
    """The JSON value in ``text`` when it is an object, else None."""
    try:
        data = json.loads(text.strip())
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _frame_args(body: str) -> dict | None:
    """Arguments carried by a function frame body; empty body means {}."""
    stripped = body.strip()
    if not stripped:
        return {}
    return _decode_json_object(body)


def parse_native_tool_call(text: str, allowed: frozenset[str]) -> tuple[str, dict] | None:
    """Extract the first valid native XML tool-call frame from ``text``.

    Supported shapes, with whitespace and surrounding prose tolerated:
      <tool_call><function=NAME>{json}</function></tool_call>
      <tool_call><function name="NAME">{json}</function></tool_call>
      <function=NAME>{json}</function>
      <function name="NAME">{json}</function>
      <tool_call>{"name": "NAME", "arguments": {...}}</tool_call>
    NAME must be in ``allowed`` and the JSON body must decode to an object;
    an empty body counts as {}. A frame that is not valid is skipped and the
    next one is tried; None when no valid frame remains.
    """
    for _start, name, body, json_style in _native_candidates(text):
        if json_style:
            data = _decode_json_object(body)
            if data is None:
                continue
            frame_name = data.get("name")
            if not isinstance(frame_name, str) or frame_name not in allowed:
                continue
            args = data.get("arguments")
            if args is None:
                args = {}
            if not isinstance(args, dict):
                continue
            return frame_name, args
        if name is None or name not in allowed:
            continue
        args = _frame_args(body)
        if args is None:
            continue
        return name, args
    return None


def looks_like_tool_call_json(text: str) -> bool:
    """True when a reply is tool-call JSON that ``parse_tool_call`` could not parse.

    Whitespace and an optional leading ```json / ``` fence are stripped first;
    the reply then has to start with ``{`` and mention the ``"tool"`` key, the
    shape of an intended tool call with broken quoting or braces. Ordinary
    prose and plain answers return False.
    """
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.split("\n", 1)
        fence = lines[0].strip().lower()
        if fence in ("```", "```json"):
            stripped = lines[1].strip() if len(lines) > 1 else ""
        else:
            rest = stripped[3:]
            if rest.lower().startswith("json"):
                rest = rest[4:]
            stripped = rest.lstrip()
        if stripped.endswith("```"):
            stripped = stripped[:-3].rstrip()
    return stripped.startswith("{") and '"tool"' in stripped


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
    max_output_chars: int = MAX_TOOL_OUTPUT_CHARS,
) -> dict:
    msgs = [SystemMessage(prompt), *trim_messages(messages)]
    produced: list[BaseMessage] = []
    _ensure_user_turn(msgs)
    reply = invoke(msgs)
    tool_ran = False
    for _ in range(MAX_TOOL_ROUNDS):
        text = reply.content or ""
        call = parse_tool_call(text, frozenset(tools))
        if call is None:
            call = parse_native_tool_call(text, frozenset(tools))
        if call is None:
            attempted = parse_attempted_tool(text)
            if attempted is None:
                if looks_like_native_tool_frame(text):
                    available = ", ".join(sorted(tools))
                    correction = HumanMessage(
                        "Tool result: that reply used a native XML <tool_call> frame. "
                        "Use the JSON form instead, exactly: "
                        '{"tool": "<name>", "args": {...}}. '
                        f"Available tools: {available}."
                    )
                    msgs += [reply, correction]
                    produced += [reply, correction]
                    reply = invoke(msgs)
                    continue
                if looks_like_tool_call_json(text):
                    correction = HumanMessage(
                        "Tool result: malformed tool call JSON. "
                        'Reply with exactly {"tool": "<name>", "args": {...}}.'
                    )
                    msgs += [reply, correction]
                    produced += [reply, correction]
                    reply = invoke(msgs)
                    continue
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
            correction = HumanMessage(
                f"Tool result: invalid tool call: {reason}. "
                f"Fix the arguments for {name!r} and reply with the corrected JSON tool call: "
                f'{{"tool": "{name}", "args": {{...}}}}. '
                'Every argument (including "role") must be inside "args", never at the top level. '
                "Or give a final answer."
            )
            msgs += [reply, correction]
            produced += [reply, correction]
            reply = invoke(msgs)
            continue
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
        observation = truncate_tool_output(str(observation), max_output_chars)
        observation_msg = HumanMessage(f"Tool result: {observation}")
        msgs += [reply, observation_msg]
        produced += [reply, observation_msg]
        reply = invoke(msgs)
    final_text = reply.content or ""
    final_call = parse_tool_call(final_text, frozenset(tools))
    final_native = None
    if final_call is None:
        final_native = parse_native_tool_call(final_text, frozenset(tools))
    if final_call is not None:
        final_reason = validate(*final_call)
        if final_reason is not None:
            text = f"invalid tool call: {final_reason}"
            return {"result": text, "messages": [*produced, AIMessage(text)]}
    elif final_native is not None:
        final_reason = validate(*final_native)
        if final_reason is not None:
            text = f"invalid tool call: {final_reason}"
            return {"result": text, "messages": [*produced, AIMessage(text)]}
    if (
        final_call is not None
        or final_native is not None
        or parse_attempted_tool(final_text) is not None
        or looks_like_native_tool_frame(final_text)
    ):
        # Ran out of rounds while the model still wants a tool: never hand raw
        # tool-call JSON back as the final answer (the graph would route it back
        # to the same staff member and loop).
        text = (
            "stopped after the tool-round limit without a final answer; "
            "last result: " + (produced[-1].content if produced else "")
        )
        return {"result": text, "messages": [*produced, AIMessage(text)]}
    if (
        parse_tool_call(final_text, frozenset(tools)) is None
        and parse_native_tool_call(final_text, frozenset(tools)) is None
        and looks_like_tool_call_json(final_text)
    ):
        # The model ended on broken tool-call JSON: never hand the raw fragment
        # back as the answer (the graph would route it to the same tool loop).
        text = "invalid tool call: malformed JSON"
        return {"result": text, "messages": [*produced, AIMessage(text)]}
    if not tool_ran and looks_like_command_output(final_text):
        final_text += "\n\n[unverified - no tool was executed in this turn]"
    return {"result": final_text, "messages": [*produced, AIMessage(final_text)]}
