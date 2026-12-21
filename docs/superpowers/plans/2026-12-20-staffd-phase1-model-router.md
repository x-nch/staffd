# staffd Phase 1 - ModelRouter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Per-role model chains with capability-aware selection, endpoint health checks, and a circuit breaker, replacing the single-endpoint-plus-one-fallback logic in `models.py`.

**Architecture:** A new pure module `src/staffd/routing.py` owns `Capabilities`, `RoleRequirements`, `CircuitBreaker`, `probe_healthy`, and `ModelRouter`. `config.py` grows the capability fields on `ModelSpec` (fallback becomes a str-or-list chain). `models.py` keeps its public functions but builds models per spec and walks the router's candidate chain.

**Tech Stack:** Python 3.13, pydantic v2, httpx, LangChain `BaseChatModel`, pytest (`asyncio_mode = auto`).

**Spec:** `docs/superpowers/specs/2026-12-19-staffd-fleet-architecture-design.md` (section "ModelRouter (inference routing)")

## Global Constraints

- Work in `~/xnchSystems/staffd` on the Mac. Do not commit or push git changes unless asked (AGENTS.md rule) - run tests, leave the tree ready.
- No new dependencies (`httpx`, `pydantic`, `langchain-*` already in pyproject).
- Backward compatible: existing `models.yaml` files without the new fields must load and behave as before.
- Local-model rule: llm-stack endpoints are assumed to have NO native tool calling unless declared.
- Tests: `python3 -m pytest` (venv at `.venv` if present - use `.venv/bin/python` when it exists).

---

### Task 1: Capability + fallback-chain config

**Files:**
- Modify: `src/staffd/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:

```python
class Capabilities(BaseModel):
    native_tools: bool = False
    context_limit: int = 8192
    max_prompt_chars: int = 24000
    cost_tier: int = 0


class RoleRequirements(BaseModel):
    native_tools: bool = False
    min_context: int = 0

def fallback_names(spec: ModelSpec) -> list[str]: ...
```

- `ModelSpec` gains `fallback: str | list[str] | None`, `capabilities: Capabilities`, `requires: RoleRequirements`.

- [ ] **Step 1: Failing tests** (append to `tests/test_config.py`, following its existing tmp-dir helper style)

```python
def test_fallback_chain_accepts_string_and_list(tmp_path):
    from staffd.config import fallback_names
    cfg = _load(tmp_path, models={
        "default_role": "a",
        "roles": {
            "a": {"provider": "llm-stack", "model": "m", "base_url": "http://x", "fallback": "b"},
            "b": {"provider": "llm-stack", "model": "m", "base_url": "http://x",
                  "fallback": ["c", "d"]},
            "c": {"provider": "llm-stack", "model": "m", "base_url": "http://x"},
            "d": {"provider": "llm-stack", "model": "m", "base_url": "http://x"},
        },
    })
    assert fallback_names(cfg.models.roles["a"]) == ["b"]
    assert fallback_names(cfg.models.roles["b"]) == ["c", "d"]
    assert fallback_names(cfg.models.roles["c"]) == []


def test_capabilities_default_and_parse(tmp_path):
    cfg = _load(tmp_path, models={
        "default_role": "a",
        "roles": {
            "a": {"provider": "llm-stack", "model": "m", "base_url": "http://x"},
            "b": {"provider": "llm-stack", "model": "m", "base_url": "http://y",
                  "capabilities": {"native_tools": True, "context_limit": 65536},
                  "requires": {"min_context": 32768}},
        },
    })
    assert cfg.models.roles["a"].capabilities.context_limit == 8192
    assert cfg.models.roles["a"].capabilities.native_tools is False
    assert cfg.models.roles["b"].capabilities.native_tools is True
    assert cfg.models.roles["b"].requires.min_context == 32768
