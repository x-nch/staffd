"""Fixer staff: model chain (nemotron -> big-pickle), graph wiring, and tool policy."""

from pathlib import Path

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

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
from staffd.graph import build_graph
from staffd.routing import ModelRouter
from staffd.staff import fixer

CONFIG_DIR = Path(__file__).parents[1] / "config"


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _make_cfg() -> AppConfig:
    return AppConfig(
        staff={
            "ops": StaffSpec(mission="ops", model_role="ops"),
            "fixer": StaffSpec(mission="fix", model_role="fixer"),
        },
        models=ModelsConfig(
            default_role="fixer",
            roles={
                "supervisor": ModelSpec(
                    provider=Provider.cloud, model="m", base_url="http://x"
                ),
                "ops": ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                ),
                "fixer": ModelSpec(
                    provider=Provider.cloud, model="m", base_url="http://x"
                ),
            },
        ),
        permissions=PermissionsConfig(
            roles={
                "ops": PermissionSet(shell_allow=["echo *"]),
                "fixer": PermissionSet(shell_allow=["echo *"]),
            }
        ),
        service=ServiceConfig(),
    )


def test_real_config_fixer_uses_nemotron_with_intellect_fallback():
    cfg = load_config(CONFIG_DIR)
    assert cfg.staff["fixer"].model_role == "fixer"
    role = cfg.models.roles["fixer"]
    assert role.provider is Provider.cloud
    assert role.model == "nvidia/nemotron-3.5-lightning:free"
    assert role.base_url == "https://openrouter.ai/api/v1"
    assert role.api_key_env == "OPENROUTER_API_KEY"
    assert role.fallback == ["intellect"]
    assert role.capabilities.cost_tier == 0
    assert cfg.models.roles["intellect"].model == "prime-intellect/intellect-4:free"

    env = {"OPENROUTER_API_KEY": "test", "OPENCODE_API_KEY": "test"}
    chain = ModelRouter(cfg.models, probe=lambda s: True).chain("fixer", env=env)
    assert [(s.provider, s.model) for s in chain[:3]] == [
        (Provider.cloud, "nvidia/nemotron-3.5-lightning:free"),
        (Provider.cloud, "prime-intellect/intellect-4:free"),
        (Provider.llm_stack, "ornith"),
    ]


def test_supervisor_roster_and_graph_include_fixer():
    from staffd import supervisor
    from staffd.state import StaffState

    assert "fixer" in supervisor.ROSTER
    graph = build_graph(_make_cfg(), InMemorySaver())
    assert "fixer" in graph.get_graph().nodes


def test_supervisor_routes_to_fixer(monkeypatch):
    from staffd import staff, supervisor

    sup_model = _scripted(["fixer", "FINISH"])
    fixer_model = _scripted(["fixed the bug in web.py"])
    monkeypatch.setattr(
        supervisor,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: sup_model.invoke(messages),
    )
    monkeypatch.setattr(
        fixer,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: fixer_model.invoke(messages),
    )
    graph = build_graph(_make_cfg(), InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("fix the bug")]},
        config={"configurable": {"thread_id": "t-fixer", "app_config": _make_cfg()}},
    )
    assert out["result"] == "fixed the bug in web.py"


def test_fixer_node_runs_allow_listed_shell(monkeypatch):
    from staffd.tools import shell

    shell.configure_permissions(
        PermissionsConfig(
            roles={"fixer": PermissionSet(shell_allow=["echo *"])}
        )
    )
    model = _scripted(
        [
            '{"tool": "run_shell", "args": {"command": "echo hello from fixer", '
            '"role": "fixer"}}',
            "the fixer check passed",
        ]
    )
    monkeypatch.setattr(
        fixer,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = fixer.fixer_node(
        {"messages": [HumanMessage("run the check")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"] == "the fixer check passed"
    assert any(
        isinstance(m, HumanMessage) and "hello from fixer" in m.content
        for m in out["messages"]
    )


def test_fixer_node_rejects_other_role(monkeypatch):
    from staffd.tools import shell

    shell.configure_permissions(
        PermissionsConfig(roles={"fixer": PermissionSet(shell_allow=["echo *"])})
    )
    bad = '{"tool": "run_shell", "args": {"command": "echo hi", "role": "ops"}}'
    model = _scripted([bad, bad])
    monkeypatch.setattr(
        fixer,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = fixer.fixer_node(
        {"messages": [HumanMessage("run the check")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "fixer" in out["result"]
