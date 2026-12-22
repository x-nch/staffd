import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

from staffd.staff.tool_loop import parse_tool_call, run_tool_loop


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


def test_invalid_args_return_error_answer():
    model = _Scripted(['{"tool": "echo", "args": {}}'])
    out = run_tool_loop(model, "sys", [HumanMessage("q")], {"echo": echo}, _validate)
    assert out["result"].startswith("invalid tool call:")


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
