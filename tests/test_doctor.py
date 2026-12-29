"""staffd doctor: config + environment validation without starting the server."""

from pathlib import Path

import pytest
import yaml

from staffd.doctor import DoctorReport, main, run_doctor


def _write_config(tmp_path: Path, **overrides) -> Path:
    cfg = tmp_path / "config"
    cfg.mkdir()
    models = {
        "default_role": "supervisor",
        "roles": {
            "supervisor": {
                "provider": "llm-stack",
                "model": "qwen3-14b",
                "base_url": "http://127.0.0.1:8765",
                "fallback": "supervisor-local",
                "capabilities": {"context_limit": 65536, "max_prompt_chars": 24000},
            },
            "supervisor-local": {
                "provider": "llm-stack",
                "model": "ornith",
                "base_url": "http://127.0.0.1:8765",
                "capabilities": {"context_limit": 65536, "max_prompt_chars": 24000},
            },
            "cloud": {
                "provider": "cloud",
                "model": "big-pickle",
                "base_url": "https://example.invalid/v1",
                "api_key_env": "STAFFD_TEST_API_KEY",
                "capabilities": {"context_limit": 32768, "max_prompt_chars": 24000},
            },
        },
        "chat_models": {"qwen": "supervisor"},
    }
    staff = {
        "workspace": str(tmp_path / "workspace"),
        "service": {"host": "127.0.0.1", "port": 4700},
        "staff": {
            "supervisor": {"mission": "route", "model_role": "supervisor"},
            "ops": {"mission": "ops", "model_role": "supervisor-local"},
        },
        "skills": {"dirs": [str(tmp_path / "skills")], "max_chars": 8000},
        "opencode": {"agents": ["chief-of-staff"]},
    }
    permissions = {
        "roles": {
            "supervisor": {"shell_allow": []},
            "ops": {"shell_allow": ["df -h*"], "write_roots": [str(tmp_path / "drafts")]},
        },
        "hosts": {"defaults": {"node-a": {"address": "192.168.1.10"}}},
    }
    mcp = {
        "servers": [
            {"name": "fetch", "command": ["uvx", "mcp-server-fetch"], "read_only_tools": ["fetch"]}
        ]
    }
    schedule = {
        "schedules": [
            {
                "name": "morning",
                "cron": "30 7 * * *",
                "agent": "chief-of-staff",
                "prompt": "briefing",
                "enabled": False,
            }
        ]
    }
    toolsets = {
        "toolsets": {"research": {"python": ["staffd.tools.web:web_search"]}},
        "agents": {"roles": {"ops": ["research"]}},
    }
    (tmp_path / "skills" / "demo").mkdir(parents=True)
    (tmp_path / "workspace").mkdir()
    (tmp_path / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: A demo skill\n---\nbody\n"
    )
    for name, data in {
        "models.yaml": models,
        "staff.yaml": staff,
        "permissions.yaml": permissions,
        "mcp.yaml": mcp,
        "schedule.yaml": schedule,
        "toolsets.yaml": toolsets,
        **overrides,
    }.items():
        (cfg / name).write_text(yaml.safe_dump(data))
    return cfg


def _env(**extra: str) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", **extra}


def test_doctor_passes_on_valid_config(tmp_path):
    cfg = _write_config(tmp_path)
    report = run_doctor(cfg, env=_env(), probe=lambda spec: True)
    assert report.failures == 0
    joined = "\n".join(report.lines)
    assert "PASS config loaded" in joined
    assert "PASS model role 'supervisor'" in joined
    assert "PASS model role 'cloud'" not in joined  # not reachable: no API key
    assert "WARN model role 'cloud'" in joined
    assert "PASS MCP server 'fetch'" in joined
    assert "PASS skills discovered: 1" in joined
    assert "PASS schedule 'morning'" in joined
    assert "PASS toolset 'research'" in joined
    assert "PASS workspace exists" in joined
    assert "PASS opencode binary" in joined
    assert report.exit_code == 0


def test_doctor_never_prints_secret_values(tmp_path):
    cfg = _write_config(tmp_path)
    report = run_doctor(
        cfg, env={"PATH": "/usr/bin:/bin", "STAFFD_TEST_API_KEY": "s3cret-value"}, probe=lambda s: True
    )
    assert "s3cret-value" not in "\n".join(report.lines)
    assert "PASS model role 'cloud'" in "\n".join(report.lines)


