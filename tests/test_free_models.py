"""Free-model routing config, OpenRouter admin MCP wiring, and planner model awareness."""

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from staffd import routing
from staffd.config import (
    AppConfig,
    ModelsConfig,
    ModelSpec,
    PermissionSet,
    PermissionsConfig,
    Provider,
    ServiceConfig,
    StaffSpec,
    load_config,
)
from staffd.mcp.registry import ToolClass, classify_tool
from staffd.routing import ModelRouter
from staffd.staff import planner

CONFIG_DIR = Path(__file__).parents[1] / "config"


@pytest.fixture(autouse=True)
def _fresh_probe_cache(monkeypatch):
    monkeypatch.setattr(routing, "_PROBE_CACHE", {})


def test_real_config_exposes_free_models():
    cfg = load_config(CONFIG_DIR)
    free = cfg.models.roles["free-glm"]
    assert free.provider is Provider.cloud
    assert free.model == "z-ai/glm-5.3:free"
    assert free.base_url == "https://openrouter.ai/api/v1"
    assert free.api_key_env == "OPENROUTER_API_KEY"
    assert free.capabilities.cost_tier == 0
    assert cfg.models.roles["nemotron"].capabilities.cost_tier == 0
    intellect = cfg.models.roles["intellect"]
    assert intellect.model == "prime-intellect/intellect-4:free"
    assert intellect.capabilities.cost_tier == 0
    assert cfg.models.roles["subq"].capabilities.cost_tier == 1
    assert "free-glm" in cfg.models.chat_models
    assert "nemotron" in cfg.models.chat_models
    assert "intellect" in cfg.models.chat_models
    # High-priority local roles fall back to nemotron (head of the free ladder).
    assert cfg.models.roles["supervisor-local"].fallback == ["nemotron"]
    # GLM-primary draft roles: provider cloud, model z-ai/glm-5.3:free, etc.
    for role in ("post-ideator", "seo_docs", "media", "social"):
        cfg_role = cfg.models.roles[role]
        assert cfg_role.provider is Provider.cloud, f"{role}: provider"
        assert cfg_role.model == "z-ai/glm-5.3:free", f"{role}: model"
        assert cfg_role.base_url == "https://openrouter.ai/api/v1", f"{role}: base_url"
        assert cfg_role.api_key_env == "OPENROUTER_API_KEY", f"{role}: api_key_env"
        assert cfg_role.fallback == ["supervisor-local"], f"{role}: fallback"
        assert cfg_role.capabilities.cost_tier == 0, f"{role}: cost_tier"
        assert cfg_role.capabilities.context_limit == 131072, f"{role}: context_limit"
        assert cfg_role.capabilities.max_prompt_chars == 48000, f"{role}: max_prompt_chars"

    # Fallback-only roles: still free-glm + supervisor-local
    for role in ("market_intel", "growth_paid"):
        assert cfg.models.roles[role].fallback == ["free-glm", "supervisor-local"], role


def test_real_config_openrouter_admin_mcp_is_read_only_and_assigned():
    cfg = load_config(CONFIG_DIR)
    server = next(s for s in cfg.mcp.servers if s.name == "openrouter-admin")
    assert server.read_only_tools == ["or_*"]
    assert classify_tool(server, "or_overview") is ToolClass.read_only
    assert classify_tool(server, "or_models_user") is ToolClass.read_only
    # Anything outside the read-only glob stays approval-gated.
    assert classify_tool(server, "some_write_tool") is ToolClass.approval
    toolset = cfg.toolsets.toolsets["openrouter"]
    assert "openrouter-admin__or_overview" in toolset.mcp
    assert "openrouter" in cfg.toolsets.agents.roles["planner"]
    assert "openrouter" in cfg.toolsets.agents.roles["supervisor"]


