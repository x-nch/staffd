import json
import logging
import secrets
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from . import compliance, trust
from .state import StaffState
from .tools.workspace import sanitize_slug

SUBAGENT_APPROVAL_REFUSED = (
    "approval not available inside a dispatched sub-run; do the action in a top-level task"
)

logger = logging.getLogger("staffd.approvals")

# Runs one approved call: (tool_name, arguments) -> output text. Built by the
# API layer; the MCP registry is only the fallback provider.
ApprovedExecutor = Callable[[str, dict], str]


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
        "slug": (
            f"mcp-{tool.replace('__', '-')}-{datetime.now():%Y%m%d-%H%M%S}"
            f"-{secrets.token_hex(3)}"
        ),
        "action": f"MCP tool {tool}",
        "target": tool.split("__")[0],
        "body": json.dumps(approval["arguments"], indent=2, sort_keys=True),
        "tool": tool,
        "arguments": approval["arguments"],
    }


def approval_node(state: StaffState, config: RunnableConfig) -> dict:
    pending = state.get("pending_approval") or {}
    if (config.get("configurable") or {}).get("ephemeral"):
        action = pending.get("action", "external action")
        message = f"approval not available in ephemeral mode: {action}"
        return {
            "pending_approval": None,
            "result": message,
            "messages": [AIMessage(message)],
        }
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
    # A cancelled job's parked approval must never run: the resume paths install
    # a cancellation check, and this is the last point before any side effect.
    trust.ensure_active()
    if str(decision).strip().lower() in {"yes", "y", "approve"}:
        # compliance scan gate: read the current draft text (may have been
        # human-edited since parking) and scan for secrets/pii/policy markers.
        if path.exists():
            text = path.read_text(encoding="utf-8", errors="replace")
        else:
            text = ""
        findings = compliance.scan_text(text)
        blocking = [f for f in findings if f.startswith(("secret:", "policy:"))]
        pii = [f for f in findings if f.startswith("pii:")]
        if blocking:
            mark_draft(path, f"blocked by compliance scan {datetime.now():%Y-%m-%d %H:%M}")
            logger.warning(
                "approval blocked by compliance scan: %s %s", pending.get("slug"), blocking
            )
            return {
                "pending_approval": None,
                "result": "blocked by compliance scan: " + "; ".join(blocking),
                "messages": [
                    AIMessage("blocked by compliance scan: " + "; ".join(blocking))
                ],
            }
        if pii and not blocking:
            logger.warning(
                "approval pii findings for draft %s: %s", pending.get("slug"), pii
            )
        # clean draft: proceed to normal execution
        mark_draft(path, f"approved {datetime.now():%Y-%m-%d %H:%M}")
        tool = pending.get("tool")
        if not tool:
            return {"pending_approval": None, "result": f"approved: {pending['action']}"}
        registry = config["configurable"].get("mcp_registry")
        executor: ApprovedExecutor | None = config["configurable"].get("approved_actions")
        if executor is None and registry is not None:
            executor = registry.execute_approved
        receipt = workspace / "state" / "approvals" / f"{sanitize_slug(pending['slug'])}.executed"
        if receipt.exists():
            # A previous resume executed this call before crashing: never run it twice.
            return {
                "pending_approval": None,
                "result": f"approved (already executed): {pending['action']}",
            }
        if executor is None:
            return {
                "pending_approval": None,
                "result": f"approved but not executed (no registry): {pending['action']}",
            }
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(
            f"{tool} {json.dumps(pending.get('arguments') or {}, sort_keys=True)}"
        )
        try:
            output = executor(tool, pending.get("arguments") or {})
        except Exception as exc:  # noqa: BLE001 - report, never crash the graph
            return {
                "pending_approval": None,
                "result": f"approved: {pending['action']} (execution failed: {exc})",
                "messages": [AIMessage(f"Tool result ({tool}): error: {exc}")],
            }
        return {
            "pending_approval": None,
            # Surface the executed tool's answer (e.g. a peer agent's reply)
            # in the job result, not only in the graph messages.
            "result": f"approved: {pending['action']}\n\n{output}",
            "messages": [AIMessage(f"Tool result ({tool}): {output}")],
        }
    # decision was not affirmative (no / reject)
    mark_draft(path, "rejected")
    return {"pending_approval": None, "result": f"rejected: {pending['action']}"}
