"""Purpose-built tools for the post-ideator workflow: no shell syntax in the loop."""

from datetime import datetime
from pathlib import Path

from langchain_core.tools import tool

from .workspace import write_draft

POST_DIR = Path.home() / "to-post"
MAX_DIGEST_CHARS = 12000


@tool
def read_latest_digest() -> str:
    """Return the newest digest file from ~/to-post (or an error line)."""
    files = [p for p in POST_DIR.glob("*digest*.md") if p.is_file()]
    if not files:
        return f"no digest files in {POST_DIR}"
    latest = max(files, key=lambda p: p.stat().st_mtime)
    text = latest.read_text(errors="replace")
    return f"# {latest.name}\n{text[:MAX_DIGEST_CHARS]}"


@tool
def save_ideas(content: str) -> str:
    """Write post ideas to ~/to-post/<today>-ideas.md through the write policy."""
    slug = f"{datetime.now():%Y-%m-%d}-ideas"
    return write_draft.invoke(
        {"slug": slug, "content": content, "role": "post-ideator", "kind": "to-post"}
    )
