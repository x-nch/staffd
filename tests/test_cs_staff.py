"""CS pod staff: customer usage tool, config wiring, local-only routing, permissions, MCP."""

import json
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
from staffd.staff import cs, eng
from staffd.tools import shell, workspace
from staffd.tools.customer_usage import customer_usage

CONFIG_DIR = Path(__file__).parents[1] / "config"

CS_ROLES = (
    "onboarding",
    "support",
    "health_upsell",
)

EXPECTED_MISSIONS = {
    "onboarding": "Build onboarding checklists and first-week messages for new customers.",
    "support": "Triage support mail, draft replies and log ticket activity.",
    "health_upsell": "Score customer health from usage data and suggest upsell/care actions.",
}

SAMPLE_CUSTOMERS = {
    "customers": [
        {
            "company_id": "zeta",
            "plan": "pro",
            "mrr_usd": 900.0,
            "active_users_30d": 30,
            "tickets_30d": 1,
            "last_seen": "2026-12-22",
            "notes": "",
        },
        {
            "company_id": "acme",
            "plan": "starter",
            "mrr_usd": 500.0,
            "active_users_30d": 12,
            "tickets_30d": 2,
            "last_seen": "2026-12-20",
            "notes": "",
        },
        {
            "company_id": "beta",
            "plan": "growth",
            "mrr_usd": 1500.0,
            "active_users_30d": 55,
            "tickets_30d": 4,
            "last_seen": "2026-12-24",
            "notes": "",
        },
    ]
}


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _make_cfg() -> AppConfig:
    roles = {
        role: ModelSpec(provider=Provider.llm_stack, model="m", base_url="http://x")
        for role in CS_ROLES
    }
    return AppConfig(
        staff={role: StaffSpec(mission=role, model_role=role) for role in CS_ROLES},
        models=ModelsConfig(default_role="health_upsell", roles=roles),
        permissions=PermissionsConfig(
            roles={
                role: PermissionSet(shell_allow=["echo *", "git status*"])
                for role in CS_ROLES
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


def _write_usage(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "customer_usage.json"
    path.write_text(content)
    return path


def test_customer_usage_missing_file_returns_note(tmp_path, monkeypatch):
    monkeypatch.setenv("STAFFD_CUSTOMER_USAGE_PATH", str(tmp_path / "missing.json"))
    out = json.loads(customer_usage.invoke({}))
    assert out == {"customers": [], "note": "customer_usage.json not found"}


def test_customer_usage_returns_customers_sorted(tmp_path, monkeypatch):
    path = _write_usage(
        tmp_path,
        json.dumps(
            {"customers": [*SAMPLE_CUSTOMERS["customers"], "not-a-dict", 42]}
        ),
    )
    monkeypatch.setenv("STAFFD_CUSTOMER_USAGE_PATH", str(path))
    out = json.loads(customer_usage.invoke({}))
    assert [c["company_id"] for c in out["customers"]] == ["acme", "beta", "zeta"]
    assert "note" not in out


def test_customer_usage_filters_by_company_id_case_insensitive(tmp_path, monkeypatch):
    path = _write_usage(tmp_path, json.dumps(SAMPLE_CUSTOMERS))
    monkeypatch.setenv("STAFFD_CUSTOMER_USAGE_PATH", str(path))
    out = json.loads(customer_usage.invoke({"company_id": "ACME"}))
    assert [c["company_id"] for c in out["customers"]] == ["acme"]
    assert out["customers"][0]["mrr_usd"] == 500.0

    missing = json.loads(customer_usage.invoke({"company_id": "nope"}))
    assert missing == {"customers": [], "note": "no usage record for nope"}


def test_customer_usage_invalid_json_returns_note(tmp_path, monkeypatch):
    path = _write_usage(tmp_path, "{not json")
    monkeypatch.setenv("STAFFD_CUSTOMER_USAGE_PATH", str(path))
    out = json.loads(customer_usage.invoke({}))
    assert out == {"customers": [], "note": "customer_usage.json is not valid JSON"}


def test_customer_usage_never_raises_on_odd_payload(tmp_path, monkeypatch):
    path = _write_usage(tmp_path, json.dumps(["not", "an", "object"]))
    monkeypatch.setenv("STAFFD_CUSTOMER_USAGE_PATH", str(path))
    raw = customer_usage.invoke({"company_id": "acme"})
    assert isinstance(raw, str)
    assert json.loads(raw) == {
        "customers": [],
        "note": "no usage record for acme",
    }


def test_real_config_has_cs_staff_models_and_pod_members():
    cfg = load_config(CONFIG_DIR)
    assert cs.CS_ROLES == CS_ROLES
    for role in CS_ROLES:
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
    assert set(cfg.pods.pods["cs_pod"].members) == set(CS_ROLES)
    assert cfg.pods.pods["cs_pod"].members == list(CS_ROLES)
    assert cfg.pods.pods["cs_pod"].pipeline == "cs"


def test_real_config_cs_roles_route_local_only():
    cfg = load_config(CONFIG_DIR)
    router = ModelRouter(cfg.models, probe=lambda spec: True)
    for role in CS_ROLES:
        chain = router.chain(role)
        assert chain, role
        assert all(spec.provider is Provider.llm_stack for spec in chain), role
        assert all(spec.provider.value != "cloud" for spec in chain), role


def test_real_config_cs_toolsets():
    data = yaml.safe_load((CONFIG_DIR / "toolsets.yaml").read_text())
    toolsets = data["toolsets"]
    assert "customer_usage" in toolsets
    assert toolsets["customer_usage"]["python"] == [
        "staffd.tools.customer_usage:customer_usage"
    ]
    assignments = data["agents"]["roles"]
    for role in CS_ROLES:
        assert "crm" in assignments[role], role
    assert "customer_usage" in assignments["health_upsell"]
    assert "customer_usage" not in assignments["onboarding"]
    assert "customer_usage" not in assignments["support"]


def test_real_config_cs_permissions():
    cfg = load_config(CONFIG_DIR)
    for role in CS_ROLES:
        policy = cfg.permissions.roles[role]
        assert policy.external == []
        roots = [str(p) for p in policy.write_roots]
        assert any(r.endswith("/.xnch/chief-of-staff/drafts") for r in roots), role
        assert any(r.endswith("/.xnch/chief-of-staff/briefings") for r in roots), role
        assert "git status*" in policy.shell_allow
        assert "cat /Users/xnch/.xnch/chief-of-staff/*" in policy.shell_allow
        assert policy.fleet.shell_allow == []
        assert role not in cfg.permissions.hosts.roles


@pytest.mark.parametrize("role", ["onboarding", "support"])
def test_onboarding_and_support_prompts_list_gmail_and_calendar(monkeypatch, role):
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

    def fake_invoke(role_, cfg, messages, **kwargs):
        calls.append([str(m.content) for m in messages])
        return model.invoke(messages)

    monkeypatch.setattr(eng, "invoke_with_resilience", fake_invoke)

    node = getattr(cs, f"{role}_node")
    out = node(
        {"messages": [HumanMessage("work on this customer")]},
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
    assert f"'role' must be '{role}'" in out["result"]


def test_support_node_runs_readonly_gmail_search(monkeypatch):
    @tool
    def gmail__search_emails(query: str) -> str:
        """Search Gmail messages."""
        return f"messages for {query}"

    model = _scripted(
        [
            '{"tool": "gmail__search_emails", "args": {"query": "support"}}',
            "SUPPORT: 1 thread triaged",
        ]
    )
    monkeypatch.setattr(
        eng,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = cs.support_node(
        {"messages": [HumanMessage("triage support mail")]},
        {
            "configurable": {
                "app_config": _make_cfg(),
                "mcp_tools": {"gmail__search_emails": gmail__search_emails},
            }
        },
    )

    assert out["result"] == "SUPPORT: 1 thread triaged"
    assert any(
        isinstance(m, HumanMessage) and "Tool result: messages for support" in m.content
        for m in out["messages"]
    )


def test_health_upsell_prompt_lists_customer_usage_and_rejects_foreign_role(
    monkeypatch,
):
    calls: list[list[str]] = []
    bad = '{"tool": "run_shell", "args": {"command": "ls", "role": "ops"}}'
    model = _scripted([bad, bad])

    def fake_invoke(role, cfg, messages, **kwargs):
        calls.append([str(m.content) for m in messages])
        return model.invoke(messages)

    monkeypatch.setattr(eng, "invoke_with_resilience", fake_invoke)

    out = cs.health_upsell_node(
        {"messages": [HumanMessage("score customer health")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    prompt = calls[0][0]
    assert "customer_usage" in prompt
    assert out["result"].startswith("invalid tool call:")
    assert "'role' must be 'health_upsell'" in out["result"]


def test_health_upsell_node_can_call_customer_usage_tool(tmp_path, monkeypatch):
    path = _write_usage(tmp_path, json.dumps(SAMPLE_CUSTOMERS))
    monkeypatch.setenv("STAFFD_CUSTOMER_USAGE_PATH", str(path))
    model = _scripted(
        [
            '{"tool": "customer_usage", "args": {"company_id": "acme"}}',
            "HEALTH: drafts/health-acme.md",
        ]
    )
    monkeypatch.setattr(
        eng,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = cs.health_upsell_node(
        {"messages": [HumanMessage("score acme")]},
        {
            "configurable": {
                "app_config": _make_cfg(),
                "toolset_tools": {
                    "health_upsell": {"customer_usage": customer_usage}
                },
            }
        },
    )

    assert out["result"] == "HEALTH: drafts/health-acme.md"
    results = [
        str(m.content)
        for m in out["messages"]
        if isinstance(m, HumanMessage) and str(m.content).startswith("Tool result:")
    ]
    assert results
    payload = json.loads(results[0].removeprefix("Tool result: "))
    assert [c["company_id"] for c in payload["customers"]] == ["acme"]


def test_cs_prompts_have_safety_rules():
    for role in CS_ROLES:
        prompt = getattr(cs, f"{role.upper()}_PROMPT")
        assert (
            "LinkedIn is read-only forever: never send LinkedIn messages or "
            "connection requests; never call linkedin_send_message or "
            "linkedin_connect_with_person"
        ) in prompt
        assert "never commit or push git changes" in prompt
        assert "never print or store secrets" in prompt
        assert "never copy full email bodies into drafts" in prompt
        assert "local-only models" in prompt
    for role in ("onboarding", "support"):
        prompt = getattr(cs, f"{role.upper()}_PROMPT")
        assert "staffd parks them for human approval automatically" in prompt
    assert "NO DATA:" in cs.HEALTH_UPSELL_PROMPT
    assert "HEALTH:" in cs.HEALTH_UPSELL_PROMPT


def test_build_graph_with_real_config_includes_cs_nodes():
    cfg = load_config(CONFIG_DIR)
    graph = build_graph(cfg, InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    for role in CS_ROLES:
        assert role in nodes
    assert "cs_pod" in nodes
