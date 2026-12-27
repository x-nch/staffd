import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

from staffd.staff.tool_loop import (
    looks_like_tool_call_json,
    parse_native_tool_call,
    parse_tool_call,
    run_tool_loop,
)


@tool
def echo(text: str) -> str:
    """Echo text."""
    return f"echoed {text}"


def _validate(name: str, args: dict) -> str | None:
    if not isinstance(args.get("text"), str):
        return "missing 'text'"
    return None


class _Scripted:
    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.seen: list[list] = []

    def __call__(self, messages):
        self.seen.append(list(messages))
        reply = self.replies.pop(0) if self.replies else "done"
        return AIMessage(content=reply)


def _call(text="hi"):
    return '{"tool": "echo", "args": {"text": "%s"}}' % text


def test_returns_plain_final_answer():
    model = _Scripted(["the answer"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "the answer"


def test_runs_tool_then_answers():
    model = _Scripted([_call(), "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage) and "echoed hi" in m.content for m in out["messages"]
    )


def test_round_limit_never_returns_tool_json_as_answer():
    from staffd.staff.tool_loop import MAX_TOOL_ROUNDS

    model = _Scripted([_call(str(i)) for i in range(MAX_TOOL_ROUNDS + 1)])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert parse_tool_call(out["result"], frozenset({"echo"})) is None
    assert out["result"].startswith("stopped after the tool-round limit")
    assert f"echoed {MAX_TOOL_ROUNDS - 1}" in out["result"]


def test_invalid_args_get_corrective_feedback_then_succeed():
    model = _Scripted(['{"tool": "echo", "args": {}}', _call("hi"), "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage) and "invalid tool call" in m.content
        for m in out["messages"]
    )
    assert any(
        isinstance(m, HumanMessage) and "echoed hi" in m.content for m in out["messages"]
    )


def test_invalid_args_never_fixed_return_error_answer():
    model = _Scripted(['{"tool": "echo", "args": {}}'] * 10)
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"].startswith("invalid tool call:")
    assert parse_tool_call(out["result"], frozenset({"echo"})) is None


def test_plain_answer_after_invalid_args_is_kept():
    model = _Scripted(['{"tool": "echo", "args": {}}', "I cannot call echo without text."])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "I cannot call echo without text."


def test_native_xml_tool_frame_is_executed():
    xml_frame = (
        "<tool_call>\n"
        "<function=echo>\n"
        '{"text": "hi"}\n'
        "</function>\n"
        "</tool_call>"
    )
    model = _Scripted([xml_frame, "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage) and "echoed hi" in m.content for m in out["messages"]
    )
    assert not any(
        isinstance(m, HumanMessage) and "JSON form" in m.content for m in out["messages"]
    )


def test_unparseable_xml_frame_gets_json_correction():
    bad_frame = "<function=echo>{oops not json}</function>"
    model = _Scripted([bad_frame, _call("hi"), "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage)
        and "JSON form" in m.content
        and "<tool_call>" in m.content
        for m in out["messages"]
    )
    assert any(
        isinstance(m, HumanMessage) and "echoed hi" in m.content for m in out["messages"]
    )


def test_native_xml_tool_frame_is_never_returned_as_the_answer():
    xml_frame = '<tool_call>\n<function=echo>\n{"text": "hi"}\n</function>\n</tool_call>'
    model = _Scripted([xml_frame] * 10)
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"].startswith("stopped after the tool-round limit")
    assert "<function=" not in out["result"]


def test_parse_native_function_equals_shape():
    frame = '<function=echo>{"text": "hi"}</function>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_parse_native_wrapper_same_line():
    frame = '<tool_call><function=echo>{"text": "hi"}</function></tool_call>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_parse_native_wrapper_multiline():
    frame = "<tool_call>\n<function=echo>\n" '{"text": "hi"}\n' "</function>\n</tool_call>"
    assert parse_native_tool_call(frame, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_parse_native_attribute_style():
    frame = '<function name="echo">{"text": "hi"}</function>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_parse_native_attribute_style_wrapper():
    frame = '<tool_call><function name="echo">{"text": "hi"}</function></tool_call>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_parse_native_json_style():
    frame = '<tool_call>{"name": "echo", "arguments": {"text": "hi"}}</tool_call>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_parse_native_json_style_missing_arguments_is_empty():
    frame = "<tool_call>" '{"name": "echo"}' "</tool_call>"
    assert parse_native_tool_call(frame, frozenset({"echo"})) == ("echo", {})


def test_parse_native_empty_body_is_empty_args():
    frame = "<function=echo></function>"
    assert parse_native_tool_call(frame, frozenset({"echo"})) == ("echo", {})


def test_parse_native_tolerates_surrounding_prose():
    text = "Sure thing!\n\n<function=echo>" '{"text": "hi"}' "</function>\nthanks"
    assert parse_native_tool_call(text, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_parse_native_unknown_tool_returns_none():
    frame = '<function=exec>{"command": "ls"}</function>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) is None


def test_parse_native_invalid_json_returns_none():
    frame = "<function=echo>{not json}</function>"
    assert parse_native_tool_call(frame, frozenset({"echo"})) is None


def test_parse_native_non_dict_args_returns_none():
    frame = '<function=echo>["a", "b"]</function>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) is None


def test_parse_native_json_style_unknown_tool_returns_none():
    frame = '<tool_call>{"name": "exec", "arguments": {}}</tool_call>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) is None


def test_parse_native_json_style_non_dict_arguments_returns_none():
    frame = '<tool_call>{"name": "echo", "arguments": "nope"}</tool_call>'
    assert parse_native_tool_call(frame, frozenset({"echo"})) is None


def test_parse_native_skips_invalid_frame_and_keeps_looking():
    text = '<function=exec>{"a": 1}</function> then <function=echo>{"text": "hi"}</function>'
    assert parse_native_tool_call(text, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_large_tool_output_is_truncated_with_marker():
    from staffd.staff.tool_loop import MAX_TOOL_OUTPUT_CHARS, TRUNCATED_MARKER
    from langchain_core.tools import tool

    @tool
    def flood() -> str:
        """Return a very large output."""
        return "x" * (MAX_TOOL_OUTPUT_CHARS * 3)

    replies = iter(['{"tool": "flood", "args": {}}', "final"])
    out = run_tool_loop(
        lambda m: AIMessage(content=next(replies)), "sys", [], {"flood": flood}, lambda n, a: None
    )
    assert out["result"] == "final"
    obs = [m.content for m in out["messages"] if isinstance(m, HumanMessage)][0]
    assert obs.endswith(TRUNCATED_MARKER.strip())
    assert len(obs) <= len("Tool result: ") + MAX_TOOL_OUTPUT_CHARS
    assert obs.count("x") < MAX_TOOL_OUTPUT_CHARS * 3


def test_truncate_tool_output_helper():
    from staffd.staff.tool_loop import truncate_tool_output

    assert truncate_tool_output("short", 100) == "short"
    out = truncate_tool_output("a" * 50, 20)
    assert len(out) == 20
    assert out.endswith("[truncated]")


def test_history_ending_on_assistant_gets_a_user_nudge():
    model = _Scripted(["ok"])
    run_tool_loop(
        model,
        "sys",
        [HumanMessage("q"), AIMessage("previous tool json")],
        {"echo": echo},
        _validate,
    )
    last = model.seen[0][-1]
    assert isinstance(last, HumanMessage)
    assert last.content != "q"


def test_parses_tool_call_wrapped_in_prose():
    call = parse_tool_call(
        'I\'ll search.\n\n{"tool": "echo", "args": {"text": "hi"}}', frozenset({"echo"})
    )
    assert call == ("echo", {"text": "hi"})


def test_parses_fenced_tool_call():
    call = parse_tool_call(
        '```json\n{"tool": "echo", "args": {"text": "hi"}}\n```', frozenset({"echo"})
    )
    assert call == ("echo", {"text": "hi"})


def test_parses_first_valid_call_when_reply_has_several_objects():
    text = (
        '{"tool": "rag_query", "args": {"text": "x"}}\n'
        '{"tool": "echo", "args": {"text": "hi"}}'
    )
    assert parse_tool_call(text, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_parses_call_after_invalid_json_fragment():
    text = 'note {not json} then {"tool": "echo", "args": {"text": "hi"}}'
    assert parse_tool_call(text, frozenset({"echo"})) == ("echo", {"text": "hi"})


def test_approval_required_stops_loop_and_returns_approval():
    from staffd.approval_protocol import ApprovalRequired
    from langchain_core.tools import tool

    @tool
    def risky(x: str) -> str:
        """A tool needing approval."""
        raise ApprovalRequired("risky", {"x": x})

    replies = iter(["{\"tool\": \"risky\", \"args\": {\"x\": \"1\"}}"])
    calls = []

    def invoke(messages):
        calls.append(1)
        return AIMessage(content=next(replies))

    out = run_tool_loop(invoke, "sys", [], {"risky": risky}, lambda name, args: None)
    assert out["approval"] == {"tool": "risky", "arguments": {"x": "1"}}
    assert out["result"] == "approval required for risky"
    assert len(calls) == 1  # no further model call


def test_long_history_is_trimmed_to_budget():
    from langchain_core.messages import HumanMessage
    from staffd.staff.tool_loop import trim_messages

    history = [HumanMessage(content=f"msg {i} " + "x" * 1000) for i in range(50)]
    trimmed = trim_messages(history, max_chars=5000)
    total = sum(len(m.content) for m in trimmed)
    assert total <= 5000 + 200          # budget + the trim note
    assert trimmed[0].content == history[0].content      # original task kept
    assert trimmed[-1].content == history[-1].content    # newest kept
    assert any("trimmed" in m.content for m in trimmed)


def test_short_history_untouched():
    from langchain_core.messages import HumanMessage
    from staffd.staff.tool_loop import trim_messages

    history = [HumanMessage(content="short")]
    assert trim_messages(history, max_chars=5000) == history


def test_fabricated_output_flagged_when_no_tool_ran():
    fenced = "```\nFilesystem Size Used\n/dev/sda1 50G 12G\n```"
    out = run_tool_loop(lambda m: AIMessage(content=fenced), "sys", [], {}, lambda n, a: None)
    assert out["result"].endswith("[unverified - no tool was executed in this turn]")


def test_real_tool_output_not_flagged():
    from langchain_core.tools import tool

    @tool
    def df() -> str:
        """disk usage"""
        return "/dev/disk3s1s1 228Gi"

    replies = iter(['{"tool": "df", "args": {}}', "```\n/dev/disk3s1s1 228Gi\n```"])
    out = run_tool_loop(lambda m: AIMessage(content=next(replies)), "sys", [], {"df": df},
                        lambda n, a: None)
    assert "[unverified" not in out["result"]


def test_merge_toolset_tools_refuses_shadowing():
    from langchain_core.tools import tool
    from staffd.staff.tool_loop import merge_toolset_tools

    @tool
    def a() -> str:
        """A"""
        return "a"

    @tool
    def b() -> str:
        """B"""
        return "b"

    merged, extra = merge_toolset_tools({"a": a}, {"a": b, "c": b})
    assert set(merged) == {"a", "c"}
    assert set(extra) == {"c"}
    assert merged["a"] is a          # builtin wins over a shadowing toolset tool


def test_unknown_tool_name_gets_corrective_feedback():
    model = _Scripted(['{"tool": "exec", "args": {"command": "ls"}}', _call("hi"), "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage) and "unknown tool" in m.content and "echo" in m.content
        for m in out["messages"]
    )


def test_tool_loop_stops_when_job_cancelled():
    from staffd.trust import JobCancelled, set_cancel_check
    replies = iter(['{"tool": "echo", "args": {}}'])
    set_cancel_check(lambda: True)
    try:
        with pytest.raises(JobCancelled):
            run_tool_loop(lambda m: AIMessage(content=next(replies)), "sys", [], {"echo": echo}, lambda n, a: None)
    finally:
        set_cancel_check(None)


def test_unknown_tool_is_never_returned_as_the_answer():
    model = _Scripted(['{"tool": "exec", "args": {}}'] * 10)
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"].startswith("stopped after the tool-round limit")
    assert parse_tool_call(out["result"], frozenset({"echo"})) is None


def test_looks_like_tool_call_json_guards():
    assert looks_like_tool_call_json('{"tool": "echo", "args": {"text": "hi"')
    assert looks_like_tool_call_json('{"tool": "echo", "args": {"text": "hi}')
    assert looks_like_tool_call_json('```json\n{"tool": "echo"\n```')
    assert looks_like_tool_call_json('```\n{"tool": "echo"\n```')
    assert looks_like_tool_call_json('  {"tool": "echo"}  ')
    assert not looks_like_tool_call_json("the answer is 42")
    assert not looks_like_tool_call_json('{"foo": 1}')
    assert not looks_like_tool_call_json("<function=echo>{}</function>")
    assert not looks_like_tool_call_json("")
    assert not looks_like_tool_call_json("```\nnot json\n```")


def test_malformed_json_gets_reprompted_then_succeeds():
    malformed = '{"tool": "echo", "args": {"text": "hi"'
    model = _Scripted([malformed, _call("hi"), "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage) and "malformed tool call JSON" in m.content
        for m in out["messages"]
    )
    assert any(
        isinstance(m, HumanMessage) and "echoed hi" in m.content for m in out["messages"]
    )


def test_malformed_json_missing_quote_gets_reprompted():
    malformed = '{"tool": "echo", "args": {"text": "hi}'
    model = _Scripted([malformed, _call("hi"), "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage) and "malformed tool call JSON" in m.content
        for m in out["messages"]
    )


def test_repeated_malformed_json_returns_error_not_raw():
    malformed = '{"tool": "echo", "args": {"text": "hi"'
    model = _Scripted([malformed] * 10)
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "invalid tool call: malformed JSON"
    assert malformed not in out["result"]
    assert parse_tool_call(out["result"], frozenset({"echo"})) is None
    assert out["messages"][-1].content == "invalid tool call: malformed JSON"


def test_fenced_malformed_json_never_returned_as_answer():
    malformed = "```json\n" '{"tool": "echo", "args": {"text": "hi"\n' "```"
    model = _Scripted([malformed] * 10)
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "invalid tool call: malformed JSON"
    assert malformed not in out["result"]


def test_native_xml_frame_invalid_args_gets_corrective_feedback():
    frame = "<function=echo>{}</function>"
    model = _Scripted([frame, _call("hi"), "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage) and "invalid tool call" in m.content
        for m in out["messages"]
    )
    assert any(
        isinstance(m, HumanMessage) and "echoed hi" in m.content for m in out["messages"]
    )


def test_unknown_tool_xml_frame_gets_json_correction():
    frame = '<function=exec>{"command": "ls"}</function>'
    model = _Scripted([frame, _call("hi"), "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    assert any(
        isinstance(m, HumanMessage)
        and "JSON form" in m.content
        and "<tool_call>" in m.content
        for m in out["messages"]
    )

def test_invalid_args_correction_names_exact_tool_and_role_inside_args():
    """Verify correction message contains the exact tool JSON and inside args note."""
    model = _Scripted(['{"tool": "echo", "args": {}}', '{"tool": "echo", "args": {"text": "hi"}}', "final"])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"] == "final"
    human_messages = [m for m in out["messages"] if isinstance(m, HumanMessage)]
    # The correction message should contain the exact tool JSON shape
    assert any('{"tool": "echo", "args":' in m.content for m in human_messages)
    # And the note about role being inside "args"
    assert any('inside "args"' in m.content for m in human_messages)


