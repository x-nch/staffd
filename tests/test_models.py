import json
import logging

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

import staffd.models as models
from staffd.config import ModelSpec, ModelsConfig, Provider
from staffd.models import (
    ConfigError,
    LlmStackChatModel,
    ModelUnavailable,
    build_chat_model,
    invoke_with_resilience,
)

CFG = ModelsConfig(
    default_role="ops",
    roles={
        "ops": ModelSpec(
            provider=Provider.llm_stack, model="coder-14b", base_url="http://x:8765"
        ),
        "supervisor": ModelSpec(
            provider=Provider.cloud,
            model="gpt-5",
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
            fallback="supervisor-local",
        ),
        "supervisor-local": ModelSpec(
            provider=Provider.llm_stack, model="qwen3-14b", base_url="http://x:8765"
        ),
        "no-key-no-fallback": ModelSpec(
            provider=Provider.cloud,
            model="gpt-5",
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
        ),
    },
)


@pytest.fixture(autouse=True)
def _isolated_breaker(monkeypatch):
    monkeypatch.setattr(models, "_BREAKER", models.CircuitBreaker())


def test_llm_stack_role_builds_wrapper():
    m = build_chat_model("ops", CFG, env={})
    assert isinstance(m, LlmStackChatModel)
    assert m.model_name == "coder-14b"
    assert m.base_url == "http://x:8765"


def test_cloud_role_without_key_falls_back():
    m = build_chat_model("supervisor", CFG, env={})
    assert isinstance(m, LlmStackChatModel)
    assert m.model_name == "qwen3-14b"


def test_cloud_role_with_key_builds_cloud():
    m = build_chat_model("supervisor", CFG, env={"OPENAI_API_KEY": "sk-test"})
    assert not isinstance(m, LlmStackChatModel)


def test_missing_key_without_fallback_raises_config_error():
    with pytest.raises(ConfigError):
        build_chat_model("no-key-no-fallback", CFG, env={})


def test_env_defaults_to_os_environ(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    m = build_chat_model("supervisor", CFG)
    assert isinstance(m, LlmStackChatModel)
    assert m.model_name == "qwen3-14b"


def test_generate_posts_messages_to_chat_endpoint(mock_http):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200, json={"content": "hello from daemon", "model": "coder-14b"}
        )

    mock_http(handler)
    m = LlmStackChatModel(model_name="coder-14b", base_url="http://127.0.0.1:8765")
    result = m.invoke(
        [
            SystemMessage(content="be nice"),
            HumanMessage(content="hi"),
            AIMessage(content="hello"),
        ]
    )

    assert result.content == "hello from daemon"
    assert captured["url"] == "http://127.0.0.1:8765/chat"
    assert captured["payload"] == {
        "model": "coder-14b",
        "messages": [
            {"role": "system", "content": "be nice"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ],
        # llm-stack now types `tools` as a list of OpenAI tool schemas; the
        # old boolean must not be sent or the request is rejected with 422.
        # "tools" is deliberately absent.
        "max_tokens": 1024,
    }


def test_generate_sends_max_tokens_and_stop(mock_http):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"content": "ok"})

    mock_http(handler)
    m = LlmStackChatModel(
        model_name="ornith", base_url="http://127.0.0.1:8765", max_tokens=256
    )
    m.invoke([HumanMessage(content="hi")], stop=["\n<tool_call>"])

    assert captured["payload"]["max_tokens"] == 256
    assert captured["payload"]["stop"] == ["\n<tool_call>"]


def test_generate_accepts_text_key(mock_http):
    mock_http(lambda request: httpx.Response(200, json={"text": "raw text"}))
    m = LlmStackChatModel(model_name="coder-14b", base_url="http://127.0.0.1:8765")
    assert m.invoke([HumanMessage(content="hi")]).content == "raw text"


def test_generate_strips_trailing_slash_from_base_url(mock_http):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"content": "ok"})

    mock_http(handler)
    m = LlmStackChatModel(model_name="coder-14b", base_url="http://127.0.0.1:8765/")
    m.invoke([HumanMessage(content="hi")])
    assert captured["url"] == "http://127.0.0.1:8765/chat"


def test_generate_raises_on_http_error(mock_http):
    mock_http(lambda request: httpx.Response(500, json={"detail": "boom"}))
    m = LlmStackChatModel(model_name="coder-14b", base_url="http://127.0.0.1:8765")
    with pytest.raises(httpx.HTTPStatusError):
        m.invoke([HumanMessage(content="hi")])


