from datetime import datetime
from pathlib import Path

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


def approval_node(state: StaffState, config: RunnableConfig) -> dict:
    pending = state.get("pending_approval") or {}
    workspace = Path(config["configurable"]["workspace"])
    path = write_pending_draft(
        workspace, pending["slug"], pending["action"], pending["target"], pending["body"]
    )
    decision = interrupt({"draft": str(path), "action": pending["action"]})
    if str(decision).strip().lower() in {"yes", "y", "approve"}:
        mark_draft(path, f"approved {datetime.now():%Y-%m-%d %H:%M}")
        return {"pending_approval": None, "result": f"approved: {pending['action']}"}
    mark_draft(path, "rejected")
    return {"pending_approval": None, "result": f"rejected: {pending['action']}"}
