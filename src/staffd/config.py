from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class Provider(StrEnum):
    cloud = "cloud"
    llm_stack = "llm-stack"


class Capabilities(BaseModel):
    native_tools: bool = False
    context_limit: int = 8192
    max_prompt_chars: int = 24000


class RoleRequirements(BaseModel):
    native_tools: bool = False
    min_context: int = 0


class ModelSpec(BaseModel):
    provider: Provider
    model: str
    base_url: str
    api_key_env: str | None = None
    fallback: str | list[str] | None = None
    capabilities: Capabilities = Field(default_factory=Capabilities)
    requires: RoleRequirements = Field(default_factory=RoleRequirements)


def fallback_names(spec: ModelSpec) -> list[str]:
    if spec.fallback is None:
        return []
    if isinstance(spec.fallback, str):
        return [spec.fallback]
    return list(spec.fallback)


class ModelsConfig(BaseModel):
    default_role: str
    roles: dict[str, ModelSpec]


class FleetHost(BaseModel):
    address: str
    user: str = "x-nch"
    jump: str | None = None  # e.g. "x-nch@192.168.1.10"


class FleetTarget(BaseModel):
    defaults: dict[str, FleetHost] = Field(default_factory=dict)  # name -> host
    roles: dict[str, list[str]] = Field(default_factory=dict)  # role -> allowed host names


class HostPolicy(BaseModel):
    shell_allow: list[str] = Field(default_factory=list)


class PermissionSet(BaseModel):
    shell_allow: list[str] = []
    write_roots: list[Path] = []
    external: list[str] = []
    fleet: HostPolicy = Field(default_factory=HostPolicy)


class PermissionsConfig(BaseModel):
    roles: dict[str, PermissionSet]
    hosts: FleetTarget = Field(default_factory=FleetTarget)


class ServiceConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 4700
    token_env: str = "STAFFD_API_TOKEN"
    allow_unauthenticated: bool = False


class WorkersConfig(BaseModel):
    max_concurrency: int = 3
    job_timeout_minutes: int = 30
    max_retries: int = Field(default=2, ge=0)
    retry_backoff_seconds: float = 2.0


class MisfirePolicy(StrEnum):
    skip = "skip"
    run_once = "run_once"
    run_all = "run_all"


class ScheduleEntry(BaseModel):
    name: str
    cron: str
    agent: str = "supervisor"
    prompt: str
    enabled: bool = True
    misfire_policy: MisfirePolicy = MisfirePolicy.run_once


class SchedulesConfig(BaseModel):
    entries: list[ScheduleEntry] = Field(default_factory=list)


class McpServerSpec(BaseModel):
    name: str
    command: list[str]
    env: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    read_only_tools: list[str] = Field(default_factory=list)
    approval_tools: list[str] = Field(default_factory=lambda: ["*"])


class McpConfig(BaseModel):
    servers: list[McpServerSpec] = Field(default_factory=list)


class SkillsConfig(BaseModel):
    dirs: list[Path] = Field(default_factory=list)
    max_chars: int = 8000


class BashParam(BaseModel):
    type: str = "string"          # string | integer | number | boolean
    required: bool = True
    description: str = ""


class BashToolSpec(BaseModel):
    name: str
    description: str = ""
    command: str                                  # "df -h {path}"
    params: dict[str, BashParam] = Field(default_factory=dict)


class ToolsetSpec(BaseModel):
    python: list[str] = Field(default_factory=list)      # "module:function"
    bash: list[BashToolSpec] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)         # "server__tool"


class ToolsetAssignments(BaseModel):
    roles: dict[str, list[str]] = Field(default_factory=dict)


class ToolsetsConfig(BaseModel):
    toolsets: dict[str, ToolsetSpec] = Field(default_factory=dict)
    agents: ToolsetAssignments = Field(default_factory=ToolsetAssignments)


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
    workers: WorkersConfig = Field(default_factory=WorkersConfig)
    schedules: SchedulesConfig = Field(default_factory=SchedulesConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    toolsets: ToolsetsConfig = Field(default_factory=ToolsetsConfig)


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
    workers = WorkersConfig(**staff_raw.get("workers", {}))
    schedule_path = config_dir / "schedule.yaml"
    schedules = SchedulesConfig()
    if schedule_path.exists():
        raw = _load_yaml(schedule_path)
        if isinstance(raw, dict):
            schedules = SchedulesConfig(entries=raw.get("schedules", raw.get("entries", [])))
        else:
            schedules = SchedulesConfig(entries=raw)
    mcp = McpConfig()
    mcp_path = config_dir / "mcp.yaml"
    if mcp_path.exists():
        mcp = McpConfig(**_load_yaml(mcp_path))
    skills = SkillsConfig(**staff_raw.get("skills", {}))
    toolsets = ToolsetsConfig()
    if (p := config_dir / "toolsets.yaml").exists():
        raw = _load_yaml(p)
        toolsets = ToolsetsConfig(**raw) if isinstance(raw, dict) else ToolsetsConfig()
    return AppConfig(
        staff=staff,
        models=models,
        permissions=permissions,
        service=service,
        workers=workers,
        schedules=schedules,
        mcp=mcp,
        skills=skills,
        toolsets=toolsets,
    )
