import httpx
import pytest

from staffd import routing
from staffd.config import ModelSpec, ModelsConfig
from staffd.routing import CircuitBreaker, ModelRouter, probe_healthy


@pytest.fixture(autouse=True)
def _fresh_probe_cache(monkeypatch):
    monkeypatch.setattr(routing, "_PROBE_CACHE", {})


def test_breaker_opens_after_threshold_and_closes_after_cooldown():
    now = [0.0]
    b = CircuitBreaker(threshold=3, cooldown_s=60, clock=lambda: now[0])
    assert b.allow("k")
    for _ in range(3):
        b.record_failure("k")
    assert not b.allow("k")          # open
    now[0] = 61.0
    assert b.allow("k")             # half-open after cooldown
    b.record_success("k")
    assert b.allow("k")             # closed again


def test_breaker_is_per_key_and_success_resets():
    b = CircuitBreaker(threshold=2, cooldown_s=60, clock=lambda: 0.0)
    b.record_failure("a")
    b.record_failure("a")
    assert not b.allow("a")
    assert b.allow("b")
    b.record_success("a")
    assert b.allow("a")


def test_breaker_is_open_tracks_opened_state():
    b = CircuitBreaker(threshold=1, cooldown_s=60, clock=lambda: 0.0)
    assert not b.is_open("k")
    b.record_failure("k")
    assert b.is_open("k")
    b.record_success("k")
    assert not b.is_open("k")


def _spec(provider="llm-stack", base="http://127.0.0.1:8765"):
    return ModelSpec(provider=provider, model="m", base_url=base)


def test_probe_true_on_200():
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"status": "ok"})))
    assert probe_healthy(_spec(), client=c)


def test_probe_false_on_error_or_connection_failure():
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert not probe_healthy(_spec(), client=c)

    def boom(request):
        raise httpx.ConnectError("refused", request=request)

    c2 = httpx.Client(transport=httpx.MockTransport(boom))
    assert not probe_healthy(_spec(), client=c2)


def test_probe_skips_cloud():
    assert probe_healthy(_spec(provider="cloud"))


def _cfg(roles):
    return ModelsConfig(default_role=next(iter(roles)), roles=roles)


def _m(base="http://x", **kw):
    return {"provider": "llm-stack", "model": "m", "base_url": base, **kw}


def test_chain_follows_fallbacks_breadth_first_order():
    cfg = _cfg({
        "a": _m(fallback=["b", "c"]),
        "b": _m(base="http://y", fallback="d"),
        "c": _m(base="http://z"),
        "d": _m(base="http://w"),
    })
    names = [s.base_url for s in ModelRouter(cfg).chain("a")]
    assert names == ["http://x", "http://y", "http://z", "http://w"]


def test_chain_skips_incapable_and_open_and_keyless():
    cfg = _cfg({
        "a": _m(fallback=["b", "c", "d"], requires={"min_context": 32768}),
        "b": _m(base="http://b", capabilities={"context_limit": 8192}),   # too small
        "c": _m(base="http://c", api_key_env="MISSING"),                 # no key
        "d": _m(base="http://d", capabilities={"context_limit": 65536}),
    })
    router = ModelRouter(cfg, breaker=CircuitBreaker(threshold=1))
    router.breaker.record_failure(router.key(cfg.roles["a"]))
    chain = router.chain("a", env={})
    assert [s.base_url for s in chain] == ["http://d"]


def test_chain_native_tools_requirement():
    cfg = _cfg({
        "a": _m(requires={"native_tools": True}, fallback="b"),
        "b": _m(base="http://b", capabilities={"native_tools": True}),
    })
    assert [s.base_url for s in ModelRouter(cfg).chain("a")] == ["http://b"]


def test_chain_local_only_skips_cloud():
    cfg = _cfg({
        "a": _m(
            base="http://local",
            requires={"local_only": True},
            fallback="free-glm",
        ),
        "free-glm": _m(
            provider="cloud",
            base="https://cloud",
            fallback="local-fallback",
        ),
        "local-fallback": _m(base="http://local-fallback"),
    })
    chain = ModelRouter(cfg).chain("a")
    assert [s.base_url for s in chain] == ["http://local", "http://local-fallback"]
    assert all(s.provider.value != "cloud" for s in chain)


