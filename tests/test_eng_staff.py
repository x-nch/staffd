"""Engineering pod staff: config wiring, validation, status wrappers, builder gating."""

from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from staffd.config import (
    AppConfig,
    FleetHost,
    FleetTarget,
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
from staffd.staff import eng
from staffd.tools import fleet, shell, workspace
from staffd.tools import opencode_dispatch as opencode_mod

CONFIG_DIR = Path(__file__).parents[1] / "config"

ENG_ROLES = ("architect", "frontend", "backend", "ml_prompt", "qa", "secops", "sre")

EXPECTED_MISSIONS = {
    "architect": (
        "Turn an engineering request into a spec with affected files, contracts and "
        "acceptance tests."
    ),
    "frontend": "Implement and verify the frontend slice of an engineering spec.",
    "backend": "Implement and verify the backend slice of an engineering spec.",
    "ml_prompt": (
        "Implement and verify the ML/prompt/model-routing slice of an engineering spec."
    ),
    "qa": "Run acceptance tests locally or on node-a and report PASS or FAIL with evidence.",
    "secops": "Review changes read-only for security and secret leaks; no external pentest.",
    "sre": "Verify runtime readiness and request approval-gated service restarts.",
}

COMMON_SHELL_ALLOW = [
    "git status*",
    "git log --oneline*",
    "git diff*",
    "ls *",
    "df -h*",
    "ps aux*",
    "launchctl list*",
    "cat /Users/xnch/xnchSystems/staffd/src/*",
    "cat /Users/xnch/xnchSystems/staffd/tests/*",
    "cat /Users/xnch/xnchSystems/staffd/config/*",
    "cat /Users/xnch/xnchSystems/staffd/README.md",
    "cat /Users/xnch/.xnch/chief-of-staff/*",
    "cat /Users/xnch/.config/opencode/agents/*",
    "cat /Users/xnch/.config/opencode/opencode.json",
    "/Users/xnch/xnchSystems/staffd/.venv/bin/pytest*",
]

FLEET_ALLOW = [
    "df -h*",
    "uptime*",
    "free -h*",
    "systemctl status *",
    "docker ps*",
    "git status*",
]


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


def _make_cfg(opencode_agents: list[str] | None = None) -> AppConfig:
    roles = {
        role: ModelSpec(provider=Provider.llm_stack, model="m", base_url="http://x")
        for role in ENG_ROLES
    }
    return AppConfig(
        staff={role: StaffSpec(mission=role, model_role=role) for role in ENG_ROLES},
        models=ModelsConfig(default_role="architect", roles=roles),
        permissions=PermissionsConfig(
            roles={
                role: PermissionSet(shell_allow=["echo *", "git status*"])
                for role in ENG_ROLES
            }
        ),
        service=ServiceConfig(),
        opencode=OpencodeConfig(agents=opencode_agents or [], timeout_s=30),
    )


@pytest.fixture(autouse=True)
def _restore_tool_state():
    saved = (
        shell._permissions,
        workspace._permissions,
        fleet._fleet,
        fleet._permissions,
        opencode_mod._agents,
    )
    yield
    (
        shell._permissions,
        workspace._permissions,
        fleet._fleet,
        fleet._permissions,
        opencode_mod._agents,
    ) = saved


def test_real_config_has_eng_staff_models_and_pod_members():
    cfg = load_config(CONFIG_DIR)
    for role in ENG_ROLES:
        assert role in cfg.staff
        assert cfg.staff[role].model_role == role
        assert cfg.staff[role].mission == EXPECTED_MISSIONS[role]
        assert role in cfg.models.roles
        spec = cfg.models.roles[role]
        assert spec.provider is Provider.llm_stack
        assert spec.base_url == "http://127.0.0.1:8765"
        assert spec.api_key_env is None
        assert spec.capabilities.native_tools is False
        assert spec.capabilities.context_limit == 65536
        # 48k chars: long tool loops otherwise overflow 24k and the router
        # silently skips the local model for free OpenRouter fallbacks.
        assert spec.capabilities.max_prompt_chars == 48000
        assert spec.capabilities.cost_tier == 0
        assert spec.requires.min_context == 8192
    assert cfg.models.roles["architect"].model == "qwen3-14b"
    assert cfg.models.roles["architect"].fallback == ["supervisor-local"]
    for role in ENG_ROLES[1:]:
        assert cfg.models.roles[role].model == "ornith"
        assert cfg.models.roles[role].fallback == ["supervisor-local"]
    assert set(ENG_ROLES) <= set(cfg.pods.pods["eng_pod"].members)
    assert cfg.pods.pods["eng_pod"].members == [
        "architect",
        "frontend",
        "backend",
        "ml_prompt",
        "qa",
        "secops",
        "sre",
        "reviewer",
        "recon",
    ]


def test_real_config_eng_permissions():
    cfg = load_config(CONFIG_DIR)
    for role in ENG_ROLES:
        policy = cfg.permissions.roles[role]
        assert policy.external == []
        roots = [str(p) for p in policy.write_roots]
        assert any(r.endswith("/.xnch/chief-of-staff/drafts") for r in roots)
        assert any(r.endswith("/.xnch/chief-of-staff/briefings") for r in roots)
        for pattern in COMMON_SHELL_ALLOW:
            assert pattern in policy.shell_allow, (role, pattern)
    for role in ("qa", "sre"):
        policy = cfg.permissions.roles[role]
        assert "/Users/xnch/.xnch/chief-of-staff/bin/remote-build.sh *" in policy.shell_allow
        assert policy.fleet.shell_allow == FLEET_ALLOW
        assert cfg.permissions.hosts.roles[role] == ["node-a", "node-b"]
    for role in ("architect", "frontend", "backend", "ml_prompt", "secops"):
        assert "/Users/xnch/.xnch/chief-of-staff/bin/remote-build.sh *" not in (
            cfg.permissions.roles[role].shell_allow
        )
        assert cfg.permissions.roles[role].fleet.shell_allow == []
    assert "ruff*" in cfg.permissions.roles["secops"].shell_allow
    assert "/opt/homebrew/bin/ruff*" in cfg.permissions.roles["secops"].shell_allow
    for role in ENG_ROLES:
        if role != "secops":
            assert "ruff*" not in cfg.permissions.roles[role].shell_allow
    for role in ("ops", "executor", "fixer"):
        assert role in cfg.permissions.hosts.roles


def test_architect_node_runs_allow_listed_shell(monkeypatch):
    shell.configure_permissions(
        PermissionsConfig(roles={"architect": PermissionSet(shell_allow=["echo *"])})
    )
    tool_reply = (
        '{"tool": "run_shell", "args": {"command": "echo hello from architect", '
        '"role": "architect"}}'
    )
    _patch_invoke(monkeypatch, [tool_reply, "SPEC: drafts/eng-spec-demo.md; pytest -q"])

    out = eng.architect_node(
        {"messages": [HumanMessage("write the spec")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("SPEC:")
    assert any(
        isinstance(m, HumanMessage) and "hello from architect" in m.content
        for m in out["messages"]
    )


def test_architect_node_rejects_foreign_role(monkeypatch):
    shell.configure_permissions(
        PermissionsConfig(roles={"architect": PermissionSet(shell_allow=["echo *"])})
    )
    bad = '{"tool": "run_shell", "args": {"command": "echo hi", "role": "ops"}}'
    _patch_invoke(monkeypatch, [bad, bad])

    out = eng.architect_node(
        {"messages": [HumanMessage("write the spec")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "'role' must be 'architect'" in out["result"]


def test_qa_node_sets_qa_status_pass_and_fail(monkeypatch):
    _patch_invoke(monkeypatch, ["PASS: pytest tests/test_eng_staff.py -q\n1 passed"])
    out = eng.qa_node(
        {"messages": [HumanMessage("run tests")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["result"].startswith("PASS:")
    assert out["qa_status"] == "pass"

    _patch_invoke(monkeypatch, ["FAIL: pytest tests/test_eng_staff.py -q\n1 failed"])
    out = eng.qa_node(
        {"messages": [HumanMessage("run tests")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["result"].startswith("FAIL:")
    assert out["qa_status"] == "fail"


def test_qa_node_status_is_fail_without_pass_prefix(monkeypatch):
    _patch_invoke(monkeypatch, ["tests were not run"])
    out = eng.qa_node(
        {"messages": [HumanMessage("run tests")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["qa_status"] == "fail"


def test_verdict_is_tolerant_of_markdown_and_prefix(monkeypatch):
    for text in ("**PASS:** all good", "Final Answer: PASS", "pass: pytest 809 passed"):
        _patch_invoke(monkeypatch, [text])
        out = eng.qa_node(
            {"messages": [HumanMessage("run tests")]},
            {"configurable": {"app_config": _make_cfg()}},
        )
        assert out["qa_status"] == "pass", text
    for text in ("**FAIL:** 1 failed", "FAIL: broken", "no verdict here", "FAIL: 1 failed, then PASS"):
        _patch_invoke(monkeypatch, [text])
        out = eng.secops_node(
            {"messages": [HumanMessage("review the diff")]},
            {"configurable": {"app_config": _make_cfg()}},
        )
        assert out["secops_status"] == "fail", text


def test_secops_node_sets_secops_status_pass_and_fail(monkeypatch):
    _patch_invoke(monkeypatch, ["PASS: no secrets, no injection findings"])
    out = eng.secops_node(
        {"messages": [HumanMessage("review the diff")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["result"].startswith("PASS:")
    assert out["secops_status"] == "pass"

    _patch_invoke(monkeypatch, ["FAIL: hardcoded API key in src/staffd/api.py"])
    out = eng.secops_node(
        {"messages": [HumanMessage("review the diff")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert out["result"].startswith("FAIL:")
    assert out["secops_status"] == "fail"


def test_builder_tool_only_exposed_when_builder_allow_listed(monkeypatch):
    @tool
    def fake_dispatch(agent: str, prompt: str) -> str:
        """Run a fake builder."""
        return f"ran {agent}: {prompt}"

    factories: list[dict] = []

    def fake_factory(**kwargs):
        factories.append(kwargs)
        return fake_dispatch

    monkeypatch.setattr(eng, "opencode_dispatch_tool", fake_factory)

    _patch_invoke(
        monkeypatch,
        [
            '{"tool": "opencode_dispatch", "args": {"agent": "builder", "prompt": "edit"}}',
            "NO-OP: no builder configured",
        ],
    )
    out = eng.frontend_node(
        {"messages": [HumanMessage("implement")]},
        {"configurable": {"app_config": _make_cfg(opencode_agents=[])}},
    )
    assert out["result"] == "NO-OP: no builder configured"
    assert factories == []
    assert any(
        isinstance(m, HumanMessage) and "unknown tool 'opencode_dispatch'" in m.content
        for m in out["messages"]
    )

    _patch_invoke(
        monkeypatch,
        [
            '{"tool": "opencode_dispatch", "args": {"agent": "builder", "prompt": "edit src/x.ts"}}',
            "changed src/x.ts",
        ],
    )
    out = eng.frontend_node(
        {"messages": [HumanMessage("implement")]},
        {"configurable": {"app_config": _make_cfg(opencode_agents=["builder"])}},
    )
    assert out["result"] == "changed src/x.ts"
    assert factories == [
        {
            "timeout": 30.0,
            "allowed_agents": ("builder",),
            "spend_role": "frontend",
            "model": "opencode/builder",
            "price_in_per_m": 0.0,
            "price_out_per_m": 0.0,
        }
    ]
    assert any(
        isinstance(m, HumanMessage) and "ran builder: edit src/x.ts" in m.content
        for m in out["messages"]
    )


def test_frontend_rejects_agent_other_than_builder(monkeypatch):
    @tool
    def fake_dispatch(agent: str, prompt: str) -> str:
        """Run a fake builder."""
        return "should not run"

    monkeypatch.setattr(eng, "opencode_dispatch_tool", lambda **kwargs: fake_dispatch)
    bad = (
        '{"tool": "opencode_dispatch", "args": '
        '{"agent": "chief-of-staff", "prompt": "edit"}}'
    )
    _patch_invoke(monkeypatch, [bad, bad])

    out = eng.frontend_node(
        {"messages": [HumanMessage("implement")]},
        {"configurable": {"app_config": _make_cfg(opencode_agents=["builder"])}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "'agent' must be 'builder'" in out["result"]


def test_sre_node_fleet_restart_parks_for_approval(monkeypatch):
    fleet.configure_fleet(
        FleetTarget(
            defaults={"node-a": FleetHost(address="192.168.1.10")},
            roles={"sre": ["node-a"]},
        )
    )
    reply = (
        '{"tool": "fleet_restart", "args": '
        '{"host": "node-a", "unit": "staffd.service", "role": "sre"}}'
    )
    _patch_invoke(monkeypatch, [reply])

    out = eng.sre_node(
        {"messages": [HumanMessage("check readiness")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"] == "approval required for fleet_restart"
    assert out["pending_approval"]["tool"] == "fleet_restart"
    assert out["pending_approval"]["arguments"] == {
        "host": "node-a",
        "unit": "staffd.service",
    }


def test_mcp_allow_filters_mcp_tools(monkeypatch):
    @tool
    def ddg__search(q: str) -> str:
        """Search the web."""
        return f"results for {q}"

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
            '{"tool": "ddg__search", "args": {"q": "x"}}',
            "final answer",
        ]
    )

    def fake_invoke(role, cfg, messages, **kwargs):
        calls.append([str(m.content) for m in messages])
        return model.invoke(messages)

    monkeypatch.setattr(eng, "invoke_with_resilience", fake_invoke)
    node = eng.make_eng_node("qa", "base prompt", mcp_allow=("ddg", "fetch"))
    out = node(
        {"messages": [HumanMessage("search x")]},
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

    assert out["result"] == "final answer"
    assert any(
        isinstance(m, HumanMessage) and "Tool result: results for x" in m.content
        for m in out["messages"]
    )
    assert len(calls) == 2
    assert "ddg__search" in calls[1][0]
    assert "fetch__fetch" in calls[1][0]
    assert "gmail__send_email" not in calls[1][0]


def test_allow_restart_controls_fleet_restart(monkeypatch):
    prompts: list[str] = []
    model = _scripted(["done"])

    def fake_invoke(role, cfg, messages, **kwargs):
        prompts.append(str(messages[0].content))
        return model.invoke(messages)

    monkeypatch.setattr(eng, "invoke_with_resilience", fake_invoke)

    with_restart = eng.make_staff_node("sre", "base prompt", allow_restart=True)
    with_restart(
        {"messages": [HumanMessage("check readiness")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert "fleet_restart" in prompts[-1]

    without_restart = eng.make_staff_node("sre", "base prompt")
    without_restart(
        {"messages": [HumanMessage("check readiness")]},
        {"configurable": {"app_config": _make_cfg()}},
    )
    assert "fleet_restart" not in prompts[-1]


def test_build_graph_with_real_config_includes_eng_nodes():
    cfg = load_config(CONFIG_DIR)
    graph = build_graph(cfg, InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    for role in ENG_ROLES:
        assert role in nodes
    assert "eng_pod" in nodes
