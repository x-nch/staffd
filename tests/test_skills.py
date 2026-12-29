"""Skill discovery from SKILL.md dirs and the load_skill tool."""

import yaml
from langchain_core.messages import AIMessage, HumanMessage

from staffd.config import (
    AppConfig,
    ModelsConfig,
    ModelSpec,
    PermissionSet,
    PermissionsConfig,
    Provider,
    ServiceConfig,
    SkillsConfig,
    StaffSpec,
)
from staffd.skills import discover_skills, parse_skill_md
from staffd.tools.skills import load_skill_tool


SKILL = "---\nname: demo\ndescription: A demo skill\ntags: [a, b]\n---\n\n# Demo\n\nDo the thing.\n"


def test_parse_frontmatter_and_body():
    meta, body = parse_skill_md(SKILL)
    assert meta["name"] == "demo"
    assert meta["tags"] == ["a", "b"]
    assert body.lstrip().startswith("# Demo")


def test_parse_plain_markdown_without_frontmatter():
    meta, body = parse_skill_md("# Just a body\n")
    assert meta == {}
    assert body == "# Just a body\n"


def test_discover_first_dir_wins(tmp_path):
    (tmp_path / "a" / "demo").mkdir(parents=True)
    (tmp_path / "a" / "demo" / "SKILL.md").write_text(SKILL)
    (tmp_path / "b" / "demo").mkdir(parents=True)
    (tmp_path / "b" / "demo" / "SKILL.md").write_text(SKILL.replace("A demo skill", "second"))
    skills = discover_skills([tmp_path / "a", tmp_path / "b"])
    assert skills["demo"].description == "A demo skill"


def test_discover_missing_dir_is_ignored(tmp_path):
    assert discover_skills([tmp_path / "nope"]) == {}


def test_load_skill_tool_truncates_and_reports_unknown(tmp_path):
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "SKILL.md").write_text(SKILL + "x" * 100)
    skills = discover_skills([tmp_path])
    tool = load_skill_tool(skills, max_chars=50)
    assert "unknown skill" in tool.invoke({"name": "nope"})
    out = tool.invoke({"name": "demo"})
    assert out.startswith("# Skill: demo")
    assert len(out) <= 50 + 20


def _make_cfg() -> AppConfig:
    return AppConfig(
        staff={"ops": StaffSpec(mission="ops", model_role="ops")},
        models=ModelsConfig(
            default_role="supervisor",
            roles={
                "supervisor": ModelSpec(
                    provider=Provider.cloud, model="m", base_url="http://x"
                ),
            },
        ),
        permissions=PermissionsConfig(roles={"ops": PermissionSet()}),
        service=ServiceConfig(),
        skills=SkillsConfig(),
    )


class _Scripted:
    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.seen: list[list] = []

    def invoke(self, messages):
        self.seen.append(list(messages))
        return AIMessage(content=self.replies.pop(0))


def test_supervisor_loads_skill_then_routes(monkeypatch, tmp_path):
    from staffd import supervisor

    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "SKILL.md").write_text(SKILL)
    skills = discover_skills([tmp_path])
    model = _Scripted(['{"tool": "load_skill", "args": {"name": "demo"}}', "ops"])
    monkeypatch.setattr(
        supervisor,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    out = supervisor.supervisor_node(
        {"messages": [HumanMessage("do the demo")]},
        {"configurable": {"app_config": _make_cfg(), "skills": skills}},
    )

    assert out["next"] == "ops"
    assert any(
        isinstance(m, HumanMessage) and "# Skill: demo" in m.content for m in model.seen[1]
    )


def test_skills_config_parses_and_defaults(tmp_path):
    from staffd.config import load_config

    assert SkillsConfig().dirs == []
    assert SkillsConfig().max_chars == 8000

    (tmp_path / "models.yaml").write_text(yaml.safe_dump({"default_role": "a", "roles": {}}))
    (tmp_path / "permissions.yaml").write_text(yaml.safe_dump({"roles": {}}))
    (tmp_path / "staff.yaml").write_text(
        yaml.safe_dump(
            {
                "workspace": str(tmp_path / "ws"),
                "staff": {"ops": {"mission": "m", "model_role": "a"}},
                "skills": {"dirs": [str(tmp_path / "skills")], "max_chars": 1234},
            }
        )
    )
    cfg = load_config(tmp_path)
    assert cfg.skills.dirs == [tmp_path / "skills"]
    assert cfg.skills.max_chars == 1234


def test_malformed_skill_files_are_skipped(tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "SKILL.md").write_text("---\nname: x\n")          # unterminated frontmatter
    nonmap = tmp_path / "nonmap"
    nonmap.mkdir()
    (nonmap / "SKILL.md").write_text("---\njust a string\n---\nbody")
    good = tmp_path / "good"
    good.mkdir()
    (good / "SKILL.md").write_text(SKILL)
    skills = discover_skills([tmp_path])
    assert set(skills) == {"demo"}


def test_non_string_name_does_not_crash(tmp_path):
    d = tmp_path / "weird"
    d.mkdir()
    (d / "SKILL.md").write_text("---\nname: [a, b]\ndescription: {x: 1}\n---\nbody")
    skills = discover_skills([tmp_path])
    assert skills["weird"].name == "weird"
    assert skills["weird"].description == ""


def test_skill_catalog_is_bounded_and_lists_names_and_descriptions(tmp_path):
    from staffd.skills import skill_catalog

    for i in range(60):
        d = tmp_path / f"skill-{i:02d}"
        d.mkdir()
        (d / "SKILL.md").write_text(
            f"---\nname: skill-{i:02d}\ndescription: Description {i}\n---\nbody\n"
        )
    skills = discover_skills([tmp_path])
    catalog = skill_catalog(skills, max_entries=5, max_chars=1000)
    lines = catalog.splitlines()
    assert lines[0].startswith("Available skills")
    assert len(lines) == 6  # header + 5 entries
    assert "- skill-00: Description 0" in catalog

    tiny = skill_catalog(skills, max_entries=50, max_chars=60)
    assert len(tiny) <= 60
    assert skill_catalog({}) == ""


def test_supervisor_prompt_lists_discovered_skills(monkeypatch, tmp_path):
    from staffd import supervisor

    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "SKILL.md").write_text(SKILL)
    skills = discover_skills([tmp_path])
    model = _Scripted(["ops"])
    monkeypatch.setattr(
        supervisor,
        "invoke_with_resilience",
        lambda role, cfg, messages, **kwargs: model.invoke(messages),
    )

    supervisor.supervisor_node(
        {"messages": [HumanMessage("do the demo")]},
        {"configurable": {"app_config": _make_cfg(), "skills": skills}},
    )
    system_prompt = model.seen[0][0].content
    assert "- demo: A demo skill" in system_prompt