def test_doctor_fails_on_unknown_staff_model_role(tmp_path):
    cfg = _write_config(tmp_path)
    staff_yaml = yaml.safe_load((cfg / "staff.yaml").read_text())
    staff_yaml["staff"]["ops"]["model_role"] = "missing-role"
    (cfg / "staff.yaml").write_text(yaml.safe_dump(staff_yaml))
    report = run_doctor(cfg, env=_env(), probe=lambda s: True)
    assert report.failures >= 1
    assert any("missing-role" in line for line in report.lines)


def test_doctor_fails_on_unavailable_required_model_role(tmp_path):
    cfg = _write_config(tmp_path)
    models = yaml.safe_load((cfg / "models.yaml").read_text())
    models["roles"]["only-cloud"] = {
        "provider": "cloud",
        "model": "x",
        "base_url": "https://example.invalid/v1",
        "api_key_env": "STAFFD_TEST_API_KEY",
    }
    models["chat_models"]["cloudy"] = "only-cloud"
    (cfg / "models.yaml").write_text(yaml.safe_dump(models))
    report = run_doctor(cfg, env=_env(), probe=lambda s: True)
    assert any(
        line.startswith("FAIL model role 'only-cloud'") for line in report.lines
    )
    assert report.exit_code == 1


def test_doctor_warns_on_unavailable_unused_model_role(tmp_path):
    cfg = _write_config(tmp_path)
    models = yaml.safe_load((cfg / "models.yaml").read_text())
    models["roles"]["only-cloud"] = {
        "provider": "cloud",
        "model": "x",
        "base_url": "https://example.invalid/v1",
        "api_key_env": "STAFFD_TEST_API_KEY",
    }
    (cfg / "models.yaml").write_text(yaml.safe_dump(models))
    report = run_doctor(cfg, env=_env(), probe=lambda s: True)
    assert any(
        line.startswith("WARN model role 'only-cloud'") for line in report.lines
    )
    assert report.exit_code == 0


def test_doctor_fails_on_bad_cron(tmp_path):
    cfg = _write_config(tmp_path)
    schedule = {"schedules": [{"name": "bad", "cron": "not a cron", "prompt": "x"}]}
    (cfg / "schedule.yaml").write_text(yaml.safe_dump(schedule))
    report = run_doctor(cfg, env=_env(), probe=lambda s: True)
    assert any("invalid cron" in line for line in report.lines)
    assert report.exit_code == 1


def test_doctor_fails_on_unknown_toolset_assignment(tmp_path):
    cfg = _write_config(tmp_path)
    toolsets = {"toolsets": {}, "agents": {"roles": {"ops": ["ghost"]}}}
    (cfg / "toolsets.yaml").write_text(yaml.safe_dump(toolsets))
    report = run_doctor(cfg, env=_env(), probe=lambda s: True)
    assert any("unknown toolset 'ghost'" in line for line in report.lines)
    assert report.exit_code == 1


def test_doctor_fails_on_missing_mcp_command(tmp_path):
    cfg = _write_config(tmp_path)
    mcp = {"servers": [{"name": "ghost", "command": ["definitely-not-a-real-binary-xyz"]}]}
    (cfg / "mcp.yaml").write_text(yaml.safe_dump(mcp))
    report = run_doctor(cfg, env=_env(), probe=lambda s: True)
    assert any("FAIL MCP server 'ghost'" in line for line in report.lines)
    assert report.exit_code == 1


def test_doctor_fails_when_config_cannot_load(tmp_path, capsys):
    cfg = tmp_path / "config"
    cfg.mkdir()
    report = run_doctor(cfg, env=_env(), probe=lambda s: True)
    assert report.failures == 1
    assert report.exit_code == 1
    code = main(["--config-dir", str(cfg)])
    assert code == 1
    out = capsys.readouterr().out
    assert "Summary: 0 passed, 0 warnings, 1 failed" in out


def test_doctor_main_prints_report(tmp_path, capsys):
    cfg = _write_config(tmp_path)
    code = main(["--config-dir", str(cfg)])
    out = capsys.readouterr().out
    assert f"config dir: {cfg}" in out
    assert "Summary:" in out
    assert code == 0


def test_doctor_report_counters():
    r = DoctorReport()
    r.ok("a")
    r.warn("b")
    r.fail("c")
    assert (r.passed, r.warnings, r.failures, r.exit_code) == (1, 1, 1, 1)
