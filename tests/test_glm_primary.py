"""GLM-primary routing config tests — chain order, breaker degradation, PII invariant."""

from pathlib import Path

from staffd import routing

import pytest
from staffd.config import load_config
from staffd.routing import ModelRouter
from staffd.config import Provider

CONFIG_DIR = Path(__file__).parents[1] / "config"


@pytest.fixture(autouse=True)
def _fresh_probe_cache(monkeypatch):
    monkeypatch.setattr(routing, "_PROBE_CACHE", {})


def _env():
    return {"OPENROUTER_API_KEY": "test", "OPENCODE_API_KEY": "test"}


# ── Test 1: chain order for GLM-primary roles ──────────────────────────────

@pytest.mark.parametrize("role", ("post-ideator", "seo_docs", "media", "social"))
def test_glm_primary_chain_order(role):
    cfg = load_config(CONFIG_DIR)
    chain = ModelRouter(cfg.models, probe=lambda s: True).chain(role, env=_env())
    expected = [
        (Provider.cloud, "z-ai/glm-5.3:free"),
        (Provider.llm_stack, "ornith"),
        (Provider.cloud, "nvidia/nemotron-3.5-lightning:free"),
        (Provider.cloud, "nvidia/nemotron-3-ultra-550b-a55b:free"),
        (Provider.cloud, "google/gemma-4-31b-it:free"),
        (Provider.cloud, "recursive/flint-v1.1:free"),
        (Provider.cloud, "prime-intellect/intellect-4:free"),
        (Provider.cloud, "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"),
        (Provider.cloud, "scaledown/toolcall:free"),
        (Provider.cloud, "opencode-go/deepseek-v4-pro"),
    ]
    assert [(s.provider, s.model) for s in chain] == expected


# ── Test 2: degradation when breaker is open ────────────────────────────────

def test_glm_primary_degrades_to_local_when_breaker_open():
    cfg = load_config(CONFIG_DIR)
    router = ModelRouter(cfg.models, probe=lambda s: True)
    key = router.key(cfg.models.roles["post-ideator"])
    for _ in range(3):
        router.breaker.record_failure(key)
    chain = router.chain("post-ideator", env=_env())
    assert len(chain) > 0
    assert chain[0].provider is Provider.llm_stack
    assert chain[0].model == "ornith"
    # GLM should not appear anywhere in the chain when breaker is open
    assert all(s.model != "z-ai/glm-5.3:free" for s in chain)


# ── Test 3: local_only roles never reach cloud ──────────────────────────────

def test_local_only_roles_never_reach_cloud():
    cfg = load_config(CONFIG_DIR)
    env = _env()
    for role, spec in cfg.models.roles.items():
        if getattr(spec.requires, "local_only", False):
            chain = ModelRouter(cfg.models, probe=lambda s: True).chain(role, env=env)
            # Chain must be non-empty (local roles always have at least llm-stack)
            assert len(chain) > 0, f"role {role}: chain is empty despite local_only"
            assert all(
                s.provider is Provider.llm_stack for s in chain
            ), f"role {role}: expected all llm-stack, got {[s.provider for s in chain]}"
            # Each direct fallback should also be non-cloud
            for fallback_name in (spec.fallback or []):
                fallback_spec = cfg.models.roles.get(fallback_name)
                if fallback_spec is not None:
                    assert not (
                        fallback_spec.provider is Provider.cloud
                    ), f"role {role} fallback {fallback_name} is cloud"


# ── Test 4: free-glm role and chat alias unchanged ──────────────────────────

def test_free_glm_role_and_chat_alias_unchanged():
    cfg = load_config(CONFIG_DIR)
    assert cfg.models.roles["free-glm"].model == "z-ai/glm-5.3:free"
    assert cfg.models.chat_models["free-glm"] == "free-glm"
    assert cfg.models.roles["free-glm"].fallback == ["nemotron"]
