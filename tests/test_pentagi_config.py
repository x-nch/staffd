"""PentAGI settings load from staff.yaml with safe defaults."""

from pathlib import Path

import yaml

from staffd.config import load_config

SRC = Path(__file__).parents[1] / "config"


def _config_dir(tmp_path: Path, pentagi: dict | None = None) -> Path:
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((SRC / name).read_text())
    staff = yaml.safe_load((SRC / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    if pentagi is not None:
        staff["pentagi"] = pentagi
    else:
        staff.pop("pentagi", None)
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def test_pentagi_defaults_when_block_missing(tmp_path):
    cfg = load_config(_config_dir(tmp_path))
    assert cfg.pentagi.base_url == "https://127.0.0.1:8443"
    assert cfg.pentagi.token_env == "PENTAGI_API_TOKEN"
    assert cfg.pentagi.ssh_host == "node-b"
    assert cfg.pentagi.evidence_root == "~/recon/results"


def test_pentagi_block_overrides(tmp_path):
    cfg = load_config(
        _config_dir(tmp_path, {"base_url": "https://127.0.0.1:9443", "provider": "local"})
    )
    assert cfg.pentagi.base_url == "https://127.0.0.1:9443"
    assert cfg.pentagi.provider == "local"
