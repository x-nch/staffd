import logging

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import rag_query, web_search
from .. import trust
from ..approvals import SUBAGENT_APPROVAL_REFUSED, pending_from_tool_loop
from .tool_loop import run_tool_loop

logger = logging.getLogger(__name__)

PROMPT = (
    "Use exactly the tool names listed below. Never invent tool names. "
    "You are the researcher staff member. You can search the web with web_search and the "
    "local knowledge base with rag_query. To use a tool, reply with ONLY a JSON object of "
    'the form {"tool": "web_search", "args": {"query": "<query>"}} or '
    '{"tool": "rag_query", "args": {"text": "<query>", "k": 8}}. '
    "Otherwise reply with plain prose as your final answer, citing every source by URL or "
    "citation path from the tool results."
)


def _validate(name: str, args: dict) -> str | None:
    if name == "web_search":
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return "missing or non-string 'query'"
        return None
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        return "missing or non-string 'text'"
    k = args.get("k", 8)
    if not isinstance(k, int) or isinstance(k, bool) or k < 1:
        return "'k' must be a positive integer"
    return None


def researcher_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    mcp_tools: dict[str, BaseTool] = config["configurable"].get("mcp_tools") or {}
    configured: dict[str, BaseTool] = (
        config["configurable"].get("toolset_tools", {}).get("researcher", {})
    )
    tools: dict[str, BaseTool] = {
        "web_search": web_search,
        "rag_query": rag_query,
        **mcp_tools,
    }
    toolset_tools: dict[str, BaseTool] = {}
    for name, tool in configured.items():
        if name in tools:
            # Shadowing an existing tool would also skip its role check in _validate.
            logger.warning("toolset tool %r shadows an existing tool; skipping", name)
            continue
        toolset_tools[name] = tool
    tools = {**tools, **toolset_tools}

    def invoke(messages):
        return invoke_with_resilience("researcher", cfg.models, messages)

    def validate(name: str, args: dict) -> str | None:
        if name in mcp_tools or name in toolset_tools:
            return None  # these validate args against their own input schema
        return _validate(name, args)

    prompt = PROMPT
    if mcp_tools:
        prompt += " You can also call these MCP tools the same JSON way: " + "; ".join(
            f"{name} - {tool.description}" for name, tool in mcp_tools.items()
        )
    if toolset_tools:
        prompt += " You can also call these toolset tools the same JSON way: " + "; ".join(
            f"{name} - {tool.description}" for name, tool in toolset_tools.items()
        )
    out = run_tool_loop(invoke, prompt, state.get("messages", []), tools, validate)
    pending = pending_from_tool_loop(out)
    out.pop("approval", None)
    if pending and trust.is_a2a() and trust.in_subagent():
        return {**out, "result": SUBAGENT_APPROVAL_REFUSED}
    return {**out, "pending_approval": pending} if pending else out
