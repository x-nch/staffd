"""Planner staff node: decompose a request into a plan saved under drafts/."""

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage

from staffd.config import (
    AppConfig,
    ModelsConfig,
    ModelSpec,
    PermissionSet,
    PermissionsConfig,
    Provider,
    ServiceConfig,
    StaffSpec,
)
from staffd.staff import planner  # noqa: F401 - registers the submodule as staff.planner
from staffd.tools import workspace


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def make_cfg() -> AppConfig:
    return AppConfig(
        staff={"planner": StaffSpec(mission="plan", model_role="planner")},
        models=ModelsConfig(
            default_role="planner",
            roles={
                "planner": ModelSpec(
                    provider=Provider.llm_stack, model="ornith", base_url="http://x"
                )
            },
        ),
        permissions=PermissionsConfig(roles={"planner": PermissionSet()}),
        service=ServiceConfig(),
    )


def _configure(tmp_path) -> None:
    workspace.configure_permissions(
        PermissionsConfig(
            roles={"planner": PermissionSet(write_roots=[tmp_path / "drafts"])}
        )
    )


def test_planner_node_writes_plan_file(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    call = (
        '{"tool": "write_draft", "args": {"slug": "plan-recon", '
        '"content": "1. ops: check node-a\\n2. executor: implement", "role": "planner"}}'
    )
    model = _scripted([call, "saved drafts/plan-recon.md"])
    monkeypatch.setattr(
        staff.planner,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("plan the recon work")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"] == "saved drafts/plan-recon.md"
    assert "executor" in (tmp_path / "drafts/plan-recon.md").read_text()


def test_planner_node_rejects_non_planner_role(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    call = (
        '{"tool": "write_draft", "args": {"slug": "x", '
        '"content": "y", "role": "ops"}}'
    )
    model = _scripted([call])
    monkeypatch.setattr(
        staff.planner,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("plan it")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "role" in out["result"]
    assert not (tmp_path / "drafts/x.md").exists()


def test_planner_node_rejects_briefings_kind(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    call = (
        '{"tool": "write_draft", "args": {"slug": "x", "content": "y", '
        '"role": "planner", "kind": "briefings"}}'
    )
    model = _scripted([call])
    monkeypatch.setattr(
        staff.planner,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("plan it")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "kind" in out["result"]
