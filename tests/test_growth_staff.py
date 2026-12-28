"""Growth pod staff: config wiring, permissions, MCP filter, brand_guard verdicts."""

from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from staffd.config import (
    AppConfig,
    ModelsConfig,
    ModelSpec,
    OpencodeConfig,
    PermissionsConfig,
    PermissionSet,
    Provider,
    ServiceConfig,
    StaffSpec,
    load_config,
)
from staffd.graph import build_graph
from staffd.staff import eng, growth
from staffd.tools import shell, workspace

CONFIG_DIR = Path(__file__).parents[1] / "config"

GROWTH_ROLES = (
    "market_intel",
    "seo_docs",
    "media",
    "brand_guard",
    "social",
    "growth_paid",
)

EXPECTED_MISSIONS = {
    "market_intel": "Research markets, competitors, pricing and trends with cited sources.",
    "seo_docs": "Draft SEO and documentation content from market intel; never publish.",
    "media": "Write video, audio and visual scripts or asset briefs; never render heavy media.",
    "brand_guard": "Gate drafts for brand voice and factual consistency; verdict PASS or FAIL.",
    "social": "Draft social and community posts for human review; never post or message.",
    "growth_paid": "Analyse conversion and paid growth; draft campaigns; never touch ad accounts.",
}


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _patch_invoke(monkeypatch, responses: list[str]) -> None:
    model = _scripted(responses)
    monkeypatch.setattr(
        eng,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )


def _make_cfg() -> AppConfig:
    roles = {
        role: ModelSpec(provider=Provider.llm_stack, model="m", base_url="http://x")
        for role in GROWTH_ROLES
    }
    return AppConfig(
        staff={role: StaffSpec(mission=role, model_role=role) for role in GROWTH_ROLES},
        models=ModelsConfig(default_role="market_intel", roles=roles),
        permissions=PermissionsConfig(
            roles={
                role: PermissionSet(shell_allow=["echo *", "git status*"])
                for role in GROWTH_ROLES
            }
        ),
        service=ServiceConfig(),
        opencode=OpencodeConfig(agents=[], timeout_s=30),
    )


@pytest.fixture(autouse=True)
def _restore_tool_state():
    saved = (shell._permissions, workspace._permissions)
    yield
    shell._permissions, workspace._permissions = saved


def test_real_config_has_growth_staff_models_and_pod_members():
    cfg = load_config(CONFIG_DIR)
    assert growth.GROWTH_ROLES == GROWTH_ROLES
    for role in GROWTH_ROLES:
        assert role in cfg.staff
        assert cfg.staff[role].model_role == role
        assert cfg.staff[role].mission == EXPECTED_MISSIONS[role]
        assert role in cfg.models.roles
        spec = cfg.models.roles[role]
        if role in ("seo_docs", "media", "social"):
            # GLM-primary draft roles (promoted in WP1)
            assert spec.provider is Provider.cloud
            assert spec.model == "z-ai/glm-5.3:free"
            assert spec.base_url == "https://openrouter.ai/api/v1"
            assert spec.api_key_env == "OPENROUTER_API_KEY"
            assert spec.fallback == ["supervisor-local"]
            assert spec.capabilities.context_limit == 131072
            assert spec.capabilities.max_prompt_chars == 48000
            assert spec.capabilities.cost_tier == 0
            assert spec.requires.min_context == 8192
        elif role in ("market_intel", "growth_paid"):
            # unchanged: llm-stack/ornith with free-glm fallback
            assert spec.provider is Provider.llm_stack
            assert spec.model == "ornith"
            assert spec.base_url == "http://127.0.0.1:8765"
            assert spec.api_key_env is None
            assert spec.capabilities.native_tools is False
            assert spec.capabilities.context_limit == 65536
            assert spec.capabilities.max_prompt_chars == 48000
            assert spec.capabilities.cost_tier == 0
            if role == "brand_guard":
                assert spec.fallback == ["supervisor-local"]
            else:
                assert spec.fallback == ["free-glm", "supervisor-local"]
        else:
            # fallback for any other growth role addition
            assert spec.provider is Provider.llm_stack
            assert spec.model == "ornith"
            assert spec.base_url == "http://127.0.0.1:8765"
            assert spec.api_key_env is None
            assert spec.capabilities.native_tools is False
            assert spec.capabilities.context_limit == 65536
            assert spec.capabilities.max_prompt_chars == 48000
            assert spec.capabilities.cost_tier == 0
            if role == "brand_guard":
                assert spec.fallback == ["supervisor-local"]
            else:
                assert spec.fallback == ["free-glm", "supervisor-local"]
        assert spec.requires.min_context == 8192
    assert set(cfg.pods.pods["growth_pod"].members) == set(GROWTH_ROLES)
    assert cfg.pods.pods["growth_pod"].members == list(GROWTH_ROLES)


