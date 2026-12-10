import os
from typing import Any

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import ConfigDict

from .config import ModelsConfig, Provider


class ConfigError(RuntimeError):
    pass


_ROLE_MAP = {"human": "user", "ai": "assistant", "system": "system"}


def _role(message: BaseMessage) -> str:
    return _ROLE_MAP.get(message.type, "user")


class LlmStackChatModel(BaseChatModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, protected_namespaces=())

    model_name: str
    base_url: str
    timeout: float = 300.0

    @property
    def _llm_type(self) -> str:
        return "llm-stack"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        payload = {
            "model": self.model_name,
            "messages": [{"role": _role(m), "content": m.content} for m in messages],
            "tools": False,
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(f"{self.base_url.rstrip('/')}/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        text = data.get("text") or data.get("content") or ""
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


def build_chat_model(
    role: str, cfg: ModelsConfig, *, env: dict[str, str] | None = None
) -> BaseChatModel:
    env = os.environ if env is None else env
    spec = cfg.roles[role]
    if spec.api_key_env and not env.get(spec.api_key_env):
        if not spec.fallback:
            raise ConfigError(
                f"role '{role}' needs {spec.api_key_env} and has no fallback"
            )
        return build_chat_model(spec.fallback, cfg, env=env)
    if spec.provider is Provider.llm_stack:
        return LlmStackChatModel(model_name=spec.model, base_url=spec.base_url)
    return ChatOpenAI(
        model=spec.model,
        base_url=spec.base_url,
        api_key=env[spec.api_key_env or "OPENAI_API_KEY"],
    )