```

(`_load` is a tiny helper writing `models.yaml` + minimal `staff.yaml`/`permissions.yaml` into `tmp_path` and calling `load_config` - add it at the top of the new tests if the file lacks an equivalent.)

- [ ] **Step 2: Run to verify failure** - `python3 -m pytest tests/test_config.py -q` → FAIL (no `fallback_names`).

- [ ] **Step 3: Implement** in `src/staffd/config.py`

```python
class Capabilities(BaseModel):
    native_tools: bool = False
    context_limit: int = 8192
    max_prompt_chars: int = 24000
    cost_tier: int = 0


class RoleRequirements(BaseModel):
    native_tools: bool = False
    min_context: int = 0
```

`ModelSpec` becomes:

```python
class ModelSpec(BaseModel):
    provider: Provider
    model: str
    base_url: str
    api_key_env: str | None = None
    fallback: str | list[str] | None = None
    capabilities: Capabilities = Field(default_factory=Capabilities)
    requires: RoleRequirements = Field(default_factory=RoleRequirements)
```

(import `Field` from pydantic) and at module level:

```python
def fallback_names(spec: ModelSpec) -> list[str]:
    if spec.fallback is None:
        return []
    if isinstance(spec.fallback, str):
        return [spec.fallback]
    return list(spec.fallback)
```

- [ ] **Step 4: Run to verify pass** - `python3 -m pytest tests/test_config.py -q`.

---

### Task 2: CircuitBreaker

**Files:**
- Create: `src/staffd/routing.py`
- Test: `tests/test_routing.py`

**Interfaces:**
- Produces: `CircuitBreaker(threshold=3, cooldown_s=60.0, clock=time.monotonic)` with `allow(key) -> bool`, `record_success(key)`, `record_failure(key)`.

- [ ] **Step 1: Failing tests** (`tests/test_routing.py`)

```python
from staffd.routing import CircuitBreaker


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
```

- [ ] **Step 2: Verify failure** - `python3 -m pytest tests/test_routing.py -q` → module not found.

- [ ] **Step 3: Implement** in `src/staffd/routing.py`

```python
import time
from collections.abc import Callable


