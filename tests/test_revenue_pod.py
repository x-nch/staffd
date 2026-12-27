"""Revenue pod pipeline graph: order, fan-out, approval stops and validation."""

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
from staffd.pod_graphs.revenue import (
    REVENUE_REQUIRED,
    build_revenue_pod_graph,
)
from staffd.staff import eng

CONFIG_DIR = Path(__file__).parents[1] / "config"

REVENUE_ROLES = (
    "intent_miner",
    "persona_researcher",
    "partner_affiliate",
    "personalizer",
    "sdr",
    "deal_copilot",
)


def _make_cfg() -> AppConfig:
    staff_names = ("supervisor", *REVENUE_ROLES)
    model_roles = ("supervisor", "pod_supervisor", *REVENUE_ROLES)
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
                "revenue_pod": PodSpec(
                    mission="Revenue pod",
                    model_role="pod_supervisor",
                    members=list(REVENUE_ROLES),
                    pipeline="revenue",
                )
            }
        ),
    )


def _base_script() -> dict[str, list[str]]:
    return {
        "supervisor": ["revenue_pod", "FINISH"],
        "intent_miner": ["INTEL: drafts/intel-x.md"],
        "persona_researcher": ["PERSONA: drafts/persona-x.md"],
        "partner_affiliate": ["PARTNERS: drafts/partners-x.md"],
        "personalizer": ["OUTREACH: drafts/outreach-x.md"],
        "sdr": ["SDR: drafted reply"],
        "deal_copilot": ["DEAL: drafts/deal-x.md"],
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
        {"messages": [HumanMessage("grow revenue")]},
        config={"configurable": {"thread_id": thread_id, "app_config": cfg}},
    )


def test_real_config_revenue_pod_uses_revenue_pipeline():
    cfg = load_config(CONFIG_DIR)
    assert cfg.pods.pods["revenue_pod"].pipeline == "revenue"
    graph = build_graph(cfg, InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    for role in REVENUE_REQUIRED:
        assert role in nodes, role


def test_revenue_pod_runs_full_pipeline(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    _install_scripted(monkeypatch, _base_script(), calls)

    out = _run(cfg, "t-revenue")

    for role in REVENUE_REQUIRED:
        assert role in calls, role
    assert out["result"] == "DEAL: drafts/deal-x.md"


def test_revenue_pending_approval_stops_before_deal_copilot():
    calls: list[str] = []

    def member(role: str, payload: dict):
        def node(state, config):
            calls.append(role)
            return payload

        return node

    pending = {"slug": "x", "action": "a", "target": "t", "body": "b"}
    member_nodes = {
        "intent_miner": member(
            "intent_miner", {"result": "INTEL: drafts/intel-x.md"}
        ),
        "persona_researcher": member(
            "persona_researcher", {"result": "PERSONA: drafts/persona-x.md"}
        ),
        "partner_affiliate": member(
            "partner_affiliate", {"result": "PARTNERS: drafts/partners-x.md"}
        ),
        "personalizer": member(
            "personalizer", {"result": "OUTREACH: drafts/outreach-x.md"}
        ),
        "sdr": member(
            "sdr",
            {
                "messages": [AIMessage(content="needs human sign-off")],
                "result": "approval required",
                "pending_approval": pending,
            },
        ),
        "deal_copilot": member("deal_copilot", {"result": "DEAL: drafts/deal-x.md"}),
    }
    pod_graph = build_revenue_pod_graph(
        "revenue_pod",
        PodSpec(
            mission="Revenue pod",
            model_role="pod_supervisor",
            members=list(REVENUE_REQUIRED),
            pipeline="revenue",
        ),
        member_nodes,
    )

    out = pod_graph.invoke(
        {"messages": [HumanMessage("grow revenue")]},
        config={"configurable": {"thread_id": "t-revenue-approval"}},
    )

    assert out["pending_approval"] == pending
    assert "sdr" in calls
    assert "deal_copilot" not in calls


def test_missing_member_raises_value_error():
    member_nodes = {
        role: (lambda state, config: {"result": role})
        for role in REVENUE_REQUIRED
        if role != "partner_affiliate"
    }
    with pytest.raises(ValueError, match="references unknown staff: partner_affiliate"):
        build_revenue_pod_graph(
            "revenue_pod",
            PodSpec(
                mission="Revenue pod",
                model_role="pod_supervisor",
                members=list(REVENUE_REQUIRED),
                pipeline="revenue",
            ),
            member_nodes,
        )


def test_unknown_pipeline_raises():
    cfg = _make_cfg()
    cfg.pods.pods["revenue_pod"].pipeline = "nope"
    with pytest.raises(ValueError, match="unknown pipeline"):
        build_graph(cfg, InMemorySaver())

