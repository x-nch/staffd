"""Direct chat assistant: one plain LLM turn with a named local model.

The chat picker maps a display name (qwen, ornith) to a model role through
``models.chat_models`` in models.yaml. This node answers with that role and
ends the graph - no supervisor routing, no tools.

An optional ``style`` in state (e.g. a voice-mode instruction) is prepended as
a system message for this model call only; it is never persisted to the thread.
"""

from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
from ..models import invoke_with_resilience, stream_with_resilience
from ..state import StaffState


def assistant_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    name = state.get("chat_model") or ""
    role = cfg.models.chat_models.get(name)
    if role is None or role not in cfg.models.roles:
        text = f"unknown chat model {name!r}"
        return {"result": text, "messages": [AIMessage(text)]}
    messages = state.get("messages", [])
    style = state.get("style")
    if style:
        messages = [SystemMessage(style), *messages]
    if state.get("stream_tokens"):
        combined = None
        for chunk in stream_with_resilience(role, cfg.models, messages):
            combined = chunk if combined is None else combined + chunk
        reply = combined or AIMessage(content="")
    else:
        reply = invoke_with_resilience(role, cfg.models, messages)
    text = reply.content if isinstance(reply.content, str) else str(reply.content)
    return {"result": text, "messages": [reply]}
