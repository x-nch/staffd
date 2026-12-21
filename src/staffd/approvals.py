import json
from datetime import datetime
from pathlib import Path

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from .state import StaffState
from .tools.workspace import sanitize_slug


def write_pending_draft(
    workspace: Path, slug: str, action: str, target: str, body: str
) -> Path:
    workspace = Path(workspace)
    drafts = workspace / "drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    path = drafts / f"{sanitize_slug(slug)}.md"
    path.write_text(
        f"# {action}\nStatus: pending approval\nTarget: {target}\n---\n{body}\n"
    )
    return path


def mark_draft(path: Path, status: str) -> None:
    text = path.read_text()
    lines = [
        f"Status: {status}" if line.startswith("Status:") else line
        for line in text.splitlines()
    ]
    path.write_text("\n".join(lines) + "\n")


def pending_from_tool_loop(out: dict) -> dict | None:
    """Map a tool-loop approval result to a pending_approval record."""
    approval = out.get("approval")
    if not approval:
        return None
    tool = approval["tool"]
    return {
        "slug": f"mcp-{tool.replace('__', '-')}-{datetime.now():%Y%m%d-%H%M%S}",
        "action": f"MCP tool {tool}",
        "target": tool.split("__")[0],
        "body": json.dumps(approval["arguments"], indent=2, sort_keys=True),
        "tool": tool,
        "arguments": approval["arguments"],
    }


def approval_node(state: StaffState, config: RunnableConfig) -> dict:
    pending = state.get("pending_approval") or {}
    workspace = Path(config["configurable"]["workspace"])
    path = workspace / "drafts" / f"{sanitize_slug(pending['slug'])}.md"
    if path.exists():
        # On resume LangGraph re-runs this node from the top; keep any human
        # edits made to the pending draft instead of overwriting them.
        pass
    else:
        path = write_pending_draft(
            workspace, pending["slug"], pending["action"], pending["target"], pending["body"]
        )
    decision = interrupt({"draft": str(path), "action": pending["action"]})
    if str(decision).strip().lower() in {"yes", "y", "approve"}:
        mark_draft(path, f"approved {datetime.now():%Y-%m-%d %H:%M}")
        tool = pending.get("tool")
        if not tool:
            return {"pending_approval": None, "result": f"approved: {pending['action']}"}
        registry = config["configurable"].get("mcp_registry")
        receipt = workspace / "state" / "approvals" / f"{sanitize_slug(pending['slug'])}.executed"
        if receipt.exists():
            # A previous resume executed this call before crashing: never run it twice.
            return {
                "pending_approval": None,
                "result": f"approved (already executed): {pending['action']}",
            }
        if registry is None:
            return {
                "pending_approval": None,
                "result": f"approved but not executed (no registry): {pending['action']}",
            }
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(
            f"{tool} {json.dumps(pending.get('arguments') or {}, sort_keys=True)}"
        )
        try:
            output = registry.execute_approved(tool, pending.get("arguments") or {})
        except Exception as exc:  # noqa: BLE001 - report, never crash the graph
            return {
                "pending_approval": None,
                "result": f"approved: {pending['action']} (execution failed: {exc})",
                "messages": [AIMessage(f"Tool result ({tool}): error: {exc}")],
            }
        return {
            "pending_approval": None,
            "result": f"approved: {pending['action']}",
            "messages": [AIMessage(f"Tool result ({tool}): {output}")],
        }
    mark_draft(path, "rejected")
    return {"pending_approval": None, "result": f"rejected: {pending['action']}"}
