import logging
import os
import time
from typing import Any

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import ConfigDict

from .config import ModelsConfig, Provider

logger = logging.getLogger("staffd.models")

RETRY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 0.2


class ConfigError(RuntimeError):
    pass


class ModelUnavailable(RuntimeError):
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


def _invoke_with_retry(
    model: Any, messages: list[BaseMessage], *, attempts: int = RETRY_ATTEMPTS
) -> BaseMessage:
    with_retry = getattr(model, "with_retry", None)
    if callable(with_retry):
        return with_retry(stop_after_attempt=attempts).invoke(messages)
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return model.invoke(messages)
        except Exception as exc:
            last = exc
            if attempt + 1 < attempts:
                time.sleep(RETRY_BACKOFF_SECONDS * 2**attempt)
    assert last is not None
    raise last


def _fallback_role(role: str, cfg: ModelsConfig) -> str | None:
    spec = cfg.roles[role]
    fallback = spec.fallback
    if not fallback or fallback == role or fallback not in cfg.roles:
        return None
    fspec = cfg.roles[fallback]
    if (fspec.provider, fspec.model, fspec.base_url) == (
        spec.provider,
        spec.model,
        spec.base_url,
    ):
        return None
    return fallback


def invoke_with_resilience(
    role: str,
    cfg: ModelsConfig,
    messages: list[BaseMessage],
    *,
    model: Any = None,
    env: dict[str, str] | None = None,
) -> BaseMessage:
    env = os.environ if env is None else env
    primary = model if model is not None else build_chat_model(role, cfg, env=env)
    try:
        return _invoke_with_retry(primary, messages)
    except Exception as exc:
        fallback = _fallback_role(role, cfg)
        if fallback is None:
            raise ModelUnavailable(f"model backend unavailable for role {role!r}") from exc
        logger.warning(
            "model_fallback",
            extra={"role": role, "fallback": fallback, "error": str(exc)},
        )
        try:
            return _invoke_with_retry(build_chat_model(fallback, cfg, env=env), messages)
        except Exception as fallback_exc:
            raise ModelUnavailable(
                f"model backends unavailable for role {role!r}"
            ) from fallback_exc
