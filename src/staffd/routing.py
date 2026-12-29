import os
import threading
import time
from collections.abc import Callable

import httpx

from .config import ModelSpec, ModelsConfig, Provider, RoleRequirements, fallback_names

PROBE_CACHE_TTL_S = 30.0
_PROBE_CACHE: dict[str, tuple[float, bool]] = {}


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
        self._calls: dict[str, int] = {}
        self._last_failures: dict[str, list[dict]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        with self._lock:
            opened = self._opened_at.get(key)
            return opened is None or self._clock() - opened >= self._cooldown

    def is_open(self, key: str) -> bool:
        """True while the key is in the opened state (including half-open)."""
        with self._lock:
            return key in self._opened_at

    def record_success(self, key: str) -> None:
        with self._lock:
            self._calls[key] = self._calls.get(key, 0) + 1
            self._failures.pop(key, None)
            self._opened_at.pop(key, None)

    def record_failure(
        self,
        key: str,
        *,
        model: str | None = None,
        latency_ms: int | None = None,
        reason: str | None = None,
        at: str | None = None,
    ) -> None:
        with self._lock:
            n = self._failures.get(key, 0) + 1
            self._failures[key] = n
            if n >= self._threshold:
                self._opened_at[key] = self._clock()
            self._calls[key] = self._calls.get(key, 0) + 1
            entry = {"model": model, "latency_ms": latency_ms, "reason": reason, "at": at}
            lst = self._last_failures.setdefault(key, [])
            lst.append(entry)
            if len(lst) > 3:
                del lst[: len(lst) - 3]

    def snapshot(self) -> list[dict]:
        """Current breaker state per key, one entry per known key."""
        with self._lock:
            keys = sorted({*self._calls, *self._failures, *self._opened_at})
            now = self._clock()
            out: list[dict] = []
            for key in keys:
                parts = key.split(":")
                opened = self._opened_at.get(key)
                if opened is None:
                    state = "closed"
                    remaining = 0.0
                elif now - opened < self._cooldown:
                    state = "open"
                    remaining = max(0.0, self._cooldown - (now - opened))
                else:
                    state = "half-open"
                    remaining = 0.0
                out.append(
                    {
                        "key": key,
                        "provider": parts[0] if parts else "",
                        "model": parts[-1] if parts else "",
                        "state": state,
                        "failures": self._failures.get(key, 0),
                        "calls": self._calls.get(key, 0),
                        "cooldown_remaining_s": remaining,
                        "last_failures": list(self._last_failures.get(key, [])),
                    }
                )
            return out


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


class ModelRouter:
    def __init__(
        self,
        cfg: ModelsConfig,
        breaker: CircuitBreaker | None = None,
        *,
        probe: Callable[[ModelSpec], bool] = probe_healthy,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg = cfg
        self.breaker = breaker or CircuitBreaker()
        self._probe = probe
        self._clock = clock

    def key(self, spec: ModelSpec) -> str:
        return f"{spec.provider}:{spec.base_url.rstrip('/')}:{spec.model}"

    def _probe_ok(self, spec: ModelSpec) -> bool:
        key = self.key(spec)
        now = self._clock()
        cached = _PROBE_CACHE.get(key)
        if cached is not None and now - cached[0] < PROBE_CACHE_TTL_S:
            return cached[1]
        ok = self._probe(spec)
        _PROBE_CACHE[key] = (now, ok)
        return ok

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
        from .models import ConfigError

        env = os.environ if env is None else env
        roles = self.cfg.roles
        if role not in roles:
            raise ConfigError(f"unknown model role {role!r}")
        req = roles[role].requires
        out: list[ModelSpec] = []
        seen: set[str] = set()
        seen_keys: set[str] = set()
        queue = [role]
        while queue:
            name = queue.pop(0)
            spec = roles.get(name)
            if spec is None or name in seen:
                continue
            seen.add(name)
            queue.extend(fallback_names(spec))
            if req.local_only and spec.provider is Provider.cloud:
                continue
            if not self._fits(spec, req, prompt_chars):
                continue
            if spec.api_key_env and not env.get(spec.api_key_env):
                continue
            key = self.key(spec)
            if key in seen_keys:
                continue
            if not self.breaker.allow(key):
                continue
            if self.breaker.is_open(key) and not self._probe_ok(spec):
                self.breaker.record_failure(key, model=spec.model, reason="health probe failed")
                continue
            seen_keys.add(key)
            out.append(spec)
        return out
