"""Revenue pod staff: config wiring, local-only routing, permissions, MCP filter."""

from pathlib import Path

import pytest
import yaml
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
from staffd.routing import ModelRouter
from staffd.staff import eng, revenue
from staffd.tools import shell, workspace

CONFIG_DIR = Path(__file__).parents[1] / "config"

REVENUE_ROLES = (
    "intent_miner",
    "persona_researcher",
    "partner_affiliate",
    "personalizer",
    "sdr",
    "deal_copilot",
)

EXPECTED_MISSIONS = {
    "intent_miner": (
        "Find buying-intent signals (hiring, funding, tech stack) and record them in "
        "the CRM."
    ),
    "persona_researcher": (
        "Research prospects from public sources and produce persona notes."
    ),
    "partner_affiliate": (
        "Find ecosystem, affiliate, influencer and investor partners; draft approaches."
    ),
    "personalizer": (
        "Draft hyper-personalized outreach for human approval; never send."
    ),
    "sdr": (
        "Triage inbound, draft replies, propose calendar slots and log CRM activity."
    ),
    "deal_copilot": (
        "Support enterprise deals with demo plans, ROI models and redline notes."
    ),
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
        for role in REVENUE_ROLES
    }
    return AppConfig(
        staff={role: StaffSpec(mission=role, model_role=role) for role in REVENUE_ROLES},
        models=ModelsConfig(default_role="intent_miner", roles=roles),
        permissions=PermissionsConfig(
            roles={
                role: PermissionSet(shell_allow=["echo *", "git status*"])
                for role in REVENUE_ROLES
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


def test_real_config_has_revenue_staff_models_and_pod_members():
    cfg = load_config(CONFIG_DIR)
    assert revenue.REVENUE_ROLES == REVENUE_ROLES
    for role in REVENUE_ROLES:
        assert role in cfg.staff
        assert cfg.staff[role].model_role == role
        assert cfg.staff[role].mission == EXPECTED_MISSIONS[role]
        assert role in cfg.models.roles
        spec = cfg.models.roles[role]
        assert spec.provider is Provider.llm_stack
        assert spec.model == "ornith"
        assert spec.base_url == "http://127.0.0.1:8765"
        assert spec.api_key_env is None
        assert spec.capabilities.native_tools is False
        assert spec.capabilities.context_limit == 65536
        assert spec.capabilities.max_prompt_chars == 48000
        assert spec.capabilities.cost_tier == 0
        assert spec.fallback == ["supervisor-local"]
        assert spec.requires.min_context == 8192
        assert spec.requires.local_only is True
    assert set(cfg.pods.pods["revenue_pod"].members) == set(REVENUE_ROLES)
    assert cfg.pods.pods["revenue_pod"].members == list(REVENUE_ROLES)


def test_real_config_revenue_roles_route_local_only():
    cfg = load_config(CONFIG_DIR)
    router = ModelRouter(cfg.models, probe=lambda spec: True)
    for role in REVENUE_ROLES:
        chain = router.chain(role)
        assert chain, role
        assert all(spec.provider is Provider.llm_stack for spec in chain), role
        assert all(spec.provider.value != "cloud" for spec in chain), role


def test_real_config_revenue_toolsets():
    data = yaml.safe_load((CONFIG_DIR / "toolsets.yaml").read_text())
    assignments = data["agents"]["roles"]
    for role in REVENUE_ROLES:
        assert "crm" in assignments[role], role
        if role == "sdr":
            assert "research" not in assignments[role]
        else:
            assert "research" in assignments[role], role


def test_real_config_revenue_permissions():
    cfg = load_config(CONFIG_DIR)
    for role in REVENUE_ROLES:
        policy = cfg.permissions.roles[role]
        assert policy.external == []
        roots = [str(p) for p in policy.write_roots]
        assert any(r.endswith("/.xnch/chief-of-staff/drafts") for r in roots), role
        assert any(r.endswith("/.xnch/chief-of-staff/briefings") for r in roots), role
        assert "git status*" in policy.shell_allow
        assert "cat /Users/xnch/.xnch/chief-of-staff/*" in policy.shell_allow
        assert policy.fleet.shell_allow == []
        assert role not in cfg.permissions.hosts.roles


def test_intent_miner_node_runs_mcp_tool_and_filters_servers(monkeypatch):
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

    out = revenue.intent_miner_node(
        {"messages": [HumanMessage("find signals for x")]},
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


def test_sdr_node_prompt_lists_gmail_and_calendar_and_rejects_foreign_role(monkeypatch):
    @tool
    def gmail__search_emails(query: str) -> str:
        """Search Gmail messages."""
        return f"messages for {query}"

    @tool
    def gmail__send_email(to: str, body: str) -> str:
        """Send an email."""
        return "sent"

    @tool
    def calendar__list_events(start: str) -> str:
        """List calendar events."""
        return f"events from {start}"

    calls: list[list[str]] = []
    bad = '{"tool": "run_shell", "args": {"command": "echo hi", "role": "ops"}}'
    model = _scripted([bad, bad])

    def fake_invoke(role, cfg, messages, **kwargs):
        calls.append([str(m.content) for m in messages])
        return model.invoke(messages)

    monkeypatch.setattr(eng, "invoke_with_resilience", fake_invoke)

    out = revenue.sdr_node(
        {"messages": [HumanMessage("triage inbox")]},
        {
            "configurable": {
                "app_config": _make_cfg(),
                "mcp_tools": {
                    "gmail__search_emails": gmail__search_emails,
                    "gmail__send_email": gmail__send_email,
                    "calendar__list_events": calendar__list_events,
                },
            }
        },
    )

    prompt = calls[0][0]
    assert "gmail__search_emails" in prompt
    assert "gmail__send_email" in prompt
    assert "calendar__list_events" in prompt
    assert out["result"].startswith("invalid tool call:")
    assert "'role' must be 'sdr'" in out["result"]


def test_revenue_nodes_never_call_linkedin_and_never_send():
    for role in REVENUE_ROLES:
        prompt = getattr(revenue, f"{role.upper()}_PROMPT")
        assert (
            "LinkedIn is read-only forever: never send LinkedIn messages or "
            "connection requests; never call linkedin_send_message or "
            "linkedin_connect_with_person"
        ) in prompt
        assert "never commit or push git changes" in prompt
        assert "never print or store secrets" in prompt
    assert "Never send, post or message anything" in revenue.PERSONALIZER_PROMPT
    assert "staffd parks them for human approval automatically" in revenue.SDR_PROMPT


def test_build_graph_with_real_config_includes_revenue_nodes():
    cfg = load_config(CONFIG_DIR)
    graph = build_graph(cfg, InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    for role in REVENUE_ROLES:
        assert role in nodes
    assert "revenue_pod" in nodes


def test_permissions_foreign_role_rejected(monkeypatch):
    shell.configure_permissions(
        PermissionsConfig(roles={"intent_miner": PermissionSet(shell_allow=["echo *"])})
    )
    bad = '{"tool": "run_shell", "args": {"command": "echo hi", "role": "ops"}}'
    _patch_invoke(monkeypatch, [bad, bad])

    out = revenue.intent_miner_node(
        {"messages": [HumanMessage("find signals")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "'role' must be 'intent_miner'" in out["result"]
