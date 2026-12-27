"""Growth pod pipeline graph: explicit order, fan-out, brand gate, retries, approvals."""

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
from staffd.pod_graphs.growth import (
    GROWTH_REQUIRED,
    MAX_GROWTH_ATTEMPTS,
    build_growth_pod_graph,
)
from staffd.staff import eng

CONFIG_DIR = Path(__file__).parents[1] / "config"

GROWTH_ROLES = (
    "market_intel",
    "seo_docs",
    "media",
    "brand_guard",
    "social",
    "growth_paid",
)


def _make_cfg() -> AppConfig:
    staff_names = ("supervisor", *GROWTH_ROLES)
    model_roles = ("supervisor", "pod_supervisor", *GROWTH_ROLES)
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
                "growth_pod": PodSpec(
                    mission="Growth pod",
                    model_role="pod_supervisor",
                    members=list(GROWTH_ROLES),
                    pipeline="growth",
                )
            }
        ),
    )


def _base_script() -> dict[str, list[str]]:
    return {
        "supervisor": ["growth_pod", "FINISH"],
        "market_intel": ["INTEL: drafts/intel-x.md"],
        "seo_docs": ["DRAFT: drafts/seo-x.md"],
        "media": ["BRIEF: drafts/media-x.md"],
        "brand_guard": ["PASS: consistent"],
        "social": ["SOCIAL: drafts/social-x.md"],
        "growth_paid": ["ADS: drafts/ads-x.md"],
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
        {"messages": [HumanMessage("grow")]},
        config={"configurable": {"thread_id": thread_id, "app_config": cfg}},
    )


def test_real_config_growth_pod_uses_growth_pipeline():
    cfg = load_config(CONFIG_DIR)
    assert cfg.pods.pods["growth_pod"].pipeline == "growth"
    graph = build_graph(cfg, InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    for role in GROWTH_REQUIRED:
        assert role in nodes, role


def test_growth_pod_runs_full_pipeline(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    _install_scripted(monkeypatch, _base_script(), calls)

    out = _run(cfg, "t-growth")

    for role in GROWTH_REQUIRED:
        assert role in calls, role
    assert out["brand_status"] == "pass"
    assert out["result"] == "ADS: drafts/ads-x.md"


def test_brand_guard_failure_retries_market_intel(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    scripted = _base_script()
    scripted["brand_guard"] = ["FAIL: wrong tone", "PASS: fixed"]
    _install_scripted(monkeypatch, scripted, calls)

    out = _run(cfg, "t-growth-retry")

    assert calls.count("market_intel") == 2
    assert out["growth_attempts"] == 1
    assert calls.count("social") == 1
    assert out["result"] == "ADS: drafts/ads-x.md"


def test_growth_retry_cap_stops_after_two_retries(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    scripted = _base_script()
    scripted["brand_guard"] = ["FAIL: bad"]
    _install_scripted(monkeypatch, scripted, calls)

    out = _run(cfg, "t-growth-cap")

    assert calls.count("market_intel") == MAX_GROWTH_ATTEMPTS + 1
    assert "social" not in calls
    assert "growth_paid" not in calls
    assert out["growth_attempts"] == MAX_GROWTH_ATTEMPTS


def test_unknown_pipeline_raises():
    cfg = _make_cfg()
    cfg.pods.pods["growth_pod"].pipeline = "nope"
    with pytest.raises(ValueError, match="unknown pipeline"):
        build_graph(cfg, InMemorySaver())


def test_growth_missing_member_raises():
    member_nodes = {
        role: (lambda state, config: {"result": role})
        for role in GROWTH_REQUIRED
        if role != "social"
    }
    with pytest.raises(ValueError, match="references unknown staff: social"):
        build_growth_pod_graph(
            "growth_pod",
            PodSpec(
                mission="Growth pod",
                model_role="pod_supervisor",
                members=list(GROWTH_REQUIRED),
                pipeline="growth",
            ),
            member_nodes,
        )


def test_growth_pending_approval_bubbles_to_parent():
    calls: list[str] = []

    def member(role: str, payload: dict):
        def node(state, config):
            calls.append(role)
            return payload

        return node

    pending = {"slug": "x", "action": "a", "target": "t", "body": "b"}
    member_nodes = {
        "market_intel": member(
            "market_intel", {"result": "INTEL: drafts/intel-x.md"}
        ),
        "seo_docs": member("seo_docs", {"result": "DRAFT: drafts/seo-x.md"}),
        "media": member("media", {"result": "BRIEF: drafts/media-x.md"}),
        "brand_guard": member(
            "brand_guard", {"result": "PASS: consistent", "brand_status": "pass"}
        ),
        "social": member(
            "social",
            {
                "messages": [AIMessage(content="needs human sign-off")],
                "result": "approval required",
                "pending_approval": pending,
            },
        ),
        "growth_paid": member("growth_paid", {"result": "ADS: drafts/ads-x.md"}),
    }
    pod_graph = build_growth_pod_graph(
        "growth_pod",
        PodSpec(
            mission="Growth pod",
            model_role="pod_supervisor",
            members=list(GROWTH_REQUIRED),
            pipeline="growth",
        ),
        member_nodes,
    )

    out = pod_graph.invoke(
        {"messages": [HumanMessage("grow it")]},
        config={"configurable": {"thread_id": "t-growth-approval"}},
    )

    assert out["pending_approval"] == pending
    assert "social" in calls
    assert "growth_paid" not in calls
