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

# The bare model has no idea what it is part of; this grounds it without
# overclaiming what a plain assistant turn can do (no tools here).
PERSONA = (
    "You are staffd's assistant, a local model served by the staffd console on "
    "a Mac in the xnch fleet. staffd runs a staff of agents (supervisor, ops, "
    "researcher, drafter, executor, reviewer, post-ideator), allow-listed "
    "opencode agents, and local chat models qwen and ornith. It also runs an "
    "always-on voice loop that uses VAD (voice activity detection) to find "
    "utterances, whisper for STT and kokoro for TTS. You chat directly and have "
    "no tools; for work that needs tools the operator sends it to the staff via "
    "the supervisor. When asked whether something in that system is 'yours' or "
    "working, reason about the system concretely instead of claiming to be a "
    "generic text AI. Do not use emojis. Answer briefly."
)


def assistant_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    name = state.get("chat_model") or ""
    role = cfg.models.chat_models.get(name)
    if role is None or role not in cfg.models.roles:
        text = f"unknown chat model {name!r}"
        return {"result": text, "messages": [AIMessage(text)]}
    messages = state.get("messages", [])
    style = state.get("style")
    messages = [SystemMessage(PERSONA), *([SystemMessage(style)] if style else []), *messages]
    if state.get("stream_tokens"):
        combined = None
        for chunk in stream_with_resilience(role, cfg.models, messages):
            combined = chunk if combined is None else combined + chunk
        reply = combined or AIMessage(content="")
    else:
        reply = invoke_with_resilience(role, cfg.models, messages)
    text = reply.content if isinstance(reply.content, str) else str(reply.content)
    return {"result": text, "messages": [reply]}
