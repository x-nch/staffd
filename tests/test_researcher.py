import json
import sys
from pathlib import Path

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

from staffd.config import (
    AppConfig,
    ModelsConfig,
    ModelSpec,
    PermissionSet,
    PermissionsConfig,
    Provider,
    ServiceConfig,
    StaffSpec,
)
from staffd.tools import web


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def make_cfg() -> AppConfig:
    return AppConfig(
        staff={"researcher": StaffSpec(mission="research", model_role="researcher")},
        models=ModelsConfig(
            default_role="researcher",
            roles={
                "researcher": ModelSpec(
                    provider=Provider.llm_stack, model="coder-14b", base_url="http://x"
                )
            },
        ),
        permissions=PermissionsConfig(roles={"researcher": PermissionSet()}),
        service=ServiceConfig(),
    )


@pytest.fixture
def mock_web_http(monkeypatch):
    def install(handler):
        real_client = httpx.Client

        def factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return real_client(*args, **kwargs)

        monkeypatch.setattr("staffd.tools.web.httpx.Client", factory)

    return install


def test_web_search_formats_searxng_results(mock_web_http):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "192.168.1.10"
        assert request.url.port == 8888
        assert request.url.path == "/search"
        assert request.url.params["q"] == "staffd"
        assert request.url.params["format"] == "json"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "staffd docs",
                        "url": "https://example.com/staffd",
                        "content": "Staff orchestration.",
                    },
                    {
                        "title": "other",
                        "url": "https://example.com/other",
                        "content": "Other.",
                    },
                ]
            },
        )

    mock_web_http(handler)
    out = web.web_search.invoke({"query": "staffd"})

    assert "staffd docs - https://example.com/staffd" in out
    assert "Staff orchestration." in out
    assert out.index("staffd docs") < out.index("other")


def test_web_search_returns_unavailable_when_searxng_down(mock_web_http):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    mock_web_http(handler)

    assert web.web_search.invoke({"query": "staffd"}).startswith("web unavailable")


def test_web_search_returns_unavailable_on_http_error(mock_web_http):
    mock_web_http(lambda request: httpx.Response(503))

    assert web.web_search.invoke({"query": "staffd"}).startswith("web unavailable")


def test_rag_query_formats_hits(mock_web_http):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=[
                {
                    "path": "/repo/auth.py",
                    "line": 12,
                    "content": "def auth():\n    return True",
                    "citation": "/repo/auth.py:12",
                }
            ],
        )

    mock_web_http(handler)
    out = web.rag_query.invoke({"text": "where is auth", "k": 3})

    assert captured["path"] == "/search"
    assert captured["body"] == {"query": "where is auth", "k": 3}
    assert "/repo/auth.py:12" in out
    assert "def auth():" in out


def test_rag_query_returns_unavailable_when_ragd_down(mock_web_http):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    mock_web_http(handler)

    assert web.rag_query.invoke({"text": "auth"}).startswith("ragd unavailable")


def test_researcher_returns_cited_answer(monkeypatch):
    from staffd import staff

    @tool
    def fake_web_search(query: str) -> str:
        """Search the fake web."""
        assert query == "staffd"
        return "staffd docs - https://example.com/staffd\nLangGraph staff orchestration"

    final = "staffd is a LangGraph staff service (https://example.com/staffd)."
    seen: list = []
    roles: list = []

    class _Recording(_Scripted):
        def invoke(self, messages, *args, **kwargs):
            seen.append(messages)
            return super().invoke(messages, *args, **kwargs)

    model = _Recording(
        responses=[
            AIMessage(content='{"tool": "web_search", "args": {"query": "staffd"}}'),
            AIMessage(content=final),
        ]
    )
    monkeypatch.setattr(staff.researcher, "web_search", fake_web_search)
    monkeypatch.setattr(
        staff.researcher,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: roles.append(role) or model.invoke(messages),
    )

    out = staff.researcher.researcher_node(
        {"messages": [HumanMessage("research staffd")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert set(roles) == {"researcher"}
    assert out["result"] == final
    assert "https://example.com/staffd" in out["result"]
    assert any(
        isinstance(m, HumanMessage) and "https://example.com/staffd" in m.content
        for m in seen[1]
    )
    assert [m.type for m in out["messages"]] == ["ai", "human", "ai"]


def test_researcher_reports_web_unavailable(monkeypatch):
    from staffd import staff

    @tool
    def fake_web_search(query: str) -> str:
        """Search the fake web."""
        return "web unavailable (no response from http://127.0.0.1:8888)"

    model = _scripted(
        [
            '{"tool": "web_search", "args": {"query": "staffd"}}',
            "I could not search the web: web unavailable.",
        ]
    )
    monkeypatch.setattr(staff.researcher, "web_search", fake_web_search)
    monkeypatch.setattr(
        staff.researcher,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.researcher.researcher_node(
        {"messages": [HumanMessage("research staffd")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert "web unavailable" in out["result"]


def test_researcher_rejects_invalid_tool_args(monkeypatch):
    from staffd import staff

    model = _scripted(['{"tool": "web_search", "args": {}}'])
    monkeypatch.setattr(
        staff.researcher,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.researcher.researcher_node(
        {"messages": [HumanMessage("research staffd")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "query" in out["result"]


FAKE_MCP = [sys.executable, str(Path(__file__).parent / "fakes" / "mcp_server.py")]


def test_researcher_includes_mcp_tools(monkeypatch):
    from staffd.config import McpServerSpec
    from staffd.mcp.registry import McpRegistry
    from staffd.staff import researcher

    registry = McpRegistry(
        [McpServerSpec(name="fake", command=FAKE_MCP, read_only_tools=["echo"])]
    )
    registry.start()
    try:
        final = "the MCP echo tool said hi"
        seen: list = []

        class _Recording(_Scripted):
            def invoke(self, messages, *args, **kwargs):
                seen.append(messages)
                return super().invoke(messages, *args, **kwargs)

        model = _Recording(
            responses=[
                AIMessage(content='{"tool": "fake__echo", "args": {"text": "hi"}}'),
                AIMessage(content=final),
            ]
        )
        monkeypatch.setattr(
            researcher,
            "invoke_with_resilience",
            lambda role, cfg, messages, **kwargs: model.invoke(messages),
        )

        out = researcher.researcher_node(
            {"messages": [HumanMessage("research staffd")]},
            {
                "configurable": {
                    "app_config": make_cfg(),
                    "mcp_tools": registry.tools(),
                }
            },
        )
    finally:
        registry.stop()

    assert out["result"] == final
    # the model was told the MCP tool exists and saw its result fed back
    assert "fake__echo" in seen[0][0].content
    assert any(
        isinstance(m, HumanMessage) and m.content == "Tool result: hi" for m in seen[1]
    )