def test_router_chain_orders_local_then_free_models():
    def spec(model, provider=Provider.llm_stack, fallback=None, tier=0):
        return ModelSpec(
            provider=provider,
            model=model,
            base_url="http://x",
            fallback=fallback,
            capabilities={"cost_tier": tier},
        )

    cfg = ModelsConfig(
        default_role="supervisor",
        roles={
            "supervisor": spec("qwen3-14b", fallback=["supervisor-local"]),
            "supervisor-local": spec("ornith", fallback=["free-glm"]),
            "free-glm": spec(
                "z-ai/glm-5.3:free", provider=Provider.cloud, fallback=["nemotron"]
            ),
            "nemotron": spec(
                "nvidia/nemotron-3.5-lightning:free",
                provider=Provider.cloud,
                fallback=["supervisor-local"],
            ),
        },
    )
    chain = ModelRouter(cfg, probe=lambda s: True).chain("supervisor")
    assert [(s.provider, s.model) for s in chain] == [
        (Provider.llm_stack, "qwen3-14b"),
        (Provider.llm_stack, "ornith"),
        (Provider.cloud, "z-ai/glm-5.3:free"),
        (Provider.cloud, "nvidia/nemotron-3.5-lightning:free"),
    ]


def test_planner_prompt_lists_model_routes_and_free_models(monkeypatch):
    captured = {}

    def fake_invoke(role, cfg, messages, **kwargs):
        captured["role"] = role
        captured["system"] = messages[0].content
        return AIMessage("1. ops: check services")

    monkeypatch.setattr(planner, "invoke_with_resilience", fake_invoke)
    cfg = AppConfig(
        staff={
            "planner": StaffSpec(mission="plan", model_role="planner"),
            "ops": StaffSpec(mission="ops", model_role="ops"),
        },
        models=ModelsConfig(
            default_role="ops",
            roles={
                "planner": ModelSpec(
                    provider=Provider.llm_stack, model="ornith", base_url="http://x"
                ),
                "ops": ModelSpec(
                    provider=Provider.llm_stack, model="ornith", base_url="http://x"
                ),
                "free-glm": ModelSpec(
                    provider=Provider.cloud,
                    model="z-ai/glm-5.3:free",
                    base_url="http://x",
                ),
                "subq": ModelSpec(
                    provider=Provider.cloud,
                    model="big-pickle",
                    base_url="http://x",
                    capabilities={"cost_tier": 1},
                ),
            },
        ),
        permissions=PermissionsConfig(roles={"planner": PermissionSet()}),
        service=ServiceConfig(),
    )

    out = planner.planner_node(
        {"messages": [HumanMessage("plan the work")]},
        {"configurable": {"app_config": cfg}},
    )

    prompt = captured["system"]
    assert captured["role"] == "planner"
    assert "free-glm: cloud/z-ai/glm-5.3:free (cost_tier=0" in prompt
    assert "subq: cloud/big-pickle (cost_tier=1" in prompt
    assert "planner: planner (cost_tier=0)" in prompt
    assert "Never plan paid cloud usage" in prompt
    assert out["result"] == "1. ops: check services"


def test_local_staff_roles_fall_back_to_free_chain():
    """When llm-stack is asleep/unloaded, staff must fail over to free models.

    Regression for jobs e0ef91106acc / 89a35abe6e82: ops had no fallback, so a
    node-b outage surfaced as 'no model endpoint available for role ops' while
    the supervisor could fall back to free-glm.
    """
    cfg = load_config(CONFIG_DIR)
    for role in ("ops", "researcher", "drafter", "executor", "reviewer"):
        assert "supervisor-local" in (cfg.models.roles[role].fallback or []), role
    router = ModelRouter(cfg.models, probe=lambda s: False)
    env = {"OPENROUTER_API_KEY": "test", "OPENCODE_API_KEY": "test"}
    chain = router.chain("ops", env=env)
    # supervisor-local aliases the same llm-stack ornith endpoint (deduped), then
    # the free OpenRouter ladder, then the OpenCode Go tier.
    assert [(s.provider, s.model) for s in chain] == [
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


def test_ops_may_run_wakecore_on_node_a():
    """ops is allowed to run the node-a wakecore command (wake node-b)."""
    import subprocess

    from staffd.tools import fleet

    cfg = load_config(CONFIG_DIR)
    assert "wakecore" in cfg.permissions.roles["ops"].fleet.shell_allow
    fleet.configure_fleet(cfg.permissions.hosts)
    fleet.configure_permissions(cfg.permissions)
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="woke", stderr="")

    assert fleet.fleet_exec("node-a", "wakecore", "ops", runner=runner) == "woke"
    assert calls[0][-2] == "x-nch@192.168.1.10"
    assert calls[0][-1] == "wakecore"
