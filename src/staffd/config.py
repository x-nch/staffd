from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel


class Provider(StrEnum):
    cloud = "cloud"
    llm_stack = "llm-stack"


class ModelSpec(BaseModel):
    provider: Provider
    model: str
    base_url: str
    api_key_env: str | None = None
    fallback: str | None = None


class ModelsConfig(BaseModel):
    default_role: str
    roles: dict[str, ModelSpec]


class PermissionSet(BaseModel):
    shell_allow: list[str] = []
    write_roots: list[Path] = []
    external: list[str] = []


class PermissionsConfig(BaseModel):
    roles: dict[str, PermissionSet]


class ServiceConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 4700


class StaffSpec(BaseModel):
    mission: str
    model_role: str
    workspace: Path | None = None


class StaffConfig(BaseModel):
    workspace: Path
    service: ServiceConfig
    staff: dict[str, StaffSpec]


class AppConfig(BaseModel):
    staff: dict[str, StaffSpec]
    models: ModelsConfig
    permissions: PermissionsConfig
    service: ServiceConfig


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


def load_config(config_dir: Path) -> AppConfig:
    staff_raw = _load_yaml(config_dir / "staff.yaml")
    workspace = Path(staff_raw["workspace"]).expanduser()
    staff = {
        name: StaffSpec(**spec, workspace=workspace)
        for name, spec in staff_raw["staff"].items()
    }
    models = ModelsConfig(**_load_yaml(config_dir / "models.yaml"))
    permissions = PermissionsConfig(**_load_yaml(config_dir / "permissions.yaml"))
    service = ServiceConfig(**staff_raw.get("service", {}))
    return AppConfig(staff=staff, models=models, permissions=permissions, service=service)
