"""Model calls are recorded as trace turns."""

import httpx
from langchain_core.messages import AIMessage, HumanMessage

from staffd import traces
from staffd.config import ModelSpec, ModelsConfig, Provider
from staffd.models import invoke_with_resilience, stream_with_resilience


class _EchoModel:
    model_name = "echo-1"

    def invoke(self, messages):
        return AIMessage(content="echo")

    def with_retry(self, **_kwargs):
        return self

    def stream(self, messages):
        yield AIMessage(content="ec")
        yield AIMessage(content="ho")


def _cfg():
    return ModelsConfig(
        default_role="researcher",
        roles={
            "researcher": ModelSpec(
                provider=Provider.llm_stack, model="m1", base_url="http://x"
            )
        },
    )


def test_invoke_records_turn(tmp_path):
    with traces.trace_job("job-1"):
        invoke_with_resilience(
            "researcher", _cfg(), [HumanMessage("hi")], model=_EchoModel()
        )
    rows = list(traces.store().iter_turns())
    assert len(rows) == 1
    assert rows[0]["job_id"] == "job-1"
    assert rows[0]["role"] == "researcher"
    assert rows[0]["model"] == "echo-1"
    assert rows[0]["completion"] == "echo"
    assert "hi" in rows[0]["messages"]


def test_invoke_without_job_records_nothing():
    invoke_with_resilience(
        "researcher", _cfg(), [HumanMessage("hi")], model=_EchoModel()
    )
    assert traces.store().count() == 0


def test_stream_records_one_turn(mock_http):
    """stream_with_resilience builds LlmStackChatModel from config; fake its SSE body."""

    def handler(request):
        body = (
            'data: {"choices": [{"delta": {"content": "ec"}}]}\n\n'
            'data: {"choices": [{"delta": {"content": "ho"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=body)

    mock_http(handler)
    with traces.trace_job("job-2"):
        chunks = list(stream_with_resilience("researcher", _cfg(), [HumanMessage("hi")]))
    assert "".join(c.content for c in chunks) == "echo"
    rows = list(traces.store().iter_turns())
    assert len(rows) == 1
    assert rows[0]["completion"] == "echo"
