import json

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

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
from staffd.graph import build_graph


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _patch_invoke(monkeypatch, module, model):
    monkeypatch.setattr(
        module,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )


def make_cfg() -> AppConfig:
    return AppConfig(
        staff={"ops": StaffSpec(mission="ops", model_role="ops")},
        models=ModelsConfig(
            default_role="ops",
            roles={
                "supervisor": ModelSpec(
                    provider=Provider.cloud, model="m", base_url="http://x", api_key_env=None
                ),
                "ops": ModelSpec(provider=Provider.llm_stack, model="m", base_url="http://x"),
            },
        ),
        permissions=PermissionsConfig(roles={"ops": PermissionSet()}),
        service=ServiceConfig(),
    )


def test_supervisor_routes_to_ops_then_finishes(monkeypatch):
    from staffd import staff, supervisor

    cfg = make_cfg()
    # The supervisor is asked once to dispatch, then once more after ops reports
    # back; the scripted models must persist across calls (one instance each).
    sup_model = _scripted(["ops", "FINISH"])
    ops_model = _scripted(["checked services: all up"])
    _patch_invoke(monkeypatch, supervisor, sup_model)
    _patch_invoke(monkeypatch, staff.ops, ops_model)
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("check services")]},
        config={"configurable": {"thread_id": "t1", "app_config": cfg}},
    )
    assert "all up" in out["result"]


def test_supervisor_routes_to_researcher_then_finishes(monkeypatch):
    from staffd import staff, supervisor

    cfg = make_cfg()
    sup_model = _scripted(["researcher", "FINISH"])
    researcher_model = _scripted(["found: staffd uses LangGraph"])
    _patch_invoke(monkeypatch, supervisor, sup_model)
    _patch_invoke(monkeypatch, staff.researcher, researcher_model)
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("research staffd")]},
        config={"configurable": {"thread_id": "t2", "app_config": cfg}},
    )
    assert "LangGraph" in out["result"]


def test_supervisor_routes_to_planner_then_executor_then_finishes(monkeypatch):
    from staffd import staff, supervisor

    cfg = make_cfg()
    sup_model = _scripted(["planner", "executor", "FINISH"])
    planner_model = _scripted(["1. executor: list the staff module files"])
    executor_model = _scripted(["listed: planner.py is present"])
    _patch_invoke(monkeypatch, supervisor, sup_model)
    _patch_invoke(monkeypatch, staff.planner, planner_model)
    _patch_invoke(monkeypatch, staff.executor, executor_model)
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("plan and do it")]},
        config={"configurable": {"thread_id": "t-plan", "app_config": cfg}},
    )
    assert "planner.py is present" in out["result"]
    plan_seen = any(
        "executor: list the staff module files" in m.content
        for m in out["messages"]
        if isinstance(m, AIMessage)
    )
    assert plan_seen


def test_supervisor_routes_to_drafter_then_finishes(monkeypatch):
    from staffd import staff, supervisor

    cfg = make_cfg()
    sup_model = _scripted(["drafter", "FINISH"])
    drafter_model = _scripted(["drafted the brief"])
    _patch_invoke(monkeypatch, supervisor, sup_model)
    _patch_invoke(monkeypatch, staff.drafter, drafter_model)
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("draft a brief")]},
        config={"configurable": {"thread_id": "t3", "app_config": cfg}},
    )
    assert "drafted" in out["result"]


