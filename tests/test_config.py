from pathlib import Path

from staffd.config import load_config

CONFIG_DIR = Path(__file__).parents[1] / "config"


def test_loads_three_configs():
    cfg = load_config(CONFIG_DIR)
    assert "ops" in cfg.staff
    assert cfg.models.roles["supervisor"].provider == "cloud"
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
