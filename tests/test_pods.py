import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

import staffd.pods as pods
from staffd.api import create_app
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
from staffd.pods import build_pod_graph

CONFIG_DIR = Path(__file__).parents[1] / "config"


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _patch_invoke(monkeypatch, module, model):
    monkeypatch.setattr(
        module,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )


def make_pod_cfg() -> AppConfig:
    return AppConfig(
        staff={
            "supervisor": StaffSpec(mission="supervise", model_role="supervisor"),
            "ops": StaffSpec(mission="ops", model_role="ops"),
            "executor": StaffSpec(mission="execute", model_role="executor"),
        },
        models=ModelsConfig(
            default_role="supervisor",
            roles={
                "supervisor": ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                ),
                "ops": ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                ),
                "executor": ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                ),
                "pod_supervisor": ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                ),
            },
        ),
        permissions=PermissionsConfig(
            roles={
                "supervisor": PermissionSet(),
                "ops": PermissionSet(),
                "executor": PermissionSet(),
            }
        ),
        service=ServiceConfig(),
        pods=PodsConfig(
            pods={
                "eng_pod": PodSpec(
                    mission="Engineering pod",
                    model_role="pod_supervisor",
                    members=["executor"],
                )
            }
        ),
    )


def test_real_config_has_pods():
    cfg = load_config(CONFIG_DIR)
    assert set(cfg.pods.pods) == {"eng_pod", "growth_pod", "revenue_pod", "cs_pod"}
    for name, spec in cfg.pods.pods.items():
        assert spec.members, f"pod {name} has no members"
        for member in spec.members:
            assert member in cfg.staff, f"pod {name} member {member} not in staff"
    assert "pod_supervisor" in cfg.models.roles


def test_supervisor_routes_to_pod_then_member(monkeypatch):
    from staffd import staff, supervisor

    cfg = make_pod_cfg()
    sup_model = _scripted(["eng_pod", "FINISH"])
    pod_model = _scripted(["executor", "FINISH"])
    exec_model = _scripted(["fixed it"])
    _patch_invoke(monkeypatch, supervisor, sup_model)
    _patch_invoke(monkeypatch, pods, pod_model)
    _patch_invoke(monkeypatch, staff.executor, exec_model)
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("fix it")]},
        config={"configurable": {"thread_id": "t2", "app_config": cfg}},
    )
    assert out["result"] == "fixed it"


def test_pod_unknown_member_raises(monkeypatch):
    cfg = make_pod_cfg()
    cfg.pods.pods["bad_pod"] = PodSpec(
        mission="bad", model_role="pod_supervisor", members=["no-such-staff"]
    )
    with pytest.raises(ValueError, match="unknown staff"):
        build_graph(cfg, InMemorySaver())
    cfg.pods.pods.pop("bad_pod")
    cfg.pods.pods["ops"] = PodSpec(
        mission="collision", model_role="pod_supervisor", members=["executor"]
    )
    with pytest.raises(ValueError, match="collides"):
        build_graph(cfg, InMemorySaver())


def test_pod_unknown_supervisor_reply_finishes(monkeypatch):
    from staffd import staff, supervisor

    cfg = make_pod_cfg()
    sup_model = _scripted(["eng_pod", "FINISH"])
    pod_model = _scripted(["not-a-member"])
    exec_model = _scripted(["should-not-run"])
    _patch_invoke(monkeypatch, supervisor, sup_model)
    _patch_invoke(monkeypatch, pods, pod_model)
    _patch_invoke(monkeypatch, staff.executor, exec_model)
    graph = build_graph(cfg, InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("fix it")]},
        config={"configurable": {"thread_id": "t4", "app_config": cfg}},
    )
    assert "__interrupt__" not in out
    assert out.get("result") not in ("not-a-member", "should-not-run")


def test_pod_pending_approval_bubbles_to_parent(monkeypatch):
    cfg = make_pod_cfg()
    pod_model = _scripted(["executor"])
    _patch_invoke(monkeypatch, pods, pod_model)

    def fake_member(state, config):
        return {
            "messages": [AIMessage(content="needs human sign-off")],
            "pending_approval": {
                "slug": "x",
                "action": "a",
                "target": "t",
                "body": "b",
            },
        }

    pod_graph = build_pod_graph(
        "eng_pod", cfg.pods.pods["eng_pod"], {"executor": fake_member}
    )
    out = pod_graph.invoke(
        {"messages": [HumanMessage("do it")]},
        config={"configurable": {"thread_id": "t5", "app_config": cfg}},
    )
    assert "__interrupt__" not in out
    assert out.get("pending_approval") == {
        "slug": "x",
        "action": "a",
        "target": "t",
        "body": "b",
    }


def _config_dir(tmp_path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def test_agents_endpoint_includes_pods(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.get("/agents", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200
    body = r.json()
    assert {"eng_pod", "growth_pod", "revenue_pod", "cs_pod"} <= set(body["pods"])
    assert {
        "supervisor",
        "ops",
        "researcher",
        "drafter",
        "executor",
        "reviewer",
        "planner",
        "recon",
        "fixer",
        "post-ideator",
    } <= set(body["staff"])
