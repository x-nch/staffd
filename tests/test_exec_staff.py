"""Executive staff (strategist, finops, compliance): config, routing, permissions, nodes."""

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
from staffd.staff import eng
from staffd.staff import exec as exec_staff
from staffd.tools import shell, workspace

CONFIG_DIR = Path(__file__).parents[1] / "config"

EXEC_ROLES = ("strategist", "finops", "compliance")

EXPECTED_MISSIONS = {
    "strategist": "Decompose goals into OKRs, priorities and resource allocation.",
    "finops": (
        "Measure model spend, explain burn and recommend budget or routing changes."
    ),
    "compliance": "Gate outbound content for secrets, PII, policy and factual claims.",
}

EXPECTED_SHELL_ALLOW = {
    "git status*",
    "git log --oneline*",
    "git diff*",
    "ls *",
    "cat /Users/xnch/.xnch/chief-of-staff/*",
    "cat /Users/xnch/.xnch/chief-of-staff/tasks.md",
    "cat /Users/xnch/.xnch/chief-of-staff/commitments.md",
    "cat /Users/xnch/.xnch/chief-of-staff/inbox.md",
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
        for role in EXEC_ROLES
    }
    return AppConfig(
        staff={role: StaffSpec(mission=role, model_role=role) for role in EXEC_ROLES},
        models=ModelsConfig(default_role="strategist", roles=roles),
        permissions=PermissionsConfig(
            roles={
                role: PermissionSet(shell_allow=["echo *", "git status*"])
                for role in EXEC_ROLES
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


def test_real_config_has_exec_staff_models_and_direct_staff():
    cfg = load_config(CONFIG_DIR)
    assert exec_staff.EXEC_ROLES == EXEC_ROLES
    for role in EXEC_ROLES:
        assert role in cfg.staff
        assert cfg.staff[role].model_role == role
        assert cfg.staff[role].mission == EXPECTED_MISSIONS[role]
        assert role in cfg.models.roles
        spec = cfg.models.roles[role]
        assert spec.provider is Provider.llm_stack
        assert spec.model == "qwen3-14b"
        assert spec.base_url == "http://127.0.0.1:8765"
        assert spec.api_key_env is None
        assert spec.capabilities.native_tools is False
        assert spec.capabilities.context_limit == 65536
        assert spec.capabilities.max_prompt_chars == 48000
        assert spec.capabilities.cost_tier == 0
        assert spec.fallback == ["supervisor-local"]
        assert spec.requires.min_context == 8192
        assert spec.requires.local_only is True
        for pod in cfg.pods.pods.values():
            assert role not in pod.members


def test_real_config_exec_roles_route_local_only():
    cfg = load_config(CONFIG_DIR)
    router = ModelRouter(cfg.models, probe=lambda spec: True)
    for role in EXEC_ROLES:
        chain = router.chain(role)
        assert chain, role
        assert all(spec.provider is Provider.llm_stack for spec in chain), role
        assert all(spec.provider.value != "cloud" for spec in chain), role


def test_real_config_exec_permissions():
    cfg = load_config(CONFIG_DIR)
    for role in EXEC_ROLES:
        policy = cfg.permissions.roles[role]
        assert policy.external == []
        assert set(policy.shell_allow) == EXPECTED_SHELL_ALLOW
        roots = [str(p) for p in policy.write_roots]
        assert any(r.endswith("/.xnch/chief-of-staff/drafts") for r in roots), role
        assert any(r.endswith("/.xnch/chief-of-staff/briefings") for r in roots), role
        assert policy.fleet.shell_allow == []
        assert role not in cfg.permissions.hosts.roles


def test_real_config_exec_toolsets():
    data = yaml.safe_load((CONFIG_DIR / "toolsets.yaml").read_text())
    assignments = data["agents"]["roles"]
    assert set(assignments["strategist"]) == {"spend", "crm", "research"}
    assert set(assignments["finops"]) == {"spend", "openrouter"}
    assert assignments.get("compliance", []) == []


def test_compliance_node_sets_compliance_status(monkeypatch):
    _patch_invoke(monkeypatch, ["**PASS:** clean"])
    out = exec_staff.compliance_node(
        {"messages": [HumanMessage("review drafts")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["compliance_status"] == "pass"

    _patch_invoke(monkeypatch, ["FAIL: secret in draft"])
    out = exec_staff.compliance_node(
        {"messages": [HumanMessage("review drafts")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["compliance_status"] == "fail"

    _patch_invoke(monkeypatch, ["The drafts look mostly fine to me"])
    out = exec_staff.compliance_node(
        {"messages": [HumanMessage("review drafts")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["compliance_status"] == "fail"


def test_strategist_node_rejects_foreign_role(monkeypatch):
    shell.configure_permissions(
        PermissionsConfig(
            roles={role: PermissionSet(shell_allow=["echo *"]) for role in EXEC_ROLES}
        )
    )
    bad = '{"tool": "run_shell", "args": {"command": "echo hi", "role": "ops"}}'
    _patch_invoke(monkeypatch, [bad, bad])

    out = exec_staff.strategist_node(
        {"messages": [HumanMessage("plan the quarter")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "'role' must be 'strategist'" in out["result"]


def test_finops_node_can_call_spend_summary_tool(monkeypatch):
    @tool
    def spend_summary() -> str:
        """Return today's model spend summary."""
        return '{"today_usd": 0.12, "month_usd": 1.5}'

    calls: list[list[str]] = []
    model = _scripted(
        [
            '{"tool": "spend_summary", "args": {}}',
            "FINOPS: drafts/finops-2026-12-26.md",
        ]
    )

    def fake_invoke(role, cfg, messages, **kwargs):
        calls.append([str(m.content) for m in messages])
        return model.invoke(messages)

    monkeypatch.setattr(eng, "invoke_with_resilience", fake_invoke)

    out = exec_staff.finops_node(
        {"messages": [HumanMessage("measure model spend")]},
        {
            "configurable": {
                "app_config": _make_cfg(),
                "toolset_tools": {"finops": {"spend_summary": spend_summary}},
            }
        },
    )

    assert out["result"] == "FINOPS: drafts/finops-2026-12-26.md"
    assert any(
        isinstance(m, HumanMessage)
        and "Tool result: " in m.content
        and '"today_usd": 0.12' in m.content
        for m in out["messages"]
    )
    assert len(calls) == 2
    assert "spend_summary" in calls[0][0]
    assert "spend_summary" in calls[1][0]


def test_build_graph_with_real_config_includes_exec_nodes():
    cfg = load_config(CONFIG_DIR)
    graph = build_graph(cfg, InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    for role in EXEC_ROLES:
        assert role in nodes
