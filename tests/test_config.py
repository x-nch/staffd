from pathlib import Path

from staffd.config import load_config

CONFIG_DIR = Path(__file__).parents[1] / "config"


def test_loads_three_configs():
    cfg = load_config(CONFIG_DIR)
    assert "ops" in cfg.staff
    sup = cfg.models.roles["supervisor"]
    assert sup.model and sup.base_url.startswith("http")  # endpoint may change with routing
    assert "git status*" in cfg.permissions.roles["ops"].shell_allow


def test_workspace_expands_home(tmp_path):
    cfg = load_config(CONFIG_DIR)
    assert cfg.staff["ops"].workspace == Path.home() / ".xnch/chief-of-staff"


def test_researcher_and_drafter_roles_configured():
    cfg = load_config(CONFIG_DIR)
    assert cfg.models.roles["researcher"].provider == "llm-stack"
    assert cfg.models.roles["drafter"].provider == "llm-stack"
    roots = [str(p) for p in cfg.permissions.roles["drafter"].write_roots]
    assert any(r.endswith("drafts") for r in roots)
    assert any(r.endswith("briefings") for r in roots)


def test_load_config_reads_workers(tmp_path):
    from pathlib import Path
    from staffd.config import load_config

    src = Path(__file__).parents[1] / "config"
    for name in ("models.yaml", "permissions.yaml", "staff.yaml"):
        (tmp_path / name).write_text((src / name).read_text())
    cfg = load_config(tmp_path)
    assert cfg.workers.max_concurrency >= 1
    assert cfg.workers.job_timeout_minutes == 30


def _write_minimal(tmp_path):
    import yaml

    (tmp_path / "models.yaml").write_text(yaml.safe_dump({"default_role": "a", "roles": {}}))
    (tmp_path / "staff.yaml").write_text(
        yaml.safe_dump(
            {
                "workspace": str(tmp_path / "ws"),
                "staff": {"ops": {"mission": "m", "model_role": "a"}},
            }
        )
    )
    (tmp_path / "permissions.yaml").write_text(yaml.safe_dump({"roles": {}}))


def _load(tmp_path, models=None, permissions=None, mcp=None, toolsets=None, a2a=None,
          opencode=None):
    import yaml

    from staffd.config import load_config

    tmp_path.mkdir(parents=True, exist_ok=True)
    if models is None:
        models = {"default_role": "a", "roles": {}}
    if mcp is not None:
        (tmp_path / "mcp.yaml").write_text(yaml.safe_dump(mcp))
    if toolsets is not None:
        (tmp_path / "toolsets.yaml").write_text(yaml.safe_dump(toolsets))
    (tmp_path / "models.yaml").write_text(yaml.safe_dump(models))
    staff_raw = {
        "workspace": str(tmp_path / "ws"),
        "staff": {"ops": {"mission": "m", "model_role": "a"}},
    }
    if a2a is not None:
        staff_raw["a2a"] = a2a
    if opencode is not None:
        staff_raw["opencode"] = opencode
    (tmp_path / "staff.yaml").write_text(yaml.safe_dump(staff_raw))
    (tmp_path / "permissions.yaml").write_text(
        yaml.safe_dump(permissions if permissions is not None else {"roles": {}})
    )
    return load_config(tmp_path)


def test_fallback_chain_accepts_string_and_list(tmp_path):
    from staffd.config import fallback_names
    cfg = _load(tmp_path, models={
        "default_role": "a",
        "roles": {
            "a": {"provider": "llm-stack", "model": "m", "base_url": "http://x", "fallback": "b"},
            "b": {"provider": "llm-stack", "model": "m", "base_url": "http://x",
                  "fallback": ["c", "d"]},
            "c": {"provider": "llm-stack", "model": "m", "base_url": "http://x"},
            "d": {"provider": "llm-stack", "model": "m", "base_url": "http://x"},
        },
    })
    assert fallback_names(cfg.models.roles["a"]) == ["b"]
    assert fallback_names(cfg.models.roles["b"]) == ["c", "d"]
    assert fallback_names(cfg.models.roles["c"]) == []


def test_capabilities_default_and_parse(tmp_path):
    cfg = _load(tmp_path, models={
        "default_role": "a",
        "roles": {
            "a": {"provider": "llm-stack", "model": "m", "base_url": "http://x"},
            "b": {"provider": "llm-stack", "model": "m", "base_url": "http://y",
                  "capabilities": {"native_tools": True, "context_limit": 65536},
                  "requires": {"min_context": 32768}},
        },
    })
    assert cfg.models.roles["a"].capabilities.context_limit == 8192
    assert cfg.models.roles["a"].capabilities.native_tools is False
    assert cfg.models.roles["b"].capabilities.native_tools is True
    assert cfg.models.roles["b"].requires.min_context == 32768


