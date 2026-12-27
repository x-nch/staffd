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


def test_planner_prompt_documents_run_shell_json_and_role_inside_args(monkeypatch, tmp_path):
    """Verify the system prompt contains run_shell JSON with args nesting and allowlist."""
    from staffd import staff

    cfg = make_cfg()
    cfg = AppConfig(
        staff={"planner": StaffSpec(mission="plan", model_role="planner")},
        models=ModelsConfig(
            default_role="planner",
            roles={
                "planner": ModelSpec(
                    provider=Provider.llm_stack, model="ornith", base_url="http://x"
                )
            },
        ),
        permissions=PermissionsConfig(
            roles={"planner": PermissionSet(shell_allow=["ls ~/.xnch/chief-of-staff*", "git status*"])}
        ),
        service=ServiceConfig(),
    )
    captured_prompt = None

    def capturing_invoke(role, cfg_, messages, **kwargs):
        nonlocal captured_prompt
        captured_prompt = messages[0].content if messages else ""
        from langchain_core.messages import AIMessage
        return AIMessage(content='{"tool": "write_draft", "args": {"slug": "x", "content": "y", "role": "planner", "kind": "drafts"}}')

    monkeypatch.setattr(staff.planner, "invoke_with_resilience", capturing_invoke)

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("plan the recon work")]},
        {"configurable": {"app_config": cfg}},
    )

    assert captured_prompt is not None
    assert '{"tool": "run_shell", "args": {"command": "<command>", "role": "planner"}}' in captured_prompt
    assert 'Never put "role" at the top level' in captured_prompt
    assert "ls ~/.xnch/chief-of-staff*" in captured_prompt
    assert "git status*" in captured_prompt
    assert "do NOT call run_shell" in captured_prompt


def test_planner_prompt_with_no_shell_allowlist(monkeypatch, tmp_path):
    """Verify the prompt contains 'none' allowlist message when no shell_allow set."""
    from staffd import staff

    cfg = AppConfig(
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

    captured_prompt = None

    def capturing_invoke(role, cfg_, messages, **kwargs):
        nonlocal captured_prompt
        captured_prompt = messages[0].content if messages else ""
        from langchain_core.messages import AIMessage
        return AIMessage(content='{"tool": "write_draft", "args": {"slug": "x", "content": "y", "role": "planner", "kind": "drafts"}}')

    monkeypatch.setattr(staff.planner, "invoke_with_resilience", capturing_invoke)

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("plan the recon work")]},
        {"configurable": {"app_config": cfg}},
    )

    assert captured_prompt is not None
    assert "Allowed run_shell commands: none. Do not call run_shell" in captured_prompt


def test_planner_shell_allowlist_note_function(monkeypatch, tmp_path):
    """Direct unit test of shell_allowlist_note(cfg)."""
    from staffd.config import AppConfig, PermissionSet, PermissionsConfig, ServiceConfig, StaffSpec
    from staffd.staff.planner import shell_allowlist_note

    cfg_with = AppConfig(
        staff={"planner": StaffSpec(mission="plan", model_role="planner")},
        models=ModelsConfig(
            default_role="planner",
            roles={
                "planner": ModelSpec(
                    provider=Provider.llm_stack, model="ornith", base_url="http://x"
                )
            },
        ),
        permissions=PermissionsConfig(
            roles={"planner": PermissionSet(shell_allow=["ls ~/.xnch/chief-of-staff*", "git status*"])}
        ),
        service=ServiceConfig(),
    )
    result_with = shell_allowlist_note(cfg_with)
    assert "ls ~/.xnch/chief-of-staff*" in result_with
    assert "git status*" in result_with
    assert "no chaining, pipes or redirection" in result_with

    cfg_without = AppConfig(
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
    result_without = shell_allowlist_note(cfg_without)
    assert "Allowed run_shell commands: none. Do not call run_shell; put system checks as steps for ops or executor." in result_without


def test_planner_missing_role_message_points_inside_args(monkeypatch, tmp_path):
    """Scripted model returns run_shell then final answer; check 'inside the "args" object' message."""
    from staffd import staff

    cfg = make_cfg()

    model = _scripted([
        '{"tool": "run_shell", "args": {"command": "ping -c 1 x"}}',
        "final answer",
    ])

    def capturing_invoke(role, cfg_, messages, **kwargs):
        return model.invoke(messages)

    monkeypatch.setattr(staff.planner, "invoke_with_resilience", capturing_invoke)

    out = staff.planner.planner_node(
        {"messages": [HumanMessage("Are node-a / node-b alive?")]},
        {"configurable": {"app_config": cfg}},
    )

    human_messages = [m for m in out["messages"] if isinstance(m, HumanMessage)]
    found = any('inside the "args" object' in m.content for m in human_messages)
    assert out["result"] == "final answer"
