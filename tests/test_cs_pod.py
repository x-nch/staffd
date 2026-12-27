"""CS pod pipeline graph: order, approval stops, result propagation and validation."""

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from staffd import supervisor
from staffd.config import (
    AppConfig,
    ModelsConfig,
    ModelSpec,
    PermissionSet,
    PermissionsConfig,
    PodSpec,
    PodsConfig,
    Provider,
    ServiceConfig,
    StaffSpec,
    load_config,
)
from staffd.graph import build_graph
from staffd.pod_graphs.cs import CS_REQUIRED, build_cs_pod_graph
from staffd.staff import eng

CONFIG_DIR = Path(__file__).parents[1] / "config"

CS_ROLES = ("onboarding", "support", "health_upsell")


def _make_cfg() -> AppConfig:
    staff_names = ("supervisor", *CS_ROLES)
    model_roles = ("supervisor", "pod_supervisor", *CS_ROLES)
    return AppConfig(
        staff={
            name: StaffSpec(mission=name, model_role=name) for name in staff_names
        },
        models=ModelsConfig(
            default_role="supervisor",
            roles={
                role: ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                )
                for role in model_roles
            },
        ),
        permissions=PermissionsConfig(
            roles={name: PermissionSet() for name in staff_names}
        ),
        service=ServiceConfig(),
        pods=PodsConfig(
            pods={
                "cs_pod": PodSpec(
                    mission="CS pod",
                    model_role="pod_supervisor",
                    members=list(CS_ROLES),
                    pipeline="cs",
                )
            }
        ),
    )


def _base_script(health_upsell: str = "NO DATA: no usage file") -> dict[str, list[str]]:
    return {
        "supervisor": ["cs_pod", "FINISH"],
        "onboarding": ["ONBOARDING: drafts/onboarding-x.md"],
        "support": ["SUPPORT: drafted reply"],
        "health_upsell": [health_upsell],
    }


def _install_scripted(
    monkeypatch, scripted: dict[str, list[str]], calls: list[str]
) -> None:
    queues = {role: list(replies) for role, replies in scripted.items()}

    def fake_invoke(role, cfg, messages, **kwargs):
        calls.append(role)
        replies = queues.get(role) or []
        return AIMessage(content=replies.pop(0) if replies else "done")

    monkeypatch.setattr(supervisor, "invoke_with_resilience", fake_invoke)
    monkeypatch.setattr(eng, "invoke_with_resilience", fake_invoke)


def _run(cfg: AppConfig, thread_id: str) -> dict:
    graph = build_graph(cfg, InMemorySaver())
    return graph.invoke(
        {"messages": [HumanMessage("help our customers")]},
        config={"configurable": {"thread_id": thread_id, "app_config": cfg}},
    )


def test_real_config_cs_pod_uses_cs_pipeline():
    cfg = load_config(CONFIG_DIR)
    assert cfg.pods.pods["cs_pod"].pipeline == "cs"
    graph = build_graph(cfg, InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    for role in CS_REQUIRED:
        assert role in nodes, role


def test_cs_pod_runs_full_pipeline(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    _install_scripted(monkeypatch, _base_script(), calls)

    out = _run(cfg, "t-cs-nodata")

    for role in CS_REQUIRED:
        assert role in calls, role
    assert out["result"] == "NO DATA: no usage file"

    calls.clear()
    _install_scripted(
        monkeypatch, _base_script("HEALTH: drafts/health-x.md"), calls
    )

    out = _run(cfg, "t-cs-health")

    for role in CS_REQUIRED:
        assert role in calls, role
    assert out["result"] == "HEALTH: drafts/health-x.md"


def test_cs_pending_approval_stops_before_health_upsell():
    calls: list[str] = []

    def member(role: str, payload: dict):
        def node(state, config):
            calls.append(role)
            return payload

        return node

    pending = {"slug": "x", "action": "a", "target": "t", "body": "b"}
    member_nodes = {
        "onboarding": member(
            "onboarding", {"result": "ONBOARDING: drafts/onboarding-x.md"}
        ),
        "support": member(
            "support",
            {
                "messages": [AIMessage(content="needs human sign-off")],
                "result": "approval required",
                "pending_approval": pending,
            },
        ),
        "health_upsell": member("health_upsell", {"result": "HEALTH: drafts/health-x.md"}),
    }
    pod_graph = build_cs_pod_graph(
        "cs_pod",
        PodSpec(
            mission="CS pod",
            model_role="pod_supervisor",
            members=list(CS_REQUIRED),
            pipeline="cs",
        ),
        member_nodes,
    )

    out = pod_graph.invoke(
        {"messages": [HumanMessage("help our customers")]},
        config={"configurable": {"thread_id": "t-cs-approval"}},
    )

    assert out["pending_approval"] == pending
    assert "support" in calls
    assert "health_upsell" not in calls


def test_missing_member_raises_value_error():
    member_nodes = {
        role: (lambda state, config: {"result": role})
        for role in CS_REQUIRED
        if role != "support"
    }
    with pytest.raises(ValueError, match="references unknown staff: support"):
        build_cs_pod_graph(
            "cs_pod",
            PodSpec(
                mission="CS pod",
                model_role="pod_supervisor",
                members=list(CS_REQUIRED),
                pipeline="cs",
            ),
            member_nodes,
        )