def test_chain_without_local_only_keeps_cloud_fallback():
    cfg = _cfg({
        "a": _m(base="http://local", fallback="free-glm"),
        "free-glm": _m(
            provider="cloud",
            base="https://cloud",
            fallback="local-fallback",
        ),
        "local-fallback": _m(base="http://local-fallback"),
    })
    chain = ModelRouter(cfg).chain("a")
    assert [s.base_url for s in chain] == [
        "http://local",
        "https://cloud",
        "http://local-fallback",
    ]


def test_chain_unknown_role_raises():
    from staffd.models import ConfigError
    with pytest.raises(ConfigError):
        ModelRouter(_cfg({"a": _m()})).chain("nope")


def test_chain_skips_spec_whose_prompt_budget_is_too_small():
    cfg = _cfg({
        "a": _m(capabilities={"max_prompt_chars": 100}, fallback="b"),
        "b": _m(base="http://b", capabilities={"max_prompt_chars": 10000}),
    })
    chain = ModelRouter(cfg).chain("a", prompt_chars=101)
    assert [s.base_url for s in chain] == ["http://b"]


def test_chain_dedupes_aliased_endpoints():
    cfg = _cfg({"a": _m(fallback="alias"), "alias": _m()})
    assert len(ModelRouter(cfg).chain("a")) == 1


def test_key_normalizes_trailing_slash_in_base_url():
    router = ModelRouter(_cfg({"a": _m(base="http://x/")}))
    spec = router.cfg.roles["a"]
    assert router.key(spec) == router.key(spec.model_copy(update={"base_url": "http://x"}))


def test_chain_excludes_half_open_key_when_probe_fails():
    now = [0.0]
    cfg = _cfg({"a": _m()})
    breaker = CircuitBreaker(threshold=1, cooldown_s=60, clock=lambda: now[0])
    router = ModelRouter(cfg, breaker=breaker, probe=lambda spec: False)
    key = router.key(cfg.roles["a"])
    breaker.record_failure(key)
    now[0] = 61.0
    assert breaker.allow(key)          # half-open after cooldown
    assert router.chain("a") == []
    assert not breaker.allow(key)       # failed probe re-opened the breaker


def test_chain_includes_half_open_key_when_probe_succeeds():
    now = [0.0]
    cfg = _cfg({"a": _m()})
    breaker = CircuitBreaker(threshold=1, cooldown_s=60, clock=lambda: now[0])
    router = ModelRouter(cfg, breaker=breaker, probe=lambda spec: True)
    breaker.record_failure(router.key(cfg.roles["a"]))
    now[0] = 61.0
    assert [s.base_url for s in router.chain("a")] == ["http://x"]


def test_chain_caches_probe_results_for_30s():
    now = [0.0]
    cfg = _cfg({"a": _m()})
    breaker = CircuitBreaker(threshold=1, cooldown_s=60, clock=lambda: now[0])
    calls = []
    router = ModelRouter(
        cfg,
        breaker=breaker,
        probe=lambda spec: calls.append(spec) or True,
        clock=lambda: now[0],
    )
    breaker.record_failure(router.key(cfg.roles["a"]))
    now[0] = 61.0
    assert len(router.chain("a")) == 1
    assert len(router.chain("a")) == 1
    assert len(calls) == 1             # cached
    now[0] = 92.0
    assert len(router.chain("a")) == 1
    assert len(calls) == 2             # cache expired


def test_breaker_is_thread_safe():
    import threading
    from staffd.routing import CircuitBreaker

    b = CircuitBreaker(threshold=100, cooldown_s=60)
    def hammer():
        for _ in range(500):
            b.record_failure("k")
            b.allow("k")
    threads = [threading.Thread(target=hammer) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not b.allow("k")   # 2000 failures recorded, none lost