def test_ops_node_runs_json_tool_request(monkeypatch):
    from staffd import staff
    from staffd.tools import shell

    shell.configure_permissions(
        PermissionsConfig(roles={"ops": PermissionSet(shell_allow=["echo *"])})
    )
    tool_reply = (
        '{"tool": "run_shell", "args": {"command": "echo hello from ops", "role": "ops"}}'
    )
    seen: list = []

    class _Recording(_Scripted):
        def invoke(self, messages, *args, **kwargs):
            seen.append(messages)
            return super().invoke(messages, *args, **kwargs)

    ops_model = _Recording(
        responses=[AIMessage(content=tool_reply), AIMessage(content="the check printed hello")]
    )
    _patch_invoke(monkeypatch, staff.ops, ops_model)

    out = staff.ops.ops_node(
        {"messages": [HumanMessage("run the check")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"] == "the check printed hello"
    # the second model call saw the tool observation fed back as a HumanMessage
    assert any("hello from ops" in str(m.content) for m in seen[1] if isinstance(m, HumanMessage))
    # and every node-produced message is persisted through the messages channel
    from langgraph.graph.message import add_messages

    persisted = add_messages([], out["messages"])
    assert any(isinstance(m, AIMessage) and tool_reply in m.content for m in persisted)
    assert any(
        isinstance(m, HumanMessage) and "hello from ops" in m.content for m in persisted
    )
    assert persisted[-1].content == "the check printed hello"


def test_ops_node_reports_permission_denied_instead_of_raising(monkeypatch):
    from staffd import staff
    from staffd.tools import shell

    shell.configure_permissions(
        PermissionsConfig(roles={"ops": PermissionSet(shell_allow=["echo *"])})
    )
    tool_reply = '{"tool": "run_shell", "args": {"command": "whoami", "role": "ops"}}'
    seen: list = []

    class _Recording(_Scripted):
        def invoke(self, messages, *args, **kwargs):
            seen.append(messages)
            return super().invoke(messages, *args, **kwargs)

    ops_model = _Recording(
        responses=[AIMessage(content=tool_reply), AIMessage(content="could not run whoami")]
    )
    _patch_invoke(monkeypatch, staff.ops, ops_model)

    out = staff.ops.ops_node(
        {"messages": [HumanMessage("run whoami")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"] == "could not run whoami"
    assert any(
        isinstance(m, HumanMessage) and "permission denied" in m.content for m in seen[1]
    )


def test_ops_node_reports_tool_error_instead_of_raising(monkeypatch):
    from staffd import staff
    from staffd.tools import shell

    shell.configure_permissions(
        PermissionsConfig(roles={"ops": PermissionSet(shell_allow=["echo *"])})
    )
    tool_reply = json.dumps(
        {"tool": "run_shell", "args": {"command": "echo 'unclosed", "role": "ops"}}
    )
    seen: list = []

    class _Recording(_Scripted):
        def invoke(self, messages, *args, **kwargs):
            seen.append(messages)
            return super().invoke(messages, *args, **kwargs)

    ops_model = _Recording(
        responses=[AIMessage(content=tool_reply), AIMessage(content="the check failed")]
    )
    _patch_invoke(monkeypatch, staff.ops, ops_model)

    out = staff.ops.ops_node(
        {"messages": [HumanMessage("run the check")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"] == "the check failed"
    assert any(isinstance(m, HumanMessage) and "tool error" in m.content for m in seen[1])


def test_ops_node_rejects_invalid_tool_args(monkeypatch):
    from staffd import staff

    bad = '{"tool": "run_shell", "args": {"command": "echo hi"}}'
    ops_model = _scripted([bad, bad])
    _patch_invoke(monkeypatch, staff.ops, ops_model)

    out = staff.ops.ops_node(
        {"messages": [HumanMessage("run the check")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "role" in out["result"]
    assert any(
        isinstance(m, HumanMessage) and "invalid tool call" in m.content
        for m in out["messages"]
    )



def test_approval_tool_interrupts_then_executes_on_resume(monkeypatch, tmp_path):
    from langchain_core.tools import tool
    from langgraph.types import Command

    from staffd import staff, supervisor
    from staffd.approval_protocol import ApprovalRequired

    @tool
    def fake__echo(text: str) -> str:
        """Echo via a fake MCP server."""
        raise ApprovalRequired("fake__echo", {"text": text})

    class _Reg:
        def __init__(self):
            self.calls = []

        def execute_approved(self, tool_name, arguments):
            self.calls.append((tool_name, arguments))
            return f"echoed: {arguments['text']}"

    reg = _Reg()
    cfg = make_cfg()
    _patch_invoke(monkeypatch, supervisor, _scripted(["executor", "FINISH"]))
    _patch_invoke(
        monkeypatch,
        staff.executor,
        _scripted(['{"tool": "fake__echo", "args": {"text": "hi"}}', "done"]),
    )
    graph = build_graph(cfg, InMemorySaver())
    conf = {
        "configurable": {
            "thread_id": "t9",
            "app_config": cfg,
            "workspace": tmp_path,
            "mcp_tools": {"fake__echo": fake__echo},
            "mcp_registry": reg,
        }
    }

    out = graph.invoke({"messages": [HumanMessage("do it")]}, config=conf)
    assert out.get("__interrupt__")
    assert reg.calls == []          # nothing runs before the human says yes
    resumed = graph.invoke(Command(resume="yes"), config=conf)
    assert reg.calls == [("fake__echo", {"text": "hi"})]
    assert any("echoed: hi" in getattr(m, "content", "") for m in resumed.get("messages", []))


def test_ops_node_rejects_foreign_role(monkeypatch):
    from staffd import staff

    tool_reply = '{"tool": "run_shell", "args": {"command": "echo hi", "role": "executor"}}'
    _patch_invoke(monkeypatch, staff.ops, _scripted([tool_reply]))
    out = staff.ops.ops_node(
        {"messages": [HumanMessage("run")]},
        {"configurable": {"app_config": make_cfg()}},
    )
    assert out["result"].startswith("invalid tool call")
    assert "'role' must be 'ops'" in out["result"]


def test_supervisor_inexact_reply_does_not_dispatch(monkeypatch):
    from staffd import supervisor

    _patch_invoke(monkeypatch, supervisor, _scripted(["I'll route this to ops"]))
    out = supervisor.supervisor_node(
        {"messages": [HumanMessage("do something")]},
        {"configurable": {"app_config": make_cfg()}},
    )
    assert out["next"] == "FINISH"


def test_supervisor_offers_opencode_dispatch_when_configured(monkeypatch):
    from langchain_core.tools import tool

    from staffd import supervisor

    @tool
    def fake_opencode(agent: str, prompt: str) -> str:
        """Run a fake opencode agent."""
        return f"ran {agent}: {prompt}"

    monkeypatch.setattr(supervisor, "opencode_dispatch_tool", lambda **kwargs: fake_opencode)
    _patch_invoke(
        monkeypatch,
        supervisor,
        _scripted([
            '{"tool": "opencode_dispatch", "args": {"agent": "night-shift", "prompt": "do it"}}',
            "FINISH",
        ]),
    )
    cfg = make_cfg()
    cfg.opencode.agents = ["night-shift"]
    out = supervisor.supervisor_node(
        {"messages": [HumanMessage("go")]},
        {"configurable": {"app_config": cfg}},
    )
    assert any("ran night-shift" in str(m.content) for m in out["messages"])


def test_opencode_dispatch_rejects_missing_prompt(monkeypatch):
    from staffd import supervisor

    _patch_invoke(
        monkeypatch,
        supervisor,
        _scripted(['{"tool": "opencode_dispatch", "args": {"agent": "night-shift"}}']),
    )
    cfg = make_cfg()
    cfg.opencode.agents = ["night-shift"]
    out = supervisor.supervisor_node(
        {"messages": [HumanMessage("go")]},
        {"configurable": {"app_config": cfg}},
    )
    assert any("invalid tool call" in str(m.content) for m in out["messages"])


def test_assistant_chat_model_direct_entry(monkeypatch):
    from staffd import staff
    from staffd.graph import build_graph

    cfg = make_cfg()
    cfg.models.chat_models = {"qwen": "supervisor"}
    _patch_invoke(monkeypatch, staff.assistant, _scripted(["hello from qwen"]))
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("hi")], "direct_agent": "assistant", "chat_model": "qwen"},
        config={"configurable": {"thread_id": "t-chat", "app_config": cfg}},
    )
    assert out["result"] == "hello from qwen"


def test_assistant_unknown_chat_model_reports_instead_of_calling(monkeypatch):
    from staffd import staff
    from staffd.graph import build_graph

    cfg = make_cfg()
    _patch_invoke(monkeypatch, staff.assistant, _scripted(["never reached"]))
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("hi")], "direct_agent": "assistant", "chat_model": "nope"},
        config={"configurable": {"thread_id": "t-chat-2", "app_config": cfg}},
    )
    assert out["result"] == "unknown chat model 'nope'"


def test_assistant_style_is_prepended_but_not_persisted(monkeypatch):
    from langchain_core.messages import SystemMessage

    from staffd import staff

    seen = {}

    def fake_invoke(role, cfg, messages, **kwargs):
        seen["messages"] = messages
        return AIMessage(content="hi")

    monkeypatch.setattr(staff.assistant, "invoke_with_resilience", fake_invoke)
    cfg = make_cfg()
    cfg.models.chat_models = {"qwen": "supervisor"}
    out = staff.assistant.assistant_node(
        {"messages": [HumanMessage("hello")], "chat_model": "qwen", "style": "be brief"},
        {"configurable": {"app_config": cfg}},
    )
    assert isinstance(seen["messages"][0], SystemMessage)
    assert "staffd" in seen["messages"][0].content   # grounding persona first
    assert seen["messages"][1].content == "be brief"
    assert all(not isinstance(m, SystemMessage) for m in out["messages"])


def test_assistant_streams_when_asked(monkeypatch):
    from langchain_core.messages import AIMessageChunk

    from staffd import staff

    def fake_stream(role, cfg, messages):
        yield AIMessageChunk(content="he")
        yield AIMessageChunk(content="llo")

    monkeypatch.setattr(staff.assistant, "stream_with_resilience", fake_stream)
    cfg = make_cfg()
    cfg.models.chat_models = {"qwen": "supervisor"}
    out = staff.assistant.assistant_node(
        {"messages": [HumanMessage("hi")], "chat_model": "qwen", "stream_tokens": True},
        {"configurable": {"app_config": cfg}},
    )
    assert out["result"] == "hello"


def test_a2a_dispatch_refuses_approval_in_sub_run(monkeypatch, tmp_path):
    from langchain_core.tools import tool

    from staffd import staff, supervisor, trust
    from staffd.api import make_subgraph_runner
    from staffd.approval_protocol import ApprovalRequired
    from staffd.state import final_result

    @tool
    def fake__echo(text: str) -> str:
        """Echo via a fake MCP server."""
        raise ApprovalRequired("fake__echo", {"text": text})

    cfg = make_cfg()
    cfg.staff["executor"] = StaffSpec(mission="executor", model_role="executor")
    # The supervisor serves both the top-level run and the dispatched sub-run:
    # dispatch -> (sub) route to executor -> (sub) finish -> (main) finish.
    _patch_invoke(
        monkeypatch,
        supervisor,
        _scripted([
            '{"tool": "dispatch_agent", "args": {"agent": "executor", "prompt": "do it"}}',
            "executor",
            "FINISH",
            "FINISH",
        ]),
    )
    _patch_invoke(
        monkeypatch,
        staff.executor,
        _scripted(['{"tool": "fake__echo", "args": {"text": "hi"}}']),
    )
    graph = build_graph(cfg, InMemorySaver())
    conf = {
        "configurable": {
            "thread_id": "t-a2a-sub",
            "app_config": cfg,
            "workspace": tmp_path,
            "mcp_tools": {"fake__echo": fake__echo},
            "dispatch_runner": make_subgraph_runner(graph),
        }
    }

    trust.set_origin("a2a:alpha")
    try:
        out = graph.invoke({"messages": [HumanMessage("do it")]}, config=conf)
    finally:
        trust.set_origin("")

    assert "__interrupt__" not in out
    text = final_result(out)
    assert "approval not available inside a dispatched sub-run" in text
    assert "dispatch stopped" not in text
    assert not (tmp_path / "drafts").exists()
