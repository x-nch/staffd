from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, StateGraph
from langgraph.types import Command
import pytest

from staffd.approvals import approval_node
from staffd.permissions import PermissionDenied
from staffd.state import StaffState


def _graph():
    g = StateGraph(StaffState)
    g.add_node("approval", approval_node)
    g.add_edge(START, "approval")
    return g.compile(checkpointer=InMemorySaver())


def _pending(slug: str = "reply-1") -> dict:
    return {
        "pending_approval": {
            "slug": slug,
            "action": "Email reply",
            "target": "boss@co",
            "body": "Hi",
        }
    }


def test_interrupt_then_resume(tmp_path):
    app = _graph()
    cfg = {"configurable": {"thread_id": "a1", "workspace": str(tmp_path)}}
    out = app.invoke(_pending(), config=cfg)
    assert out.get("__interrupt__")
    draft = tmp_path / "drafts/reply-1.md"
    assert "Status: pending approval" in draft.read_text()
    resumed = app.invoke(Command(resume="yes"), config=cfg)
    assert resumed["pending_approval"] is None
    assert "Status: approved" in draft.read_text()


def test_rejection_marks_draft_rejected(tmp_path):
    app = _graph()
    cfg = {"configurable": {"thread_id": "a2", "workspace": tmp_path}}
    app.invoke(_pending(), config=cfg)
    draft = tmp_path / "drafts/reply-1.md"

    resumed = app.invoke(Command(resume="no"), config=cfg)

    assert resumed["pending_approval"] is None
    assert resumed["result"] == "rejected: Email reply"
    assert "Status: rejected" in draft.read_text()


def test_unsafe_slug_is_rejected_before_interrupt(tmp_path):
    app = _graph()
    cfg = {"configurable": {"thread_id": "a3", "workspace": tmp_path}}

    with pytest.raises(PermissionDenied):
        app.invoke(_pending(slug="../escape"), config=cfg)

    assert not (tmp_path / "escape.md").exists()
    assert not (tmp_path.parent / "escape.md").exists()