def test_fleet_permissions_parse_and_default(tmp_path):
    cfg = _load(tmp_path, permissions={
        "roles": {"ops": {"shell_allow": [], "fleet": {"shell_allow": ["df -h*"]}}},
        "hosts": {
            "defaults": {"node-b": {"address": "192.168.50.2", "jump": "x-nch@192.168.1.10"}},
            "roles": {"ops": ["node-b"]},
        },
    })
    assert cfg.permissions.roles["ops"].fleet.shell_allow == ["df -h*"]
    assert cfg.permissions.hosts.defaults["node-b"].jump == "x-nch@192.168.1.10"
    assert cfg.permissions.hosts.roles["ops"] == ["node-b"]
    # untouched role defaults to empty fleet policy
    assert cfg.permissions.roles.get("researcher") is None or cfg.permissions.roles["researcher"].fleet.shell_allow == []


def test_schedule_entries_parse_and_default(tmp_path):
    _write_minimal(tmp_path)  # existing helper for staff/models/permissions
    (tmp_path / "schedule.yaml").write_text(
        "schedules:\n"
        "  - {name: morning, cron: '30 7 * * *', prompt: 'briefing'}\n"
        "  - {name: weekly, cron: '0 18 * * 0', prompt: 'review', misfire_policy: skip, enabled: false}\n"
    )
    cfg = load_config(tmp_path)
    assert [e.name for e in cfg.schedules.entries] == ["morning", "weekly"]
    assert cfg.schedules.entries[0].agent == "supervisor"
    assert cfg.schedules.entries[0].misfire_policy.value == "run_once"
    assert cfg.schedules.entries[1].misfire_policy.value == "skip"
    assert cfg.schedules.entries[1].enabled is False


def test_no_schedule_file_is_empty(tmp_path):
    _write_minimal(tmp_path)
    assert load_config(tmp_path).schedules.entries == []


def test_mcp_servers_parse_and_default(tmp_path):
    cfg = _load(tmp_path, mcp={"servers": [
        {"name": "fetch", "command": ["uvx", "mcp-server-fetch"],
         "read_only_tools": ["fetch*"]},
    ]})
    s = cfg.mcp.servers[0]
    assert s.command == ["uvx", "mcp-server-fetch"]
    assert s.read_only_tools == ["fetch*"]
    assert s.approval_tools == ["*"]      # default: everything else needs approval
    assert s.enabled is True


def test_no_mcp_file_is_empty(tmp_path):
    assert _load(tmp_path).mcp.servers == []


def test_toolsets_parse_and_default(tmp_path):
    cfg = _load(tmp_path, toolsets={
        "toolsets": {
            "research": {
                "python": ["staffd.tools.workspace:write_draft"],
                "bash": [{"name": "disk", "command": "df -h {path}",
                          "params": {"path": {"type": "string"}}}],
                "mcp": ["ddg__search"],
            },
        },
        "agents": {"roles": {"researcher": ["research"]}},
    })
    ts = cfg.toolsets.toolsets["research"]
    assert ts.python == ["staffd.tools.workspace:write_draft"]
    assert ts.bash[0].params["path"].required is True
    assert cfg.toolsets.agents.roles["researcher"] == ["research"]
    # no file -> empty
    assert _load(tmp_path / "other").toolsets.toolsets == {}


def test_a2a_card_parses_from_staff_yaml(tmp_path):
    cfg = _load(
        tmp_path,
        a2a={"card": {"exposed_skills": ["researcher"], "max_text_chars": 5000, "max_streams": 2}},
    )
    assert cfg.a2a.card.exposed_skills == ["researcher"]
    assert cfg.a2a.card.max_text_chars == 5000
    assert cfg.a2a.card.max_streams == 2
    assert cfg.a2a.card.card_name == "staffd"


def test_a2a_card_defaults_when_missing(tmp_path):
    cfg = _load(tmp_path)
    assert cfg.a2a.card.exposed_skills == ["researcher", "reviewer", "drafter"]
    assert cfg.a2a.card.default_skill == "researcher"
    assert cfg.a2a.card.card_description == "Research, review and drafting agents."
    assert cfg.a2a.card.card_version == "0.1.0"
    assert cfg.a2a.card.public_url == "http://127.0.0.1:4700/a2a"
    assert cfg.a2a.card.max_text_chars == 20000
    assert cfg.a2a.card.max_streams == 8


def test_opencode_agents_parse_and_default(tmp_path):
    cfg = _load(tmp_path / "a", opencode={"agents": ["night-shift"], "timeout_s": 42})
    assert cfg.opencode.agents == ["night-shift"]
    assert cfg.opencode.timeout_s == 42
    cfg = _load(tmp_path / "b")
    assert cfg.opencode.agents == []
    assert cfg.opencode.timeout_s == 300


def test_chat_models_parse_and_default(tmp_path):
    cfg = _load(
        tmp_path / "a",
        models={"default_role": "a", "roles": {}, "chat_models": {"qwen": "sup"}},
    )
    assert cfg.models.chat_models == {"qwen": "sup"}
    assert _load(tmp_path / "b").models.chat_models == {}


def test_real_config_grants_no_python_pytest_allowlist():
    cfg = load_config(CONFIG_DIR)
    offenders = {
        role: [pat for pat in spec.shell_allow if "-m pytest" in pat]
        for role, spec in cfg.permissions.roles.items()
        if any("-m pytest" in pat for pat in spec.shell_allow)
    }
    assert offenders == {}
