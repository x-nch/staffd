"""Executor node: MCP registry tools are available alongside the built-ins."""

import sys
from pathlib import Path

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage

from staffd.config import (
    AppConfig,
    McpServerSpec,
    ModelsConfig,
    ModelSpec,
    PermissionSet,
    PermissionsConfig,
    Provider,
    ServiceConfig,
    StaffSpec,
)

FAKE_MCP = [sys.executable, str(Path(__file__).parent / "fakes" / "mcp_server.py")]


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def make_cfg() -> AppConfig:
    return AppConfig(
        staff={"executor": StaffSpec(mission="execute", model_role="executor")},
        models=ModelsConfig(
            default_role="executor",
            roles={
                "executor": ModelSpec(
                    provider=Provider.llm_stack, model="coder-14b", base_url="http://x"
                )
            },
        ),
        permissions=PermissionsConfig(roles={"executor": PermissionSet()}),
        service=ServiceConfig(),
    )


def test_executor_includes_mcp_tools(monkeypatch):
    from staffd.mcp.registry import McpRegistry
    from staffd.staff import executor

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
            executor,
            "invoke_with_resilience",
            lambda role, cfg, messages, **kwargs: model.invoke(messages),
        )

        out = executor.executor_node(
            {"messages": [HumanMessage("execute staffd")]},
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
