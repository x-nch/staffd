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
    assert out["approval"] == {"tool": "pentagi_start_flow", "arguments": {"target": "x-nch.com"}}
    assert out["result"] == "approval required for pentagi_start_flow"


def test_recon_roster_and_graph():
    from staffd.graph import build_graph
    from staffd.supervisor import ROSTER
    from tests.test_graph_routing import make_cfg

    assert "recon" in ROSTER
    graph = build_graph(make_cfg(), InMemorySaver())
    assert "recon" in graph.get_graph().nodes