def test_real_config_growth_permissions():
    cfg = load_config(CONFIG_DIR)
    for role in GROWTH_ROLES:
        policy = cfg.permissions.roles[role]
        assert policy.external == []
        roots = [str(p) for p in policy.write_roots]
        assert any(r.endswith("/.xnch/chief-of-staff/drafts") for r in roots), role
        assert any(r.endswith("/.xnch/chief-of-staff/briefings") for r in roots), role
        assert "git status*" in policy.shell_allow
        assert "cat /Users/xnch/.xnch/chief-of-staff/*" in policy.shell_allow
        assert (
            "cat /Users/xnch/.agents/skills/xnch-blog-publisher/*"
            in policy.shell_allow
        )


def test_market_intel_node_runs_mcp_tool_and_filters_servers(monkeypatch):
    @tool
    def ddg__search(query: str) -> str:
        """Search the web with DuckDuckGo."""
        return f"results for {query}"

    @tool
    def fetch__fetch(url: str) -> str:
        """Fetch a URL."""
        return f"fetched {url}"

    @tool
    def gmail__send_email(to: str, body: str) -> str:
        """Send an email."""
        return "sent"

    calls: list[list[str]] = []
    model = _scripted(
        [
            '{"tool": "ddg__search", "args": {"query": "x"}}',
            "INTEL: drafts/intel-demo.md",
        ]
    )

    def fake_invoke(role, cfg, messages, **kwargs):
        calls.append([str(m.content) for m in messages])
        return model.invoke(messages)

    monkeypatch.setattr(eng, "invoke_with_resilience", fake_invoke)

    out = growth.market_intel_node(
        {"messages": [HumanMessage("research x")]},
        {
            "configurable": {
                "app_config": _make_cfg(),
                "mcp_tools": {
                    "ddg__search": ddg__search,
                    "fetch__fetch": fetch__fetch,
                    "gmail__send_email": gmail__send_email,
                },
            }
        },
    )

    assert out["result"] == "INTEL: drafts/intel-demo.md"
    assert any(
        isinstance(m, HumanMessage) and "Tool result: results for x" in m.content
        for m in out["messages"]
    )
    assert len(calls) == 2
    assert "ddg__search" in calls[1][0]
    assert "fetch__fetch" in calls[1][0]
    assert "gmail__" not in calls[1][0]


def test_brand_guard_node_sets_brand_status(monkeypatch):
    _patch_invoke(monkeypatch, ["**PASS:** voice and facts match cited sources"])
    out = growth.brand_guard_node(
        {"messages": [HumanMessage("review drafts")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["brand_status"] == "pass"

    _patch_invoke(monkeypatch, ["FAIL: mismatch in drafts/seo-demo.md"])
    out = growth.brand_guard_node(
        {"messages": [HumanMessage("review drafts")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["brand_status"] == "fail"

    _patch_invoke(monkeypatch, ["The drafts look mostly fine to me"])
    out = growth.brand_guard_node(
        {"messages": [HumanMessage("review drafts")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["brand_status"] == "fail"


def test_growth_node_rejects_foreign_role(monkeypatch):
    shell.configure_permissions(
        PermissionsConfig(
            roles={"market_intel": PermissionSet(shell_allow=["echo *"])}
        )
    )
    bad = '{"tool": "run_shell", "args": {"command": "echo hi", "role": "ops"}}'
    _patch_invoke(monkeypatch, [bad, bad])

    out = growth.market_intel_node(
        {"messages": [HumanMessage("research x")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "'role' must be 'market_intel'" in out["result"]


def test_build_graph_with_real_config_includes_growth_nodes():
    cfg = load_config(CONFIG_DIR)
    graph = build_graph(cfg, InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    for role in GROWTH_ROLES:
        assert role in nodes
    assert "growth_pod" in nodes
