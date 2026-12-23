"""Tool executions are attached to the latest trace turn."""

import json

from langchain_core.messages import AIMessage, HumanMessage

from staffd import traces
from staffd.staff.tool_loop import run_tool_loop


class _EchoTool:
    name = "echo"
    description = ""

    def invoke(self, args):
        return f"ok:{args['x']}"


def test_tool_call_attached_to_latest_turn():
    with traces.trace_job("job-1"):
        traces.record_turn(role="researcher", model="m", provider=None, messages=[], completion="")
        replies = iter(
            [
                AIMessage(content='{"tool": "echo", "args": {"x": 1}}'),
                AIMessage(content="done"),
            ]
        )
        out = run_tool_loop(
            lambda messages: next(replies),
            "system",
            [HumanMessage("go")],
            {"echo": _EchoTool()},
            lambda name, args: None,
        )
    assert out["result"] == "done"
    row = list(traces.store().iter_turns())[0]
    assert json.loads(row["tool_calls"]) == [{"tool": "echo", "args": {"x": 1}}]