class _Flaky:
    def __init__(self, failures: int, answer: str = "ok"):
        self.failures = failures
        self.answer = answer
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("backend down")
        return AIMessage(content=self.answer)


class _Down:
    def invoke(self, messages):
        raise RuntimeError("backend down")


def test_invoke_with_resilience_retries_then_succeeds(monkeypatch):
    monkeypatch.setattr(models.time, "sleep", lambda _seconds: None)
    fake = _Flaky(failures=2)

    out = invoke_with_resilience("ops", CFG, [HumanMessage("hi")], model=fake, env={})

    assert out.content == "ok"
    assert fake.calls == 3


def test_invoke_with_resilience_falls_back_and_logs_event(monkeypatch, caplog):
    monkeypatch.setattr(models.time, "sleep", lambda _seconds: None)
    fallback = _Flaky(failures=0, answer="local answer")
    built: list[str] = []

    def fake_build(role, cfg, env=None):
        built.append(role)
        return fallback

    monkeypatch.setattr(models, "build_chat_model", fake_build)

    with caplog.at_level(logging.WARNING, logger="staffd.models"):
        out = invoke_with_resilience(
            "supervisor", CFG, [HumanMessage("hi")], model=_Down(), env={}
        )

    assert out.content == "local answer"
    assert built == ["supervisor-local"]
    events = [r for r in caplog.records if r.message == "model_fallback"]
    assert len(events) == 1
    assert events[0].role == "supervisor"
    assert events[0].fallback == "supervisor-local"


def test_invoke_with_resilience_raises_model_unavailable(monkeypatch):
    from staffd.routing import CircuitBreaker, ModelRouter

    monkeypatch.setattr(models.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(models, "build_model_for_spec", lambda spec, env: _Down())

    with pytest.raises(ModelUnavailable):
        invoke_with_resilience(
            "supervisor",
            CFG,
            [HumanMessage("hi")],
            router=ModelRouter(CFG, breaker=CircuitBreaker()),
            env={},
        )


def test_invoke_with_resilience_no_fallback_role_raises_model_unavailable(monkeypatch):
    monkeypatch.setattr(models.time, "sleep", lambda _seconds: None)

    with pytest.raises(ModelUnavailable):
        invoke_with_resilience("ops", CFG, [HumanMessage("hi")], model=_Down(), env={})


def test_invoke_walks_chain_and_records_breaker(monkeypatch):
    from staffd.models import invoke_with_resilience
    from staffd.routing import CircuitBreaker, ModelRouter
    cfg = ModelsConfig(default_role="a", roles={
        "a": ModelSpec(provider=Provider.llm_stack, model="m", base_url="http://a", fallback="b"),
        "b": ModelSpec(provider=Provider.llm_stack, model="m", base_url="http://b"),
    })
    calls = []

    class Fake:
        def __init__(self, url): self.url = url
        def with_retry(self, **kwargs): return self
        def invoke(self, messages):
            calls.append(self.url)
            if self.url == "http://a":
                raise RuntimeError("down")
            return AIMessage(content="ok")

    monkeypatch.setattr("staffd.models.build_model_for_spec", lambda spec, env: Fake(spec.base_url))
    router = ModelRouter(cfg, breaker=CircuitBreaker(threshold=1))
    out = invoke_with_resilience("a", cfg, [HumanMessage(content="hi")], router=router)
    assert out.content == "ok"
    assert calls == ["http://a", "http://b"]
    assert not router.breaker.allow(router.key(cfg.roles["a"]))
    assert router.breaker.allow(router.key(cfg.roles["b"]))


def test_prompt_too_large_raises_specific_error():
    import pytest
    from langchain_core.messages import HumanMessage
    from staffd.models import PromptTooLarge, invoke_with_resilience

    cfg = ModelsConfig(default_role="a", roles={
        "a": ModelSpec(provider=Provider.llm_stack, model="m", base_url="http://x",
                       capabilities={"max_prompt_chars": 10}),
    })
    with pytest.raises(PromptTooLarge):
        invoke_with_resilience("a", cfg, [HumanMessage(content="x" * 100)])

def test_cloud_role_sets_timeout_and_no_sdk_retries():
    """Verify cloud model builds with timeout=180 and max_retries=0."""
    m = build_chat_model('supervisor', CFG, env={'OPENAI_API_KEY': 'sk-test'})
    assert not isinstance(m, LlmStackChatModel)
    assert m.request_timeout == 180.0
    assert m.max_retries == 0


