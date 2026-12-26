"""Engineering pod pipeline graph: explicit order, fan-out, gates, retries, approvals."""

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
from staffd.pod_graphs.eng import (
    ENG_REQUIRED,
    MAX_FIX_ATTEMPTS,
    build_eng_pod_graph,
)
from staffd.staff import eng, reviewer

CONFIG_DIR = Path(__file__).parents[1] / "config"

ENG_ROLES = ("architect", "frontend", "backend", "ml_prompt", "qa", "secops", "sre")


def _make_cfg() -> AppConfig:
    staff_names = ("supervisor", *ENG_ROLES, "reviewer")
    model_roles = ("supervisor", "pod_supervisor", *ENG_ROLES, "reviewer")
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
                "eng_pod": PodSpec(
                    mission="Engineering pod",
                    model_role="pod_supervisor",
                    members=[*ENG_ROLES, "reviewer"],
                    pipeline="eng",
                )
            }
        ),
    )


def _base_script() -> dict[str, list[str]]:
    return {
        "supervisor": ["eng_pod", "FINISH"],
        "architect": ["SPEC: drafts/eng-spec.json"],
        "frontend": ["implemented"],
        "backend": ["implemented"],
        "ml_prompt": ["implemented"],
        "qa": ["PASS: 3 passed"],
        "secops": ["PASS: no findings"],
        "sre": ["ready"],
        "reviewer": ["APPROVE"],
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
    monkeypatch.setattr(reviewer, "invoke_with_resilience", fake_invoke)


def _run(cfg: AppConfig, thread_id: str) -> dict:
    graph = build_graph(cfg, InMemorySaver())
    return graph.invoke(
        {"messages": [HumanMessage("fix it")]},
        config={"configurable": {"thread_id": thread_id, "app_config": cfg}},
    )


def test_real_config_eng_pod_uses_eng_pipeline():
    cfg = load_config(CONFIG_DIR)
    assert cfg.pods.pods["eng_pod"].pipeline == "eng"
    build_graph(cfg, InMemorySaver())


def test_eng_pod_runs_full_pipeline(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    _install_scripted(monkeypatch, _base_script(), calls)

    out = _run(cfg, "t-eng")

    for role in ENG_REQUIRED:
        assert role in calls, role
    assert out["result"] == "APPROVE"
    assert out["qa_status"] == "pass"
    assert out["secops_status"] == "pass"


def test_qa_failure_retries_architect(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    scripted = _base_script()
    scripted["qa"] = ["FAIL: 1 failed", "PASS: ok"]
    _install_scripted(monkeypatch, scripted, calls)

    out = _run(cfg, "t-eng-qa-retry")

    assert calls.count("architect") == 2
    assert out["eng_attempts"] == 1
    assert out["result"] == "APPROVE"


def test_retry_cap_stops_after_two_retries(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    scripted = _base_script()
    scripted["qa"] = ["FAIL: broken"]
    _install_scripted(monkeypatch, scripted, calls)

    out = _run(cfg, "t-eng-cap")

    assert calls.count("architect") == MAX_FIX_ATTEMPTS + 1
    assert "reviewer" not in calls
    assert out["eng_attempts"] == MAX_FIX_ATTEMPTS


def test_secops_failure_retries(monkeypatch):
    cfg = _make_cfg()
    calls: list[str] = []
    scripted = _base_script()
    scripted["qa"] = ["PASS: 3 passed", "PASS: ok"]
    scripted["secops"] = ["FAIL: secret in diff", "PASS: clean"]
    _install_scripted(monkeypatch, scripted, calls)

    out = _run(cfg, "t-eng-secops-retry")

    assert calls.count("architect") == 2
    assert out["eng_attempts"] == 1
    assert out["result"] == "APPROVE"


def test_unknown_pipeline_raises():
    cfg = _make_cfg()
    cfg.pods.pods["eng_pod"].pipeline = "nope"
    with pytest.raises(ValueError, match="unknown pipeline"):
        build_graph(cfg, InMemorySaver())


def test_pod_pending_approval_bubbles_to_parent():
    calls: list[str] = []

    def member(role: str, payload: dict):
        def node(state, config):
            calls.append(role)
            return payload

        return node

    pending = {
        "tool": "fleet_restart",
        "arguments": {"host": "node-a", "unit": "staffd.service"},
    }
    member_nodes = {
        "architect": member("architect", {"result": "SPEC: drafts/eng-spec.json"}),
        "frontend": member("frontend", {"result": "implemented"}),
        "backend": member("backend", {"result": "implemented"}),
        "ml_prompt": member("ml_prompt", {"result": "implemented"}),
        "qa": member("qa", {"result": "PASS: 3 passed", "qa_status": "pass"}),
        "secops": member("secops", {"result": "PASS: clean", "secops_status": "pass"}),
        "sre": member(
            "sre",
            {
                "messages": [AIMessage(content="needs human sign-off")],
                "result": "approval required for fleet_restart",
                "pending_approval": pending,
            },
        ),
        "reviewer": member("reviewer", {"result": "APPROVE"}),
    }
    pod_graph = build_eng_pod_graph(
        "eng_pod",
        PodSpec(
            mission="Engineering pod",
            model_role="pod_supervisor",
            members=[*ENG_ROLES, "reviewer"],
            pipeline="eng",
        ),
        member_nodes,
    )

    out = pod_graph.invoke(
        {"messages": [HumanMessage("restart it")]},
        config={"configurable": {"thread_id": "t-eng-approval"}},
    )

    assert out["pending_approval"] == pending
    assert "sre" in calls
    assert "reviewer" not in calls
