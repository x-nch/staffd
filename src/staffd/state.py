from typing import Annotated, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class StaffState(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], add_messages]
    next: str
    task: str
    result: str
    pending_approval: dict | None
    dispatch_depth: int
    direct_agent: str
    chat_model: str
    style: str | None
    stream_tokens: bool
    eng_attempts: int
    qa_status: str
    secops_status: str
    brand_status: str
    growth_attempts: int
    compliance_status: str
    revenue_attempts: int
    cs_status: str


def final_result(out: dict) -> str:
    """Best user-facing result of a graph run.

    Prefers the explicit ``result`` field; otherwise falls back to the last
    message that is not just a routing token, so a dispatched sub-agent's
    output is never lost behind a bare FINISH.
    """
    if out.get("result"):
        return str(out["result"])
    for message in reversed(out.get("messages") or []):
        content = message.content
        text = content if isinstance(content, str) else str(content)
        if text.strip() and text.strip().lower() not in {"finish", "done"}:
            return text
    return ""
