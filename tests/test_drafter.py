import pytest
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
from staffd.permissions import PermissionDenied
from staffd.tools import workspace


class _Scripted(FakeMessagesListChatModel):
    """Returns scripted responses in order, cycling once exhausted."""


def _scripted(responses: list[str]) -> _Scripted:
    return _Scripted(responses=[AIMessage(content=r) for r in responses])


def make_cfg() -> AppConfig:
    return AppConfig(
        staff={"drafter": StaffSpec(mission="draft", model_role="drafter")},
        models=ModelsConfig(
            default_role="drafter",
            roles={
                "drafter": ModelSpec(
                    provider=Provider.llm_stack, model="coder-14b", base_url="http://x"
                )
            },
        ),
        permissions=PermissionsConfig(roles={"drafter": PermissionSet()}),
        service=ServiceConfig(),
    )


def _configure(tmp_path) -> None:
    workspace.configure_permissions(
        PermissionsConfig(
            roles={
                "drafter": PermissionSet(
                    write_roots=[tmp_path / "drafts", tmp_path / "briefings"]
                )
            }
        )
    )


def test_write_draft_writes_under_drafts(tmp_path):
    _configure(tmp_path)

    out = workspace.write_draft.invoke(
        {"slug": "email-reply", "content": "Hi boss", "role": "drafter"}
    )

    path = tmp_path / "drafts/email-reply.md"
    assert path.read_text() == "Hi boss"
    assert str(path) in out


def test_write_draft_writes_under_briefings(tmp_path):
    _configure(tmp_path)

    out = workspace.write_draft.invoke(
        {"slug": "weekly", "content": "Briefing body", "role": "drafter", "kind": "briefings"}
    )

    path = tmp_path / "briefings/weekly.md"
    assert path.read_text() == "Briefing body"
    assert str(path) in out
    assert not (tmp_path / "drafts/weekly.md").exists()


def test_write_draft_refuses_to_overwrite_without_flag(tmp_path):
    _configure(tmp_path)
    workspace.write_draft.invoke({"slug": "note", "content": "first", "role": "drafter"})
    out = workspace.write_draft.invoke({"slug": "note", "content": "second", "role": "drafter"})
    assert out.startswith("refused:")
    assert (tmp_path / "drafts/note.md").read_text() == "first"

    out = workspace.write_draft.invoke(
        {"slug": "note", "content": "second", "role": "drafter", "overwrite": True}
    )
    assert out.startswith("wrote ")
    assert (tmp_path / "drafts/note.md").read_text() == "second"


def test_write_draft_never_overwrites_pending_approval(tmp_path):
    _configure(tmp_path)
    path = tmp_path / "drafts/outbound.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Send email\nStatus: pending approval\nTarget: x\n---\nbody\n")
    with pytest.raises(PermissionDenied):
        workspace.write_draft.invoke(
            {"slug": "outbound", "content": "new", "role": "drafter", "overwrite": True}
        )
    assert "Status: pending approval" in path.read_text()


def test_write_draft_rejects_unknown_kind(tmp_path):
    _configure(tmp_path)

    with pytest.raises(PermissionDenied):
        workspace.write_draft.invoke(
            {"slug": "ok", "content": "x", "role": "drafter", "kind": "secrets"}
        )


@pytest.mark.parametrize("kind", ["drafts", "briefings"])
def test_write_draft_rejects_path_escape_in_every_root(tmp_path, kind):
    _configure(tmp_path)

    with pytest.raises(PermissionDenied):
        workspace.write_draft.invoke(
            {"slug": "../escape", "content": "x", "role": "drafter", "kind": kind}
        )

    assert not (tmp_path / "escape.md").exists()
    assert not (tmp_path.parent / "escape.md").exists()


@pytest.mark.parametrize(
    "slug", ["../escape", "nested/path", "..", "", "  ", "a\\b", ".hidden", "with\x00nul"]
)
def test_write_draft_rejects_unsafe_slugs(tmp_path, slug):
    _configure(tmp_path)

    with pytest.raises(PermissionDenied):
        workspace.write_draft.invoke(
            {"slug": slug, "content": "nope", "role": "drafter"}
        )

    assert not (tmp_path / "escape.md").exists()
    assert not (tmp_path.parent / "escape.md").exists()


def test_write_draft_denies_unknown_role(tmp_path):
    _configure(tmp_path)

    with pytest.raises(PermissionDenied):
        workspace.write_draft.invoke({"slug": "ok", "content": "x", "role": "nobody"})


def test_write_draft_denies_role_without_write_roots(tmp_path):
    workspace.configure_permissions(
        PermissionsConfig(roles={"drafter": PermissionSet()})
    )

    with pytest.raises(PermissionDenied):
        workspace.write_draft.invoke({"slug": "ok", "content": "x", "role": "drafter"})


def test_drafter_node_writes_draft_file(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    call = (
        '{"tool": "write_draft", "args": {"slug": "brief-1", '
        '"content": "# Brief\\nAll good", "role": "drafter"}}'
    )
    model = _scripted([call, "saved drafts/brief-1.md"])
    monkeypatch.setattr(
        staff.drafter,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.drafter.drafter_node(
        {"messages": [HumanMessage("draft a brief")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"] == "saved drafts/brief-1.md"
    assert (tmp_path / "drafts/brief-1.md").read_text() == "# Brief\nAll good"


def test_drafter_node_rejects_non_drafter_role(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    call = (
        '{"tool": "write_draft", "args": {"slug": "x", '
        '"content": "y", "role": "ops"}}'
    )
    model = _scripted([call])
    monkeypatch.setattr(
        staff.drafter,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.drafter.drafter_node(
        {"messages": [HumanMessage("draft it")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"].startswith("invalid tool call:")
    assert "role" in out["result"]
    assert not (tmp_path / "drafts/x.md").exists()


def test_drafter_node_reports_denied_write(monkeypatch, tmp_path):
    from staffd import staff

    _configure(tmp_path)
    seen: list = []

    class _Recording(_Scripted):
        def invoke(self, messages, *args, **kwargs):
            seen.append(messages)
            return super().invoke(messages, *args, **kwargs)

    call = (
        '{"tool": "write_draft", "args": {"slug": "../escape", '
        '"content": "x", "role": "drafter"}}'
    )
    model = _Recording(
        responses=[AIMessage(content=call), AIMessage(content="could not save the draft")]
    )
    monkeypatch.setattr(
        staff.drafter,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = staff.drafter.drafter_node(
        {"messages": [HumanMessage("draft it")]},
        {"configurable": {"app_config": make_cfg()}},
    )

    assert out["result"] == "could not save the draft"
    assert not (tmp_path / "escape.md").exists()
    assert not (tmp_path.parent / "escape.md").exists()
    assert any(
        isinstance(m, HumanMessage) and "permission denied" in m.content for m in seen[1]
    )
