import json
import logging
import os
import time
from datetime import datetime, timezone
from collections.abc import Iterator
from typing import Any

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import ConfigDict

from . import metrics, spend, traces
from .config import ModelSpec, ModelsConfig, Provider, fallback_names
from .routing import CircuitBreaker, ModelRouter

logger = logging.getLogger("staffd.models")

CLOUD_REQUEST_TIMEOUT_S = 180.0
CLOUD_MAX_RETRIES = 0

RETRY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 0.2


class ConfigError(RuntimeError):
    pass


class ModelUnavailable(RuntimeError):
    pass


class PromptTooLarge(ModelUnavailable):
    """The prompt exceeds every eligible endpoint's budget."""


_ROLE_MAP = {"human": "user", "ai": "assistant", "system": "system"}


def _role(message: BaseMessage) -> str:
    return _ROLE_MAP.get(message.type, "user")


def _normalize(messages: list[BaseMessage]) -> list[dict[str, str]]:
    """Collapse consecutive same-role messages; some chat templates (ornith)
    reject two assistant messages in a row."""
    out: list[dict[str, str]] = []
    for m in messages:
        role = _role(m)
        content = m.content if isinstance(m.content, str) else str(m.content)
        if out and out[-1]["role"] == role and role != "system":
            out[-1]["content"] += "\n" + content
        else:
            out.append({"role": role, "content": content})
    return out


def _trace_messages(messages: list[BaseMessage]) -> list[dict[str, str]]:
    return [
        {
            "role": _role(m),
            "content": m.content if isinstance(m.content, str) else str(m.content),
        }
        for m in messages
    ]


def _trace_usage(reply: BaseMessage) -> dict[str, int | None]:
    usage = getattr(reply, "usage_metadata", None) or {}
    return {
        "prompt_tokens": usage.get("input_tokens"),
        "completion_tokens": usage.get("output_tokens"),
    }


