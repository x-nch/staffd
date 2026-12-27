"""Toolsets wired into the API: startup registry, per-role config, /admin/reload."""

import json
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app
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
from staffd.staff import executor, ops, researcher


def _config_dir(tmp_path: Path, toolsets: dict | None = None) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    if toolsets is not None:
        (dst / "toolsets.yaml").write_text(yaml.safe_dump(toolsets))
    return dst


def _toolsets(
    python: list[str],
    roles: dict[str, list[str]] | None = None,
    extra_toolsets: dict | None = None,
) -> dict:
    toolsets = {
        "research": {
            "python": python,
            "bash": [
                {
                    "name": "greet",
                    "command": "echo {msg}",
                    "params": {"msg": {"type": "string"}},
                }
            ],
        },
    }
    if extra_toolsets:
        toolsets.update(extra_toolsets)
    return {
        "toolsets": toolsets,
        "agents": {"roles": roles if roles is not None else {"researcher": ["research"]}},
    }


def _write_toolsets(cfg_dir: Path, toolsets: dict) -> None:
    (cfg_dir / "toolsets.yaml").write_text(yaml.safe_dump(toolsets))


def _app(tmp_path: Path, toolsets: dict | None = None):
    return create_app(
        config_dir=_config_dir(tmp_path, toolsets), checkpointer=InMemorySaver()
    )


def test_startup_builds_toolset_registry(tmp_path):
    app = _app(tmp_path, _toolsets(["staffd.tools.web:web_search"]))

    assert set(app.state.toolsets.tools_for("researcher")) == {"web_search", "greet"}
    assert app.state.toolsets.tools_for("ops") == {}


def test_cfg_carries_toolset_tools_for_every_staff_role(tmp_path):
    app = _app(tmp_path, _toolsets(["staffd.tools.web:web_search"]))

    captured = app.state.pool.config_for("t-1")["configurable"]["toolset_tools"]

    assert set(captured) == {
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
        "architect",
        "frontend",
        "backend",
        "ml_prompt",
        "qa",
        "secops",
        "sre",
        "market_intel",
        "seo_docs",
        "media",
        "brand_guard",
        "social",
        "growth_paid",
        "intent_miner",
        "persona_researcher",
        "partner_affiliate",
        "personalizer",
        "sdr",
        "deal_copilot",
        "onboarding",
        "support",
        "health_upsell",
        "strategist",
        "finops",
        "compliance",
    }
    assert set(captured["researcher"]) == {"web_search", "greet"}
    assert captured["ops"] == {}


def test_reload_adds_tools_and_keeps_existing_ones(tmp_path):
    cfg_dir = _config_dir(tmp_path, _toolsets(["staffd.tools.web:web_search"]))
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())
    in_flight = app.state.pool.config_for("t-before")

    _write_toolsets(
        cfg_dir,
        _toolsets(["staffd.tools.web:web_search", "staffd.tools.web:rag_query"]),
    )
    r = TestClient(app).post("/admin/reload")

    assert r.status_code == 200
    assert r.json() == {
        "toolsets": ["research"],
        "tools": ["greet", "rag_query", "web_search"],
        "roles": {"researcher": 3},
    }
    assert set(app.state.toolsets.tools_for("researcher")) == {
        "web_search",
        "greet",
        "rag_query",
    }
    # a job that captured its config before the reload keeps the old tool dict
    assert set(in_flight["configurable"]["toolset_tools"]["researcher"]) == {
        "web_search",
        "greet",
    }
    after = app.state.pool.config_for("t-after")["configurable"]["toolset_tools"]
    assert "rag_query" in after["researcher"]


def test_reload_lists_unassigned_toolsets_but_only_role_tools(tmp_path):
    app = _app(
        tmp_path,
        _toolsets(
            ["staffd.tools.web:web_search"],
            extra_toolsets={"spare": {"python": ["staffd.tools.web:web_search"]}},
        ),
    )

    body = TestClient(app).post("/admin/reload").json()

    assert body["toolsets"] == ["research", "spare"]
    assert body["tools"] == ["greet", "web_search"]
    assert body["roles"] == {"researcher": 2}


def test_reload_failure_returns_422_and_keeps_old_registry(tmp_path):
    cfg_dir = _config_dir(tmp_path, _toolsets(["staffd.tools.web:web_search"]))
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())
    old_registry = app.state.toolsets

    _write_toolsets(
        cfg_dir, {"toolsets": {}, "agents": {"roles": {"researcher": ["missing"]}}}
    )
    r = TestClient(app).post("/admin/reload")

    assert r.status_code == 422
    assert "missing" in r.json()["detail"]
    assert app.state.toolsets is old_registry
    tools = app.state.pool.config_for("t")["configurable"]["toolset_tools"]
    assert set(tools["researcher"]) == {"web_search", "greet"}


