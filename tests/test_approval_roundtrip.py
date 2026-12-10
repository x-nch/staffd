from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, StateGraph
from langgraph.types import Command

from staffd.approvals import approval_node
from staffd.state import StaffState


def test_interrupt_then_resume(tmp_path):
    g = StateGraph(StaffState)
    g.add_node("approval", approval_node)
    g.add_edge(START, "approval")
    app = g.compile(checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "a1", "workspace": tmp_path}}
    out = app.invoke(
        {
            "pending_approval": {
                "slug": "reply-1",
                "action": "Email reply",
                "target": "boss@co",
                "body": "Hi",
            }
        },
        config=cfg,
    )
    assert out.get("__interrupt__")
    draft = tmp_path / "drafts/reply-1.md"
    assert "Status: pending approval" in draft.read_text()
    resumed = app.invoke(Command(resume="yes"), config=cfg)
    assert resumed["pending_approval"] is None
    assert "Status: sent" in draft.read_text()