class LlmStackChatModel(BaseChatModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, protected_namespaces=())

    model_name: str
    base_url: str
    timeout: float = 300.0
    # Hard ceiling on reply length per call. The backend runs with n_predict=-1
    # (unbounded) and no configured stop tokens for ornith, so without this a
    # runaway generation eats the whole per-slot context (16k) and the request
    # 500s. A staff reply (prose or one tool-call JSON) never needs more.
    max_tokens: int = 1024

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
            "messages": _normalize(messages),
            "max_tokens": self.max_tokens,
        }
        if stop:
            payload["stop"] = stop
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(f"{self.base_url.rstrip('/')}/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        text = data.get("text") or data.get("content") or ""
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        """Stream token deltas from llm-stack (OpenAI-style SSE passthrough)."""
        payload = {
            "model": self.model_name,
            "messages": _normalize(messages),
            "max_tokens": self.max_tokens,
            "stream": True,
        }
        if stop:
            payload["stop"] = stop
        with httpx.Client(timeout=self.timeout) as client:
            with client.stream(
                "POST", f"{self.base_url.rstrip('/')}/chat", json=payload
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    try:
                        delta = json.loads(data)["choices"][0].get("delta") or {}
                    except (ValueError, KeyError, IndexError):
                        continue
                    text = delta.get("content") or ""
                    if not text:
                        continue
                    chunk = ChatGenerationChunk(message=AIMessageChunk(content=text))
                    if run_manager:
                        run_manager.on_llm_new_token(text, chunk=chunk)
                    yield chunk


def build_model_for_spec(
    spec: ModelSpec, env: dict[str, str], *, role: str | None = None
) -> BaseChatModel:
    if spec.api_key_env and not env.get(spec.api_key_env):
        who = f"role '{role}'" if role else f"model '{spec.model}'"
        raise ConfigError(f"{who} needs {spec.api_key_env} and has no fallback")
    if spec.provider is Provider.llm_stack:
        return LlmStackChatModel(model_name=spec.model, base_url=spec.base_url)
    return ChatOpenAI(
        model=spec.model,
        base_url=spec.base_url,
        api_key=env[spec.api_key_env or "OPENAI_API_KEY"],
        timeout=CLOUD_REQUEST_TIMEOUT_S,
        max_retries=CLOUD_MAX_RETRIES,
    )


def build_chat_model(
    role: str, cfg: ModelsConfig, *, env: dict[str, str] | None = None
) -> BaseChatModel:
    env = os.environ if env is None else env
    spec = cfg.roles[role]
    fallbacks = fallback_names(spec)
    if spec.api_key_env and not env.get(spec.api_key_env) and fallbacks:
        return build_chat_model(fallbacks[0], cfg, env=env)
    return build_model_for_spec(spec, env, role=role)


def stream_with_resilience(
    role: str, cfg: ModelsConfig, messages: list[BaseMessage]
) -> Iterator[AIMessageChunk]:
    """Stream one model call. No retry: partial output cannot be replayed."""
    model = build_chat_model(role, cfg)
    started = time.monotonic()
    parts: list[str] = []
    for chunk in model.stream(messages):
        parts.append(
            chunk.content if isinstance(chunk.content, str) else str(chunk.content)
        )
        yield chunk
    spec = cfg.roles[role]
    traces.record_turn(
        role=role,
        model=spec.model,
        provider=spec.provider.value,
        messages=_trace_messages(messages),
        completion="".join(parts),
        latency_ms=int((time.monotonic() - started) * 1000),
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
    for fallback in fallback_names(spec):
        if fallback == role or fallback not in cfg.roles:
            continue
        fspec = cfg.roles[fallback]
        if (fspec.provider, fspec.model, fspec.base_url) == (
            spec.provider,
            spec.model,
            spec.base_url,
        ):
            continue
        return fallback
    return None


_BREAKER = CircuitBreaker()


def _record_spend(
    role: str, spec: ModelSpec | None, prompt_chars: int, reply: BaseMessage
) -> None:
    usage = getattr(reply, "usage_metadata", None) or {}
    input_tokens = usage.get("input_tokens") if isinstance(usage, dict) else None
    output_tokens = usage.get("output_tokens") if isinstance(usage, dict) else None
    output_content = reply.content if isinstance(reply.content, str) else str(reply.content)
    spend.record_call(
        role=role,
        provider=spec.provider.value if spec else "unknown",
        model=spec.model if spec else "unknown",
        input_chars=prompt_chars,
        output_chars=len(output_content),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        price_in_per_m=spec.price_in_per_m if spec else 0.0,
        price_out_per_m=spec.price_out_per_m if spec else 0.0,
    )


def invoke_with_resilience(
    role: str,
    cfg: ModelsConfig,
    messages: list[BaseMessage],
    *,
    model: Any = None,
    env: dict[str, str] | None = None,
    router: ModelRouter | None = None,
) -> BaseMessage:
    env = os.environ if env is None else env
    prompt_chars = sum(len(m.content) for m in messages if isinstance(m.content, str))
    spend.check_budget(role)
    if model is not None:
        started = time.monotonic()
        try:
            reply = _invoke_with_retry(model, messages)
        except Exception as exc:
            fallback = _fallback_role(role, cfg)
            if fallback is None:
                raise ModelUnavailable(
                    f"model backend unavailable for role {role!r}"
                ) from exc
            logger.warning(
                "model_fallback",
                extra={"role": role, "fallback": fallback, "error": str(exc)},
            )
            try:
                reply = _invoke_with_retry(
                    build_chat_model(fallback, cfg, env=env), messages
                )
            except Exception as fallback_exc:
                raise ModelUnavailable(
                    f"model backends unavailable for role {role!r}"
                ) from fallback_exc
            _record_spend(role, cfg.roles.get(fallback), prompt_chars, reply)
        else:
            _record_spend(role, cfg.roles.get(role), prompt_chars, reply)
        traces.record_turn(
            role=role,
            model=getattr(model, "model_name", None) or type(model).__name__,
            provider=None,
            messages=_trace_messages(messages),
            completion=reply.content
            if isinstance(reply.content, str)
            else str(reply.content),
            latency_ms=int((time.monotonic() - started) * 1000),
            **_trace_usage(reply),
        )
        return reply
    router = router or ModelRouter(cfg, breaker=_BREAKER)
    chain = router.chain(role, prompt_chars=prompt_chars, env=env)
    if not chain:
        budgets = [
            spec.capabilities.max_prompt_chars
            for spec in cfg.roles.values()
            if spec.capabilities.max_prompt_chars
        ]
        if budgets and prompt_chars > min(budgets):
            raise PromptTooLarge(
                f"prompt of {prompt_chars} chars exceeds the endpoint budget "
                f"({min(budgets)} chars) for role {role!r}"
            )
        primary = cfg.roles.get(role)
        if primary and primary.api_key_env and not env.get(primary.api_key_env):
            raise ConfigError(
                f"role '{role}' needs {primary.api_key_env} and has no fallback"
            )
        raise ModelUnavailable(f"no model endpoint available for role {role!r}")
    last: Exception | None = None
    for spec in chain:
        key = router.key(spec)
        started = time.monotonic()
        try:
            reply = _invoke_with_retry(build_model_for_spec(spec, env), messages)
        except ConfigError:
            raise
        except Exception as exc:
            router.breaker.record_failure(
                key,
                model=spec.model,
                latency_ms=int((time.monotonic() - started) * 1000),
                reason=str(exc)[:200],
                at=datetime.now(timezone.utc).isoformat(),
            )
            metrics.MODEL_FAILURES.inc(endpoint=key)
            last = exc
            logger.warning(
                "model_fallback",
                extra={"role": role, "endpoint": key, "error": str(exc)},
            )
            continue
        traces.record_turn(
            role=role,
            model=spec.model,
            provider=spec.provider.value,
            messages=_trace_messages(messages),
            completion=reply.content
            if isinstance(reply.content, str)
            else str(reply.content),
            latency_ms=int((time.monotonic() - started) * 1000),
            **_trace_usage(reply),
        )
        router.breaker.record_success(key)
        _record_spend(role, spec, prompt_chars, reply)
        return reply
    raise ModelUnavailable(f"model backends unavailable for role {role!r}") from last
