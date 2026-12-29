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
    cost_tier: int = 0  # relative cost rank (0 = free/local)


class RoleRequirements(BaseModel):
    native_tools: bool = False
    min_context: int = 0
    local_only: bool = False


class ModelSpec(BaseModel):
    provider: Provider
    model: str
    base_url: str
    api_key_env: str | None = None
    price_in_per_m: float = 0.0   # USD per 1M input tokens
    price_out_per_m: float = 0.0  # USD per 1M output tokens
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
    # Chat picker name (qwen, ornith) -> role in ``roles`` for direct chat.
    chat_models: dict[str, str] = Field(default_factory=dict)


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
    a2a_token_env: str = "STAFFD_A2A_TOKEN"
    allow_unauthenticated: bool = False
    cors_origins: list[str] = Field(default_factory=list)
    trace_retention_days: int = 30


class OpencodeConfig(BaseModel):
    agents: list[str] = Field(default_factory=list)   # allow-listed opencode agents
    model: str = "opencode/builder"
    timeout_s: int = 300
    price_in_per_m: float = 0.0
    price_out_per_m: float = 0.0


class AudioConfig(BaseModel):
    base_url: str = "http://127.0.0.1:8765"   # llm-stack audio (STT/TTS on node-b)
    timeout_s: float = 120.0
    default_voice: str = "af_heart"


class PentagiConfig(BaseModel):
    """PentAGI API access and evidence-store settings."""

    base_url: str = "https://127.0.0.1:8443"
    provider: str = "openai"  # must match a provider configured in PentAGI
    token_env: str = "PENTAGI_API_TOKEN"
    ca_bundle: Path | None = None
    targets_file: Path = Path("~/.xnch/chief-of-staff/state/pentagi-targets.yaml")
    ssh_host: str = "node-b"
    evidence_root: str = "~/recon/results"  # path ON node-b, never expanduser'd locally


class WorkersConfig(BaseModel):
    max_concurrency: int = 3
    job_timeout_minutes: int = 30
    max_retries: int = Field(default=2, ge=0)
    retry_backoff_seconds: float = 2.0


class A2aConfig(BaseModel):
    """Agent card metadata and limits served over A2A."""

    exposed_skills: list[str] = Field(
        default_factory=lambda: ["researcher", "reviewer", "drafter"]
    )
    default_skill: str = "researcher"
    card_name: str = "staffd"
    card_description: str = "Research, review and drafting agents."
    card_version: str = "0.1.0"
    public_url: str = "http://127.0.0.1:4700/a2a"
    max_text_chars: int = 20000
    max_streams: int = Field(default=8, ge=1)
    streaming: bool = True
    delegate_urls: list[str] = Field(default_factory=list)
    # origin -> env var holding THAT peer's token. Never falls back to the
    # inbound A2A token: that credential authenticates callers to staffd.
    delegate_tokens: dict[str, str] = Field(default_factory=dict)


class A2aPolicy(BaseModel):
    """Ceiling on what work arriving over A2A may do, per origin."""

    allowed_mcp_tools: list[str] = Field(default_factory=lambda: ["ddg__*", "fetch__*"])
    allow_shell: bool = False
    allow_fleet: bool = False
    card: A2aConfig = Field(default_factory=A2aConfig)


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
    # Extra parent environment variable names this server may inherit, on top
    # of the built-in minimal allowlist (see staffd.mcp.client). None = default.
    env_allowlist: list[str] | None = None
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


class PodSpec(BaseModel):
    mission: str = ""
    model_role: str = "pod_supervisor"
    members: list[str] = Field(default_factory=list)
    pipeline: str = ""


class PodsConfig(BaseModel):
    pods: dict[str, PodSpec] = Field(default_factory=dict)


class BudgetConfig(BaseModel):
    daily_usd: float = 0.0    # 0 = disabled
    monthly_usd: float = 0.0  # 0 = disabled
    job_usd: float = 0.0      # 0 = disabled


class AppConfig(BaseModel):
    staff: dict[str, StaffSpec]
    models: ModelsConfig
    permissions: PermissionsConfig
    service: ServiceConfig
    workers: WorkersConfig = Field(default_factory=WorkersConfig)
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    opencode: OpencodeConfig = Field(default_factory=OpencodeConfig)
    audio: AudioConfig = Field(default_factory=AudioConfig)
    pentagi: PentagiConfig = Field(default_factory=PentagiConfig)
    a2a: A2aPolicy = Field(default_factory=A2aPolicy)
    schedules: SchedulesConfig = Field(default_factory=SchedulesConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    toolsets: ToolsetsConfig = Field(default_factory=ToolsetsConfig)
    pods: PodsConfig = Field(default_factory=PodsConfig)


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
    budget = BudgetConfig(**((staff_raw.get("budget") or {})))
    opencode = OpencodeConfig(**(staff_raw.get("opencode") or {}))
    audio = AudioConfig(**(staff_raw.get("audio") or {}))
    pentagi = PentagiConfig(**(staff_raw.get("pentagi") or {}))
    a2a = A2aPolicy(**(staff_raw.get("a2a") or {}))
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
    pods = PodsConfig(pods=(staff_raw.get("pods") or {}))
    return AppConfig(
        staff=staff,
        models=models,
        permissions=permissions,
        service=service,
        workers=workers,
        budget=budget,
        a2a=a2a,
        schedules=schedules,
        mcp=mcp,
        skills=skills,
        opencode=opencode,
        audio=audio,
        pentagi=pentagi,
        toolsets=toolsets,
        pods=pods,
    )
