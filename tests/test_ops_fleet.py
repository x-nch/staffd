"""ops and executor nodes expose fleet_exec with validation and denial handling."""

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage

from staffd.config import (
    AppConfig,
    FleetHost,
    FleetTarget,
    HostPolicy,
    ModelsConfig,
    ModelSpec,
    PermissionSet,
    PermissionsConfig,
    Provider,
    ServiceConfig,
    StaffSpec,
)
from staffd.tools import fleet


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def _recording(responses: list[str]) -> tuple[_Scripted, list]:
    seen: list = []

    class _Recording(_Scripted):
        def invoke(self, messages, *args, **kwargs):
            seen.append(messages)
            return super().invoke(messages, *args, **kwargs)

    return _Recording(responses=[AIMessage(content=r) for r in responses]), seen


def _make_cfg() -> AppConfig:
    return AppConfig(
        staff={"ops": StaffSpec(mission="ops", model_role="ops")},
        models=ModelsConfig(
            default_role="ops",
            roles={
                "ops": ModelSpec(provider=Provider.llm_stack, model="m", base_url="http://x")
            },
        ),
        permissions=PermissionsConfig(roles={"ops": PermissionSet()}),
        service=ServiceConfig(),
    )


def _configure_fleet() -> None:
    fleet.configure_fleet(
        FleetTarget(
            defaults={
                "node-b": FleetHost(address="192.168.50.2", jump="x-nch@192.168.1.10")
            },
            roles={"ops": ["node-b"], "executor": ["node-b"]},
        )
    )
    fleet.configure_permissions(
        PermissionsConfig(
            roles={
                "ops": PermissionSet(fleet=HostPolicy(shell_allow=["df -h*"])),
                "executor": PermissionSet(fleet=HostPolicy(shell_allow=["df -h*"])),
            }
        )
    )


def _patch_invoke(monkeypatch, module, model) -> None:
    monkeypatch.setattr(
        module,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )


def test_ops_rejects_fleet_exec_with_wrong_role(monkeypatch):
    from staffd.staff import ops

    _configure_fleet()
    reply = (
        '{"tool": "fleet_exec", "args": '
        '{"host": "node-b", "command": "df -h", "role": "executor"}}'
    )
    _patch_invoke(monkeypatch, ops, _scripted([reply]))

    out = ops.ops_node(
        {"messages": [HumanMessage("check disk")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "role" in out["result"]


def test_ops_rejects_fleet_exec_without_host_or_command(monkeypatch):
    from staffd.staff import ops

    _configure_fleet()
    _patch_invoke(
        monkeypatch,
        ops,
        _scripted(['{"tool": "fleet_exec", "args": {"host": "", "command": "df -h", "role": "ops"}}']),
    )

    out = ops.ops_node(
        {"messages": [HumanMessage("check disk")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "host" in out["result"]


def test_ops_reports_unknown_host_as_permission_denied(monkeypatch):
    from staffd.staff import ops

    _configure_fleet()
    reply = (
        '{"tool": "fleet_exec", "args": '
        '{"host": "node-z", "command": "df -h", "role": "ops"}}'
    )
    model, seen = _recording([reply, "node-z is not a known host"])
    _patch_invoke(monkeypatch, ops, model)

    out = ops.ops_node(
        {"messages": [HumanMessage("check disk")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"] == "node-z is not a known host"
    assert any(
        isinstance(m, HumanMessage) and "permission denied" in m.content and "node-z" in m.content
        for m in seen[1]
    )


def test_ops_invokes_fleet_exec_with_args(monkeypatch):
    from staffd.staff import ops

    _configure_fleet()
    calls: list = []
    monkeypatch.setattr(
        fleet,
        "fleet_exec",
        lambda host, command, role: calls.append((host, command, role)) or "Filesystem ok",
    )
    reply = (
        '{"tool": "fleet_exec", "args": '
        '{"host": "node-b", "command": "df -h", "role": "ops"}}'
    )
    _patch_invoke(monkeypatch, ops, _scripted([reply, "disk looks fine"]))

    out = ops.ops_node(
        {"messages": [HumanMessage("check disk")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert calls == [("node-b", "df -h", "ops")]
    assert out["result"] == "disk looks fine"


def test_executor_rejects_fleet_exec_with_wrong_role(monkeypatch):
    from staffd.staff import executor

    _configure_fleet()
    reply = (
        '{"tool": "fleet_exec", "args": '
        '{"host": "node-b", "command": "df -h", "role": "ops"}}'
    )
    _patch_invoke(monkeypatch, executor, _scripted([reply]))

    out = executor.executor_node(
        {"messages": [HumanMessage("check disk")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "role" in out["result"]


def test_executor_reports_unknown_host_as_permission_denied(monkeypatch):
    from staffd.staff import executor

    _configure_fleet()
    reply = (
        '{"tool": "fleet_exec", "args": '
        '{"host": "node-z", "command": "df -h", "role": "executor"}}'
    )
    model, seen = _recording([reply, "node-z is not a known host"])
    _patch_invoke(monkeypatch, executor, model)

    out = executor.executor_node(
        {"messages": [HumanMessage("check disk")]},
        {"configurable": {"app_config": _make_cfg()}},
    )

    assert out["result"] == "node-z is not a known host"
    assert any(
        isinstance(m, HumanMessage) and "permission denied" in m.content and "node-z" in m.content
        for m in seen[1]
    )