class CircuitBreaker:
    """In-memory per-endpoint breaker: open after `threshold` failures, half-open after cooldown."""

    def __init__(
        self,
        threshold: int = 3,
        cooldown_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold = threshold
        self._cooldown = cooldown_s
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._opened_at: dict[str, float] = {}

    def allow(self, key: str) -> bool:
        opened = self._opened_at.get(key)
        return opened is None or self._clock() - opened >= self._cooldown

    def record_success(self, key: str) -> None:
        self._failures.pop(key, None)
        self._opened_at.pop(key, None)

    def record_failure(self, key: str) -> None:
        n = self._failures.get(key, 0) + 1
        self._failures[key] = n
        if n >= self._threshold:
            self._opened_at[key] = self._clock()
```

- [ ] **Step 4: Verify pass.**

---

### Task 3: Endpoint health probe

**Files:**
- Modify: `src/staffd/routing.py`
- Test: `tests/test_routing.py`

**Interfaces:**
- Consumes: `ModelSpec` (Task 1).
- Produces: `probe_healthy(spec: ModelSpec, *, client: httpx.Client | None = None, timeout: float = 1.0) -> bool` - GETs `{base_url}/health` for llm-stack endpoints; returns True for cloud endpoints (no cheap unauthenticated probe).

- [ ] **Step 1: Failing tests**

```python
import httpx
from staffd.config import ModelSpec
from staffd.routing import probe_healthy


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
```

- [ ] **Step 2: Verify failure.**

- [ ] **Step 3: Implement** (append to `routing.py`)

```python
import httpx

from .config import ModelSpec, Provider


def probe_healthy(
    spec: ModelSpec, *, client: httpx.Client | None = None, timeout: float = 1.0
) -> bool:
    if spec.provider is not Provider.llm_stack:
        return True
    url = f"{spec.base_url.rstrip('/')}/health"
    try:
        if client is not None:
            return client.get(url).status_code == 200
        with httpx.Client(timeout=timeout) as c:
            return c.get(url).status_code == 200
    except httpx.HTTPError:
        return False
```

- [ ] **Step 4: Verify pass.**

---

### Task 4: ModelRouter candidate chain

**Files:**
- Modify: `src/staffd/routing.py`
- Test: `tests/test_routing.py`

**Interfaces:**
- Consumes: `ModelsConfig`, `fallback_names`, `CircuitBreaker`.
- Produces:

```python
class ModelRouter:
    def __init__(self, cfg: ModelsConfig, breaker: CircuitBreaker | None = None) -> None: ...
    def key(self, spec: ModelSpec) -> str: ...          # "provider:base_url:model"
    def chain(self, role: str, *, prompt_chars: int | None = None,
              env: dict[str, str] | None = None) -> list[ModelSpec]: ...
```

Chain rules: start at `role`; BFS over `fallback_names`; de-dupe by role name; keep a spec only if (a) it satisfies the *role's* `requires` (`native_tools`, `min_context`) and prompt size fits `capabilities.max_prompt_chars`, (b) breaker allows its key, (c) if `api_key_env` is set, `env` has the key.

- [ ] **Step 1: Failing tests**

```python
from staffd.config import ModelsConfig
from staffd.routing import CircuitBreaker, ModelRouter


def _cfg(roles):
    return ModelsConfig(default_role=next(iter(roles)), roles=roles)


def _m(base="http://x", **kw):
    return {"provider": "llm-stack", "model": "m", "base_url": base, **kw}


def test_chain_follows_fallbacks_depth_first_order():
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


def test_chain_unknown_role_raises():
    import pytest
    from staffd.models import ConfigError
    with pytest.raises(ConfigError):
        ModelRouter(_cfg({"a": _m()})).chain("nope")
```

- [ ] **Step 2: Verify failure.**

- [ ] **Step 3: Implement**

```python
class ModelRouter:
    def __init__(self, cfg: ModelsConfig, breaker: CircuitBreaker | None = None) -> None:
        self.cfg = cfg
        self.breaker = breaker or CircuitBreaker()

    def key(self, spec: ModelSpec) -> str:
        return f"{spec.provider}:{spec.base_url}:{spec.model}"

    def _fits(
        self, spec: ModelSpec, req: RoleRequirements, prompt_chars: int | None
    ) -> bool:
        caps = spec.capabilities
        if req.native_tools and not caps.native_tools:
            return False
        if caps.context_limit < req.min_context:
            return False
        if prompt_chars is not None and prompt_chars > caps.max_prompt_chars:
            return False
        return True

    def chain(
        self,
        role: str,
        *,
        prompt_chars: int | None = None,
        env: dict[str, str] | None = None,
    ) -> list[ModelSpec]:
        import os
        from .models import ConfigError
        from .config import fallback_names

        env = os.environ if env is None else env
        roles = self.cfg.roles
        if role not in roles:
            raise ConfigError(f"unknown model role {role!r}")
        req = roles[role].requires
        out: list[ModelSpec] = []
        seen: set[str] = set()
        queue = [role]
        while queue:
            name = queue.pop(0)
            spec = roles.get(name)
            if spec is None or name in seen:
                continue
            seen.add(name)
            queue.extend(fallback_names(spec))
            if not self._fits(spec, req, prompt_chars):
                continue
            if spec.api_key_env and not env.get(spec.api_key_env):
                continue
            if not self.breaker.allow(self.key(spec)):
                continue
            out.append(spec)
        return out
```

(Keep imports at module top in the real file; `ConfigError` lives in `models.py` - to avoid a cycle import it inside the function, as shown.)

- [ ] **Step 4: Verify pass.**

---

### Task 5: Rewire `models.py` through the router

**Files:**
- Modify: `src/staffd/models.py`
- Test: `tests/test_models.py` (existing 14 tests must stay green) + new tests below

**Interfaces:**
- Consumes: `ModelRouter`, `CircuitBreaker`.
- Produces: `build_model_for_spec(spec, env) -> BaseChatModel`; `invoke_with_resilience(role, cfg, messages, *, model=None, env=None, router=None)` walks the chain, records breaker outcomes, raises `ModelUnavailable` when exhausted (or `ConfigError` when the role's primary needs a missing key and nothing else is eligible).

- [ ] **Step 1: Failing tests** (append to `tests/test_models.py`)

```python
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
        def invoke(self, messages):
            calls.append(self.url)
            if self.url == "http://a":
                raise RuntimeError("down")
            return AIMessage(content="ok")

    monkeypatch.setattr("staffd.models.build_model_for_spec", lambda spec, env: Fake(spec.base_url))
    router = ModelRouter(cfg, breaker=CircuitBreaker(threshold=3))
    out = invoke_with_resilience("a", cfg, [HumanMessage(content="hi")], router=router)
    assert out.content == "ok"
    assert calls == ["http://a", "http://b"]
    assert router.breaker.allow(router.key(cfg.roles["a"]))
```

- [ ] **Step 2: Verify failure.**

- [ ] **Step 3: Implement**

- Extract the model construction from `build_chat_model` into `build_model_for_spec(spec, env) -> BaseChatModel` (same logic: llm_stack -> LlmStackChatModel; else ChatOpenAI with `api_key_env or "OPENAI_API_KEY"`; missing key raises `ConfigError("role needs ... and has no fallback")` - keep the exact message shape by passing the role name in).
- `build_chat_model(role, cfg, *, env=None)` keeps its signature, resolving `cfg.roles[role]` and delegating to `build_model_for_spec`.
- `invoke_with_resilience` keeps its signature plus `router: ModelRouter | None = None`:

```python
_BREAKER = CircuitBreaker()

def invoke_with_resilience(role, cfg, messages, *, model=None, env=None, router=None):
    env = os.environ if env is None else env
    router = router or ModelRouter(cfg, breaker=_BREAKER)
    if model is not None:
        return _invoke_with_retry(model, messages)
    prompt_chars = sum(len(m.content) for m in messages if isinstance(m.content, str))
    chain = router.chain(role, prompt_chars=prompt_chars, env=env)
    if not chain:
        primary = cfg.roles.get(role)
        if primary and primary.api_key_env and not env.get(primary.api_key_env):
            raise ConfigError(f"role '{role}' needs {primary.api_key_env} and has no fallback")
        raise ModelUnavailable(f"no model endpoint available for role {role!r}")
    last: Exception | None = None
    for spec in chain:
        key = router.key(spec)
        try:
            reply = _invoke_with_retry(build_model_for_spec(spec, env), messages)
        except ConfigError:
            raise
        except Exception as exc:
            router.breaker.record_failure(key)
            last = exc
            logger.warning("model_fallback", extra={"role": role, "endpoint": key, "error": str(exc)})
            continue
        router.breaker.record_success(key)
        return reply
    raise ModelUnavailable(f"model backends unavailable for role {role!r}") from last
```

- Remove `_fallback_role` (superseded); keep `_invoke_with_retry`.

- [ ] **Step 4: Run `tests/test_models.py` then the whole suite** - all green.

---

### Task 6: Real `models.yaml` capabilities + docs

**Files:**
- Modify: `config/models.yaml`
- Modify: `README.md` (one short "Model routing" section)

- [ ] **Step 1:** Declare capabilities for the real endpoints:

```yaml
roles:
  supervisor:
    provider: llm-stack
    model: ornith
    base_url: http://127.0.0.1:8765
    capabilities: {native_tools: true, context_limit: 65536, max_prompt_chars: 24000}
    requires: {min_context: 8192}
  # ... same for the other roles; keep fallbacks as chains, e.g. fallback: [supervisor-local]
```

- [ ] **Step 2:** Load-check: `python3 -c "from pathlib import Path; from staffd.config import load_config; print(load_config(Path('config')).models.roles['supervisor'].capabilities)"`.
- [ ] **Step 3:** README section: role -> chain semantics, capability fields, breaker behavior (3 failures / 60 s cooldown), and the local-model rule.
- [ ] **Step 4:** Full suite green.
