from pathlib import Path

from langchain_core.messages import HumanMessage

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
from staffd.staff import post_ideator


class _Scripted:
    def __init__(self, replies):
        self._replies = iter(replies)

    def invoke(self, messages, *args, **kwargs):
        from langchain_core.messages import AIMessage

        return AIMessage(content=next(self._replies))


def _cfg() -> AppConfig:
    return AppConfig(
        staff={"post-ideator": StaffSpec(mission="ideas", model_role="post-ideator")},
        models=ModelsConfig(
            default_role="post-ideator",
            roles={
                "post-ideator": ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                ),
                "supervisor": ModelSpec(
                    provider=Provider.llm_stack, model="m", base_url="http://x"
                ),
            },
        ),
        permissions=PermissionsConfig(roles={"post-ideator": PermissionSet()}),
        service=ServiceConfig(),
    )


def test_node_reads_digest_and_writes_ideas(tmp_path, monkeypatch):
    from staffd.tools import workspace

    workspace.configure_permissions(
        PermissionsConfig(
            roles={"post-ideator": PermissionSet(write_roots=[tmp_path / "to-post"])}
        )
    )
    replies = [
        '{"tool": "read_latest_digest", "args": {}}',
        '{"tool": "save_ideas", "args": {"content": "## Ideas\\n- one\\n- two\\n- three"}}',
        "wrote /Users/xnch/to-post/2026-12-21-ideas.md",
    ]
    model = _Scripted(replies)
    monkeypatch.setattr(
        post_ideator, "invoke_with_resilience", lambda role, cfg, msgs, **kw: model.invoke(msgs)
    )
    out = post_ideator.post_ideator_node(
        {"messages": [HumanMessage("draft ideas")]}, {"configurable": {"app_config": _cfg()}}
    )
    written = list((tmp_path / "to-post").glob("*-ideas.md"))
    assert written and "## Ideas" in written[0].read_text()
    assert "ideas.md" in out["result"]


def test_validate_save_ideas_requires_content():
    assert post_ideator._validate("read_latest_digest", {}) is None
    assert post_ideator._validate("save_ideas", {}) is not None
    assert post_ideator._validate("save_ideas", {"content": "x"}) is None


def test_graph_starts_at_direct_agent(monkeypatch):
    from langgraph.checkpoint.memory import InMemorySaver
    from staffd.graph import build_graph

    calls = []

    def fake_node(state, config):
        calls.append(state.get("direct_agent"))
        return {"result": "done"}

    monkeypatch.setattr(post_ideator, "post_ideator_node", fake_node)
    from staffd import supervisor as supervisor_mod

    monkeypatch.setattr(
        supervisor_mod, "invoke_with_resilience",
        lambda role, cfg, msgs, **kw: _Scripted(["FINISH"]).invoke(msgs),
    )
    graph = build_graph(_cfg(), InMemorySaver())
    out = graph.invoke(
        {"messages": [HumanMessage("go")], "direct_agent": "post-ideator"},
        config={"configurable": {"thread_id": "d1", "app_config": _cfg()}},
    )
    assert calls == ["post-ideator"]
    assert out["result"] == "done"
