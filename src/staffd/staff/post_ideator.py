"""Dedicated post-ideator staff: digest -> 3 post ideas written to ~/to-post.

One node owns the whole workflow so it never depends on supervisor routing,
dispatch depth, or multi-hop reliability.
"""

from langchain_core.runnables import RunnableConfig

from .. import trust
from ..approvals import SUBAGENT_APPROVAL_REFUSED, pending_from_tool_loop
from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools.post_ideas import read_latest_digest, save_ideas
from .tool_loop import merge_toolset_tools, run_tool_loop

ROLE = "post-ideator"

PROMPT = (
    "You are the post-ideator staff member. Two tools only: read_latest_digest and save_ideas. "
    "Step 1: call read_latest_digest: {\"tool\": \"read_latest_digest\", \"args\": {}}. "
    "Step 2: read the digest, then write three short post ideas in markdown and call "
    "save_ideas: {\"tool\": \"save_ideas\", \"args\": {\"content\": \"<markdown>\"}}. "
    "Step 3: reply with one line naming the saved file. Never post anything."
)


def _validate(name: str, args: dict) -> str | None:
    if name == "read_latest_digest":
        return None
    content = args.get("content")
    if not isinstance(content, str) or not content.strip():
        return "missing or non-string 'content'"
    return None



def post_ideator_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    configured = config["configurable"].get("toolset_tools", {}).get(ROLE, {})
    tools, extra = merge_toolset_tools(
        {"read_latest_digest": read_latest_digest, "save_ideas": save_ideas}, configured
    )

    def invoke(messages):
        return invoke_with_resilience(ROLE, cfg.models, messages)

    def validate(name: str, args: dict) -> str | None:
        if name in extra:
            return None
        return _validate(name, args)

    out = run_tool_loop(invoke, PROMPT, state.get("messages", []), tools, validate)
    pending = pending_from_tool_loop(out)
    out.pop("approval", None)
    if pending and trust.is_a2a() and trust.in_subagent():
        return {**out, "result": SUBAGENT_APPROVAL_REFUSED}
    return out
