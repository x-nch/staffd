from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
from ..models import build_chat_model, invoke_with_resilience
from ..state import StaffState
from ..tools import rag_query, web_search
from .tool_loop import run_tool_loop

PROMPT = (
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
    model = build_chat_model("researcher", cfg.models)

    def invoke(messages):
        return invoke_with_resilience("researcher", cfg.models, messages, model=model)

    tools = {"web_search": web_search, "rag_query": rag_query}
    return run_tool_loop(invoke, PROMPT, state.get("messages", []), tools, _validate)
