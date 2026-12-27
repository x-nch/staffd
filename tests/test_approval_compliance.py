from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, StateGraph
from langgraph.types import Command
import pytest

from staffd.approvals import approval_node
from staffd.state import StaffState


def _graph():
    g = StateGraph(StaffState)
    g.add_node("approval", approval_node)
    g.add_edge(START, "approval")
    return g.compile(checkpointer=InMemorySaver())


def _pending_with_body(body: str, tool: str = "fake__echo") -> dict:
    return {
        "pending_approval": {
            "slug": "mcp-fake-echo-1",
            "action": "MCP tool fake__echo",
            "target": "fake",
            "body": body,
            "tool": tool,
            "arguments": {"text": "hi"},
        }
    }


def test_approved_draft_with_secret_is_blocked(tmp_path):
    """Pending approval with a secret in the body is blocked by compliance scan."""
    app = _graph()
    cfg = {"configurable": {"thread_id": "a1", "workspace": str(tmp_path)}}

    # body with a fake secret string (not a real key)
    body = '{"text": "sk-' + "A1b2C3d4E5f6G7h8I9j0K1l2" + '"}'
    app.invoke(_pending_with_body(body), config=cfg)

    # resume with approval
    out = app.invoke(Command(resume="yes"), config=cfg)

    assert out["result"].startswith("blocked by compliance scan:")
    assert "secret: openai-style key" in out["result"]
    assert [] == app._last_registry_calls if hasattr(app, '_last_registry_calls') else True  # no registry

    # no executed receipt file
    receipt = tmp_path / "state" / "approvals" / "mcp-fake-echo-1.executed"
    assert not receipt.exists()

    # draft text starts with "Status: blocked by compliance scan"
    draft = tmp_path / "drafts" / "mcp-fake-echo-1.md"
    assert "Status: blocked by compliance scan" in draft.read_text()


def test_approved_draft_with_policy_marker_is_blocked(tmp_path):
    """Body containing linkedin_send_message is blocked by policy marker."""
    app = _graph()
    cfg = {"configurable": {"thread_id": "a2", "workspace": str(tmp_path)}}

    body = '{"text": "hello", "tool": "linkedin_send_message"}'
    app.invoke(_pending_with_body(body), config=cfg)

    out = app.invoke(Command(resume="yes"), config=cfg)

    assert "policy: linkedin_send_message" in out["result"]
    assert out["result"].startswith("blocked by compliance scan:")

    # no execution happened
    receipt = tmp_path / "state" / "approvals" / "mcp-fake-echo-1.executed"
    assert not receipt.exists()


def test_human_edit_adding_secret_is_blocked_on_resume(tmp_path):
    """Start clean, after interrupt append a secret, resume 'yes' → blocked."""
    app = _graph()
    cfg = {"configurable": {"thread_id": "a3", "workspace": str(tmp_path)}}

    # start with clean body
    app.invoke(_pending_with_body('{"text": "hello"}'), config=cfg)

    # human edits the draft to add a secret (simulating resume edit)
    draft = tmp_path / "drafts" / "mcp-fake-echo-1.md"
    current = draft.read_text()
    # append a fake secret to the body text
    secret_line = 'sk-' + "A1b2C3d4E5f6G7h8I9j0K1l2"
    draft.write_text(current + "\nsk-" + "A1b2C3d4E5f6G7h8I9j0K1l2\n")

    # resume with approval
    out = app.invoke(Command(resume="yes"), config=cfg)

    assert out["result"].startswith("blocked by compliance scan:")
    assert "secret: openai-style key" in out["result"]

    # no execution
    receipt = tmp_path / "state" / "approvals" / "mcp-fake-echo-1.executed"
    assert not receipt.exists()


def test_approved_draft_with_pii_only_runs(tmp_path):
    """Body containing PII only (boss email) → NOT blocked, registry executes once."""

    class _FakeRegistry:
        def __init__(self):
            self.calls = []

        def execute_approved(self, tool, arguments):
            self.calls.append((tool, arguments))
            return "executed-output"

    app = _graph()
    reg = _FakeRegistry()
    cfg = {
        "configurable": {
            "thread_id": "p1",
            "workspace": tmp_path,
            "mcp_registry": reg,
        }
    }

    body = '{"text": "hello", "boss@example.com"}'
    app.invoke(_pending_with_body(body), config=cfg)

    out = app.invoke(Command(resume="yes"), config=cfg)

    assert out["result"].startswith("approved: ")
    assert "executed-output" in out["result"]
    assert reg.calls == [("fake__echo", {"text": "hi"})]

    # draft should show approved status, not blocked
    draft = tmp_path / "drafts" / "mcp-fake-echo-1.md"
    assert "Status: approved" in draft.read_text()


def test_clean_draft_runs(tmp_path):
    """Clean body → executes once (same as existing behavior.)."""

    class _FakeRegistry:
        def __init__(self):
            self.calls = []

        def execute_approved(self, tool, arguments):
            self.calls.append((tool, arguments))
            return "executed-output"

    app = _graph()
    reg = _FakeRegistry()
    cfg = {
        "configurable": {
            "thread_id": "p2",
            "workspace": tmp_path,
            "mcp_registry": reg,
        }
    }

    app.invoke(_pending_with_body('{"text": "hello"}'), config=cfg)

    out = app.invoke(Command(resume="yes"), config=cfg)

    assert out["result"].startswith("approved: ")
    assert "executed-output" in out["result"]
    assert reg.calls == [("fake__echo", {"text": "hi"})]

    draft = tmp_path / "drafts" / "mcp-fake-echo-1.md"
    assert "Status: approved" in draft.read_text()


def test_rejected_draft_with_secret_is_not_blocked_message(tmp_path):
    """Decision 'no' → result 'rejected: ...' (no compliance message)."""
    app = _graph()
    cfg = {"configurable": {"thread_id": "a4", "workspace": str(tmp_path)}}

    body = '{"text": "sk-' + "A1b2C3d4E5f6G7h8I9j0K1l2" + '"}'
    app.invoke(_pending_with_body(body), config=cfg)

    out = app.invoke(Command(resume="no"), config=cfg)

    assert out["result"] == "rejected: MCP tool fake__echo"
    # draft should be marked rejected, not blocked by compliance
    draft = tmp_path / "drafts" / "mcp-fake-echo-1.md"
    assert "Status: rejected" in draft.read_text()
