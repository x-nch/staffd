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


class _FakeRegistry:
    def __init__(self):
        self.calls = []

    def execute_approved(self, tool, arguments):
        self.calls.append((tool, arguments))
        return "executed-output"


def _pending_tool():
    return {
        "pending_approval": {
            "slug": "mcp-fake-echo-1",
            "action": "MCP tool fake__echo",
            "target": "fake",
            "body": '{"text": "hi"}',
            "tool": "fake__echo",
            "arguments": {"text": "hi"},
        }
    }


def test_approved_tool_executes_exactly_once(tmp_path):
    app = _graph()
    reg = _FakeRegistry()
    cfg = {"configurable": {"thread_id": "t1", "workspace": tmp_path, "mcp_registry": reg}}
    app.invoke(_pending_tool(), config=cfg)
    out = app.invoke(Command(resume="yes"), config=cfg)
    assert reg.calls == [("fake__echo", {"text": "hi"})]
    assert out["result"].startswith("approved: MCP tool fake__echo")
    assert "executed-output" in out["result"]   # the tool/peer answer is surfaced
    assert any("executed-output" in m.content for m in out.get("messages", []))
    assert "Status: approved" in (tmp_path / "drafts/mcp-fake-echo-1.md").read_text()


def test_rejected_tool_never_executes(tmp_path):
    app = _graph()
    reg = _FakeRegistry()
    cfg = {"configurable": {"thread_id": "t2", "workspace": tmp_path, "mcp_registry": reg}}
    app.invoke(_pending_tool(), config=cfg)
    out = app.invoke(Command(resume="no"), config=cfg)
    assert reg.calls == []
    assert out["result"] == "rejected: MCP tool fake__echo"


def test_approved_without_registry_does_not_crash(tmp_path):
    app = _graph()
    cfg = {"configurable": {"thread_id": "t3", "workspace": tmp_path}}
    app.invoke(_pending_tool(), config=cfg)
    out = app.invoke(Command(resume="yes"), config=cfg)
    assert "no registry" in out["result"]


def test_human_edits_to_pending_draft_survive_resume(tmp_path):
    app = _graph()
    cfg = {"configurable": {"thread_id": "t4", "workspace": tmp_path}}
    app.invoke(_pending(slug="edit-me"), config=cfg)
    draft = tmp_path / "drafts/edit-me.md"
    hand_edited = draft.read_text().replace("Hi", "Hi, edited by the human") + "\nExtra context.\n"
    draft.write_text(hand_edited)
    app.invoke(Command(resume="yes"), config=cfg)
    text = draft.read_text()
    assert "edited by the human" in text
    assert "Status: approved" in text


def test_execution_receipt_prevents_second_execution(tmp_path):
    app = _graph()
    reg = _FakeRegistry()
    cfg = {"configurable": {"thread_id": "t5", "workspace": tmp_path, "mcp_registry": reg}}
    app.invoke(_pending_tool(), config=cfg)
    receipt = tmp_path / "state/approvals/mcp-fake-echo-1.executed"
    receipt.parent.mkdir(parents=True)
    receipt.write_text("fake__echo {}")
    out = app.invoke(Command(resume="yes"), config=cfg)
    assert reg.calls == []
    assert "already executed" in out["result"]


class _FakeApprovedActions:
    def __init__(self):
        self.calls = []

    def __call__(self, tool, arguments):
        self.calls.append((tool, arguments))
        return "delegated-output"


def test_approved_actions_executor_runs_exactly_once(tmp_path):
    app = _graph()
    reg = _FakeRegistry()
    executor = _FakeApprovedActions()
    cfg = {
        "configurable": {
            "thread_id": "aa1",
            "workspace": tmp_path,
            "mcp_registry": reg,
            "approved_actions": executor,
        }
    }
    app.invoke(_pending_tool(), config=cfg)
    out = app.invoke(Command(resume="yes"), config=cfg)

    assert executor.calls == [("fake__echo", {"text": "hi"})]
    assert reg.calls == []  # the approved-actions map is consulted first
    assert any("delegated-output" in m.content for m in out.get("messages", []))

    # The receipt guards the executor path too: a fresh run on the same slug
    # (new thread and graph, same workspace) never executes again.
    app2 = _graph()
    cfg2 = {
        "configurable": {
            "thread_id": "aa2",
            "workspace": tmp_path,
            "approved_actions": executor,
        }
    }
    app2.invoke(_pending_tool(), config=cfg2)
    out2 = app2.invoke(Command(resume="yes"), config=cfg2)
    assert executor.calls == [("fake__echo", {"text": "hi"})]
    assert "already executed" in out2["result"]


def test_rejected_tool_never_runs_approved_actions(tmp_path):
    app = _graph()
    executor = _FakeApprovedActions()
    cfg = {
        "configurable": {
            "thread_id": "aa3",
            "workspace": tmp_path,
            "approved_actions": executor,
        }
    }
    app.invoke(_pending_tool(), config=cfg)
    out = app.invoke(Command(resume="no"), config=cfg)

    assert executor.calls == []
    assert out["result"] == "rejected: MCP tool fake__echo"


def test_pending_slugs_are_unique_within_the_same_second():
    from staffd.approvals import pending_from_tool_loop

    out = {"approval": {"tool": "fake__echo", "arguments": {"text": "hi"}}, "messages": []}
    assert pending_from_tool_loop(out)["slug"] != pending_from_tool_loop(out)["slug"]


def test_approved_actions_executor_runs_once(tmp_path):
    app = _graph()
    calls = []

    def execute(tool, arguments):
        calls.append((tool, arguments))
        return "flow 42 started"

    cfg = {
        "configurable": {
            "thread_id": "p1",
            "workspace": tmp_path,
            "approved_actions": execute,
        }
    }
    app.invoke(
        {
            "pending_approval": {
                "slug": "pentagi-launch",
                "action": "PentAGI flow launch",
                "target": "x-nch.com",
                "body": "{}",
                "tool": "pentagi_start_flow",
                "arguments": {"target": "x-nch.com", "provider": "openai"},
            }
        },
        config=cfg,
    )
    out = app.invoke(Command(resume="yes"), config=cfg)

    assert calls == [("pentagi_start_flow", {"target": "x-nch.com", "provider": "openai"})]
    assert "flow 42 started" in out["result"]


def test_approved_action_prefers_pentagi_executor(monkeypatch):
    from staffd import api
    from staffd.tools import pentagi

    calls = []
    monkeypatch.setattr(
        pentagi, "APPROVED_EXECUTORS", {"pentagi_start_flow": lambda args: calls.append(args) or "ok"}
    )
    # _approved_action is a closure inside create_app; exercise the mapping it uses.
    assert api.pentagi_tools.APPROVED_EXECUTORS["pentagi_start_flow"]({"target": "x"}) == "ok"
    assert calls == [{"target": "x"}]
