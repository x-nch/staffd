"""Recon staff node: drives the PentAGI toolset and surfaces approvals."""

from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from staffd.approval_protocol import ApprovalRequired
from staffd.staff import recon


@tool
def pentagi_list_flows(limit: int = 20) -> str:
    """List flows."""
    return "#1 running demo"


@tool
def pentagi_start_flow(target: str) -> str:
    """Start a flow."""
    raise ApprovalRequired("pentagi_start_flow", {"target": target})


@tool
def pentagi_stop_flow(flow_id: int) -> str:
    """Stop a flow."""
    raise ApprovalRequired("pentagi_stop_flow", {"flow_id": flow_id})


def _cfg(toolset_tools: dict, responses: list[AIMessage], monkeypatch) -> dict:
    replies = iter(responses)
    monkeypatch.setattr(
        recon,
        "invoke_with_resilience",
        lambda role, models, messages: next(replies),
    )
    return {
        "configurable": {
            "app_config": SimpleNamespace(models=None),
            "toolset_tools": {"recon": toolset_tools},
        }
    }


def test_recon_runs_readonly_toolset_tool(monkeypatch):
    cfg = _cfg(
        {"pentagi_list_flows": pentagi_list_flows},
        [
            AIMessage(content='{"tool": "pentagi_list_flows", "args": {"limit": 5}}'),
            AIMessage(content="one flow is running"),
        ],
        monkeypatch,
    )
    out = recon.recon_node({"messages": [HumanMessage("what flows are running?")]}, cfg)
    assert out["result"] == "one flow is running"
    assert any("#1 running demo" in str(m.content) for m in out["messages"])


def test_recon_surfaces_approval(monkeypatch):
    cfg = _cfg(
        {"pentagi_start_flow": pentagi_start_flow},
        [AIMessage(content='{"tool": "pentagi_start_flow", "args": {"target": "x-nch.com"}}')],
        monkeypatch,
    )
    out = recon.recon_node({"messages": [HumanMessage("start recon on x-nch.com")]}, cfg)
    # 'approval' is not a StaffState channel: the node must publish pending_approval.
    assert "approval" not in out
    pending = out["pending_approval"]
    assert pending["tool"] == "pentagi_start_flow"
    assert pending["arguments"] == {"target": "x-nch.com"}
    assert pending["action"] == "PentAGI flow launch on x-nch.com"
    assert pending["target"] == "x-nch.com"
    assert out["result"] == "approval required for pentagi_start_flow"


def test_recon_labels_stop_approval(monkeypatch):
    cfg = _cfg(
        {"pentagi_stop_flow": pentagi_stop_flow},
        [AIMessage(content='{"tool": "pentagi_stop_flow", "args": {"flow_id": 42}}')],
        monkeypatch,
    )
    out = recon.recon_node({"messages": [HumanMessage("stop flow 42")]}, cfg)
    pending = out["pending_approval"]
    assert pending["action"] == "PentAGI flow stop #42"
    assert pending["target"] == "flow #42"


def test_recon_approval_parks_the_graph(monkeypatch, tmp_path):
    """Regression: the approval must survive the node boundary into StaffState.

    recon_node used to return run_tool_loop's dict verbatim; 'approval' is not
    a StaffState channel, so LangGraph dropped it, pending_approval stayed
    unset and the run never parked on the approval interrupt.
    """
    from staffd.graph import build_graph
    from tests.test_graph_routing import make_cfg

    monkeypatch.setattr(
        recon,
        "invoke_with_resilience",
        lambda role, models, messages: AIMessage(
            content='{"tool": "pentagi_start_flow", "args": {"target": "x-nch.com"}}'
        ),
    )
    cfg = make_cfg()
    graph = build_graph(cfg, InMemorySaver())
    conf = {
        "configurable": {
            "thread_id": "t-recon-approval",
            "app_config": cfg,
            "workspace": tmp_path,
            "toolset_tools": {"recon": {"pentagi_start_flow": pentagi_start_flow}},
        }
    }

    out = graph.invoke(
        {"messages": [HumanMessage("launch recon on x-nch.com")], "direct_agent": "recon"},
        config=conf,
    )

    assert out.get("__interrupt__")
    pending = out.get("pending_approval") or {}
    assert pending.get("tool") == "pentagi_start_flow"
    assert pending.get("arguments") == {"target": "x-nch.com"}
    drafts = list((tmp_path / "drafts").glob("*.md"))
    assert len(drafts) == 1
    header = drafts[0].read_text()
    assert header.startswith("# PentAGI flow launch on x-nch.com")
    assert "Target: x-nch.com" in header


def test_recon_roster_and_graph():
    from staffd.graph import build_graph
    from staffd.supervisor import ROSTER
    from tests.test_graph_routing import make_cfg

    assert "recon" in ROSTER
    graph = build_graph(make_cfg(), InMemorySaver())
    assert "recon" in graph.get_graph().nodes
