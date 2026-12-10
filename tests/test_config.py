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