def test_reload_without_toolsets_file_empties_registry(tmp_path):
    cfg_dir = _config_dir(tmp_path, _toolsets(["staffd.tools.web:web_search"]))
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())
    (cfg_dir / "toolsets.yaml").unlink()

    body = TestClient(app).post("/admin/reload").json()

    assert body == {"toolsets": [], "tools": [], "roles": {}}
    assert app.state.toolsets.tools_for("researcher") == {}


def test_reload_rejects_empty_or_non_mapping_file(tmp_path):
    cfg_dir = _config_dir(tmp_path, _toolsets(["staffd.tools.web:web_search"]))
    app = create_app(config_dir=cfg_dir, checkpointer=InMemorySaver())
    old_registry = app.state.toolsets
    client = TestClient(app)

    for content in ("", "- just\n- a list\n"):
        (cfg_dir / "toolsets.yaml").write_text(content)
        r = client.post("/admin/reload")
        assert r.status_code == 422
        assert app.state.toolsets is old_registry
        tools = app.state.pool.config_for("t")["configurable"]["toolset_tools"]
        assert set(tools["researcher"]) == {"web_search", "greet"}


def test_reload_requires_token(tmp_path, monkeypatch):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    app = _app(tmp_path, _toolsets(["staffd.tools.web:web_search"]))
    client = TestClient(app)

    assert client.post("/admin/reload").status_code == 401
    assert (
        client.post(
            "/admin/reload", headers={"Authorization": "Bearer s3cret"}
        ).status_code
        == 200
    )


@tool
def ping() -> str:
    """Ping."""
    return "pong"


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _app_cfg(role: str) -> AppConfig:
    return AppConfig(
        staff={role: StaffSpec(mission="m", model_role=role)},
        models=ModelsConfig(
            default_role=role,
            roles={
                role: ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                )
            },
        ),
        permissions=PermissionsConfig(roles={role: PermissionSet()}),
        service=ServiceConfig(),
    )


@pytest.mark.parametrize(
    ("module", "node_name", "role"),
    [
        (ops, "ops_node", "ops"),
        (executor, "executor_node", "executor"),
        (researcher, "researcher_node", "researcher"),
    ],
)
def test_nodes_merge_toolset_tools(
    monkeypatch, module: ModuleType, node_name: str, role: str
):
    seen: list = []

    class _Recording(_Scripted):
        def invoke(self, messages, *args, **kwargs):
            seen.append(messages)
            return super().invoke(messages, *args, **kwargs)

    model = _Recording(
        responses=[
            AIMessage(content='{"tool": "ping", "args": {}}'),
            AIMessage(content="done"),
        ]
    )
    monkeypatch.setattr(
        module,
        "invoke_with_resilience",
        lambda role_, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = getattr(module, node_name)(
        {"messages": [HumanMessage("go")]},
        {
            "configurable": {
                "app_config": _app_cfg(role),
                "toolset_tools": {role: {"ping": ping}},
            }
        },
    )

    assert out["result"] == "done"
    assert "ping" in seen[0][0].content
    assert any(m.content == "Tool result: pong" for m in out["messages"])


@pytest.mark.parametrize(
    ("module", "node_name", "role", "collision", "args", "expected"),
    [
        (
            ops,
            "ops_node",
            "ops",
            "run_shell",
            {"command": "uptime", "role": "wrong"},
            "'role' must be 'ops'",
        ),
        (
            executor,
            "executor_node",
            "executor",
            "run_shell",
            {"command": "uptime", "role": "wrong"},
            "'role' must be 'executor'",
        ),
        (
            researcher,
            "researcher_node",
            "researcher",
            "web_search",
            {},
            "missing or non-string 'query'",
        ),
    ],
)
def test_toolset_tools_cannot_shadow_builtins(
    monkeypatch, caplog, module, node_name, role, collision, args, expected
):
    model = _Scripted(
        responses=[
            AIMessage(content=json.dumps({"tool": collision, "args": args})),
            AIMessage(content=json.dumps({"tool": collision, "args": args})),
        ]
    )
    monkeypatch.setattr(
        module,
        "invoke_with_resilience",
        lambda role_, cfg, messages, **kwargs: model.invoke(messages),
    )

    with caplog.at_level("WARNING", logger=module.__name__):
        out = getattr(module, node_name)(
            {"messages": [HumanMessage("go")]},
            {
                "configurable": {
                    "app_config": _app_cfg(role),
                    "toolset_tools": {role: {collision: ping}},
                }
            },
        )

    # the builtin keeps the name, so its role check still runs (ping never does)
    assert out["result"].startswith("invalid tool call:")
    assert expected in out["result"]
    assert any(collision in record.getMessage() for record in caplog.records)
