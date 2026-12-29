import contextlib
import hmac
import json
import logging
import os
import queue
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

import yaml
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field

from . import audio, metrics, spend, traces, trust
from .a2a.card import agent_card
from .a2a.client import A2aClient
from .a2a.rpc import dispatch as dispatch_rpc
from .a2a.rpc import dispatch_stream as dispatch_stream_rpc
from .a2a.rpc import handle_rpc, handle_rpc_stream
from .config import ScheduleEntry, ToolsetsConfig, load_config
from .crm import CrmStore
from .graph import build_graph
from .jobs import EventJobOutcome, Job, JobStatus, JobStore
from .logging import setup_logging
from .mcp import McpRegistry
from .models import ModelUnavailable, _BREAKER
from .permissions import PermissionDenied
from .spend import BudgetExceeded
from .scheduler import Scheduler
from .state import final_result
from .skills import discover_skills
from .tools import crm as crm_tools
from .tools import fleet, shell, workspace
from .tools import pentagi as pentagi_tools
from .tools.a2a_delegate import is_allowlisted, url_origin
from .tools.opencode_dispatch import (
    OpencodeDenied,
    configure_opencode,
    opencode_dispatch_tool,
)
from .toolsets import ToolsetError, ToolsetRegistry
from .topology import build_topology
from .worker import WorkerPool

logger = logging.getLogger("staffd.api")

_TICK_SECONDS = 30

_TRUNCATED = "[truncated]"

_JOB_EVENTS_POLL_S = 0.25
_JOB_EVENTS_HEARTBEAT_S = 5.0
_JOB_EVENTS_MAX_WAIT_S = 30.0
_TERMINAL_JOB_STATUSES = frozenset(
    {JobStatus.done, JobStatus.failed, JobStatus.cancelled}
)

_T = TypeVar("_T")


class _PermitReleasingResponse(StreamingResponse):
    """StreamingResponse that runs ``on_close`` exactly once when the call ends.

    On client disconnect Starlette cancels the body iterator without closing it,
    so a permit released in the generator's ``finally`` would only come back when
    the suspended generator is garbage-collected. Releasing in ``__call__``'s
    finally makes the hand-back deterministic for disconnects and normal ends.
    """

    def __init__(self, *args: Any, on_close: Callable[[], None], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._on_close = on_close
        self._close_lock = threading.Lock()
        self._closed = False

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with self._close_lock:
                if not self._closed:
                    self._closed = True
                    self._on_close()


def _invoke_as(
    origin: str,
    fn: Callable[[], _T],
    cancel_check: Callable[[], bool] | None = None,
    scope_id: str = "",
) -> _T:
    """Run ``fn`` with the trust origin and cancel check set, restoring after."""
    previous = trust.current_origin()
    trust.set_origin(origin or "")
    token = trust.set_cancel_check(cancel_check)
    try:
        with spend.scoped(scope_id):
            return fn()
    finally:
        trust.reset_cancel_check(token)
        trust.set_origin(previous)


def make_subgraph_runner(graph: CompiledStateGraph) -> Callable[[str, str, dict], str]:
    """Build the dispatch runner that runs a staff agent as an isolated sub-session."""

    def _run_subgraph(agent: str, prompt: str, parent_cfg: dict) -> str:
        thread = f"{parent_cfg.get('thread_id', 'main')}:sub:{uuid.uuid4().hex[:8]}"
        sub_cfg = {"configurable": {**parent_cfg, "thread_id": thread}}
        token = trust.set_in_subagent(True)
        try:
            out = graph.invoke(
                {
                    "messages": [HumanMessage(f"[dispatch as {agent}] {prompt}")],
                    "dispatch_depth": sub_cfg["configurable"].get("dispatch_depth", 0),
                },
                config=sub_cfg,
            )
        finally:
            trust.reset_in_subagent(token)
        interrupts = out.get("__interrupt__") or []
        if interrupts:
            value = getattr(interrupts[0], "value", interrupts[0])
            draft = value.get("draft") if isinstance(value, dict) else value
            return (
                f"dispatch stopped: the sub-agent needs approval (draft: {draft}); "
                f"sub-thread {thread} is waiting and cannot be resumed from a dispatch"
            )
        if out.get("result"):
            return out["result"]
        messages = out.get("messages") or []
        return messages[-1].content if messages else ""

    return _run_subgraph


def _task_text(task: dict) -> str:
    """The text a peer's A2A task returned: artifact parts first, then the status message."""
    texts: list[str] = []
    artifacts = task.get("artifacts")
    for artifact in artifacts if isinstance(artifacts, list) else []:
        parts = artifact.get("parts") if isinstance(artifact, dict) else None
        for part in parts if isinstance(parts, list) else []:
            if isinstance(part, dict) and part.get("text"):
                texts.append(str(part["text"]))
    status = task.get("status")
    state = status.get("state") if isinstance(status, dict) else None
    if not texts:
        message = status.get("message") if isinstance(status, dict) else None
        parts = message.get("parts") if isinstance(message, dict) else None
        for part in parts if isinstance(parts, list) else []:
            if isinstance(part, dict) and part.get("text"):
                texts.append(str(part["text"]))
    body = "\n".join(texts) or "no message"
    if state in {"TASK_STATE_AUTH_REQUIRED", "TASK_STATE_INPUT_REQUIRED"}:
        return (
            f"the PEER agent is waiting ({state}): {body}\n"
            "This is the remote agent's state, NOT a staffd approval - "
            "no staffd resume will unblock it."
        )
    if texts:
        return "\n".join(texts)
    return f"A2A task {task.get('id', 'unknown')} ended in {state or 'unknown state'} with no text"


def _load_toolsets(config_dir: Path) -> ToolsetsConfig:
    """Read only ``toolsets.yaml`` from the config dir (the reload unit).

    A missing file means "no toolsets" (an empty config); a file that exists
    but is empty or not a mapping is a mistake and raises, so a reload never
    silently swaps in an empty registry because the file was truncated.
    """
    path = config_dir / "toolsets.yaml"
    if not path.exists():
        return ToolsetsConfig()
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        got = "an empty file" if raw is None else type(raw).__name__
        raise ValueError(f"{path} must contain a mapping, got {got}")
    return ToolsetsConfig(**raw)


def require_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    service = request.app.state.config.service
    expected = os.environ.get(service.token_env) or None
    if expected is None:
        a2a_expected = os.environ.get(service.a2a_token_env)
        if a2a_expected and hmac.compare_digest(authorization or "", f"Bearer {a2a_expected}"):
            raise HTTPException(status_code=401, detail="the A2A token cannot authorize this route")
        if service.allow_unauthenticated:
            return  # explicit loopback-only opt-in - warned at startup
        raise HTTPException(
            status_code=401,
            detail=f"API token not configured ({service.token_env}) and "
            "unauthenticated access is not allowed",
        )
    if not hmac.compare_digest(authorization or "", f"Bearer {expected}"):
        raise HTTPException(
            status_code=401,
            detail="invalid or missing token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_a2a_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """The A2A credential - always required, never valid for operator routes."""
    expected = os.environ.get(request.app.state.config.service.a2a_token_env)
    if not expected or not hmac.compare_digest(authorization or "", f"Bearer {expected}"):
        raise HTTPException(status_code=401, detail="invalid or missing A2A token",
                            headers={"WWW-Authenticate": "Bearer"})


class RunRequest(BaseModel):
    thread_id: str
    message: str
    mode: str = "background"
    agent: str = "supervisor"
    origin: str = ""
    style: str | None = None   # ephemeral model instruction; never persisted
    stream_tokens: bool = False   # assistant streams tokens (graph messages mode)


class EventRequest(BaseModel):
    event_id: str | None = None
    thread_id: str | None = None
    message: str
    agent: str = "supervisor"
    origin: str = ""


class ResumeRequest(BaseModel):
    thread_id: str
    decision: str


class JobResumeRequest(BaseModel):
    decision: str


class ApprovalDraftRequest(BaseModel):
    content: str


class VoiceControlRequest(BaseModel):
    muted: bool | None = None
    vad: bool | None = None
    wake: str | None = None


class SynthesizeRequest(BaseModel):
    text: str
    voice: str | None = None
    speed: float = 1.0


class ChatRequest(BaseModel):
    thread_id: str
    message: str
    agent: str = "supervisor"   # staff role, or "opencode:<allow-listed agent>"
    mode: str = "background"
    style: str | None = None   # ephemeral model instruction (e.g. voice style)
    ephemeral: bool = False


class CreateDealRequest(BaseModel):
    title: str
    company_id: str | None = None
    contact_id: str | None = None
    stage: str = "new"
    value_usd: float = 0.0
    notes: str = ""


class DynamicResponse(BaseModel):
    """Open dict for routes whose body is config- or peer-defined."""

    model_config = ConfigDict(extra="allow")


class HealthResponse(BaseModel):
    status: str
    staff: list[str]


class AgentCardInterface(BaseModel):
    url: str
    protocolBinding: str
    protocolVersion: str


class AgentCardCapabilities(BaseModel):
    streaming: bool
    pushNotifications: bool


class AgentCardSkill(BaseModel):
    id: str
    name: str
    description: str
    tags: list[str] | None = None


class AgentCardResponse(BaseModel):
    name: str
    description: str
    version: str
    supportedInterfaces: list[AgentCardInterface]
    capabilities: AgentCardCapabilities
    defaultInputModes: list[str]
    defaultOutputModes: list[str]
    skills: list[AgentCardSkill]
    securitySchemes: dict[str, Any]
    securityRequirements: list[dict[str, Any]]


class ScheduleEntryResponse(BaseModel):
    name: str
    cron: str
    enabled: bool
    last_run: datetime | None = None


class ScheduleResponse(BaseModel):
    entries: list[ScheduleEntryResponse]


class McpResponse(BaseModel):
    servers: list[str]
    tools: list[str]


class SpendBudgetResponse(BaseModel):
    daily_usd: float
    monthly_usd: float
    job_usd: float


class SpendRecordResponse(BaseModel):
    ts: str
    scope: str
    role: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


class SpendSummaryResponse(BaseModel):
    budget: SpendBudgetResponse
    today_usd: float
    month_usd: float
    by_role_today: dict[str, float]
    recent: list[SpendRecordResponse]


class AgentsResponse(BaseModel):
    staff: list[str]
    pods: list[str]
    opencode: list[str]
    chat_models: list[str]


class TopologyNode(BaseModel):
    id: str
    kind: str
    label: str
    mission: str | None = None
    pod: str | None = None
    model_role: str | None = None
    pipeline: str | None = None
    members: list[str] = Field(default_factory=list)


class TopologyEdge(BaseModel):
    source: str
    target: str
    kind: str


class ModelRoleInfo(BaseModel):
    model: str
    provider: str
    local_only: bool
    cost_tier: int
    fallback: list[str] = Field(default_factory=list)


class TopologyResponse(BaseModel):
    nodes: list[TopologyNode]
    edges: list[TopologyEdge]
    model_roles: dict[str, ModelRoleInfo]


class CircuitEndpointHealth(BaseModel):
    key: str
    provider: str
    model: str
    state: Literal["closed", "half-open", "open"]
    failures: int
    calls: int
    cooldown_remaining_s: float = 0.0
    last_failures: list[dict[str, Any]] = Field(default_factory=list)


class GraphHealthResponse(BaseModel):
    endpoints: list[CircuitEndpointHealth]
    model_cost_usd: dict[str, float]


_LABEL_RE = re.compile(r'(?:^|,)\s*(\w+)="([^"]*)"')


def _label_value(label_str: str, name: str) -> str | None:
    for key, value in _LABEL_RE.findall(label_str):
        if key == name:
            return value
    return None


def _model_cost_by_model() -> dict[str, float]:
    """Aggregate MODEL_COST_USD samples by the ``model`` label (thread-safe)."""
    out: dict[str, float] = {}
    for label_str, value in metrics.MODEL_COST_USD._samples():
        model = _label_value(label_str, "model")
        if model is None:
            continue
        out[model] = out.get(model, 0.0) + value
    return out


class CrmDealResponse(BaseModel):
    id: str
    title: str
    company_id: str | None = None
    contact_id: str | None = None
    stage: str
    status: str
    value_usd: float
    notes: str
    created_at: str
    updated_at: str


class CrmActivityResponse(BaseModel):
    id: int
    deal_id: str | None = None
    company_id: str | None = None
    kind: str
    summary: str
    created_at: str


class CrmDealsResponse(BaseModel):
    deals: list[CrmDealResponse]


class CrmDealCreatedResponse(BaseModel):
    deal: CrmDealResponse


class CrmDealDetailResponse(BaseModel):
    deal: CrmDealResponse
    activities: list[CrmActivityResponse]


class AdminReloadResponse(BaseModel):
    toolsets: list[str]
    tools: list[str]
    roles: dict[str, int]


class RunAcceptedResponse(BaseModel):
    job_id: str
    thread_id: str
    status: str


class RunSyncResponse(BaseModel):
    thread_id: str
    result: str | None = None
    interrupt: dict[str, Any] | None = None


class EventAcceptedResponse(BaseModel):
    job_id: str
    thread_id: str
    event_id: str
    status: str
    duplicate: bool


class ChatOpencodeResponse(BaseModel):
    thread_id: str
    backend: str
    reply: str


class ChatEphemeralResponse(BaseModel):
    thread_id: str
    result: str | None = None
    ephemeral: Literal[True]


class ThreadMessageResponse(BaseModel):
    role: str
    content: str


class ThreadMessagesResponse(BaseModel):
    thread_id: str
    messages: list[ThreadMessageResponse]


class TranscribeResponse(BaseModel):
    text: str
    model: str | None = None


class JobSummary(BaseModel):
    id: str
    thread_id: str
    agent: str
    origin: str
    status: JobStatus
    draft_slug: str | None = None
    delivered: bool
    created_at: str
    prompt: str


class JobListResponse(BaseModel):
    jobs: list[JobSummary]
    total: int
    limit: int
    offset: int


class JobWithResult(Job):
    result: str | None = None


class JobDetailResponse(BaseModel):
    job: JobWithResult


class TraceTurn(BaseModel):
    turn: int
    role: str | None = None
    model: str | None = None
    provider: str | None = None
    completion: str | None = None
    tool_calls: list[dict] = Field(default_factory=list)
    latency_ms: int | None = None
    created_at: str


class TraceEvent(BaseModel):
    seq: int
    kind: str
    payload: dict
    created_at: str


class JobTraceResponse(BaseModel):
    job: JobSummary
    turns: list[TraceTurn]
    events: list[TraceEvent]


class CancelJobResponse(BaseModel):
    cancelled: bool


class DeliveredResponse(BaseModel):
    delivered: bool


class JobResumeStatusResponse(BaseModel):
    job_id: str
    status: str


class JobResumeDoneResponse(BaseModel):
    job_id: str
    status: str
    result: str | None


class ApprovalInfoResponse(BaseModel):
    job_id: str
    action: str
    draft: str
    draft_slug: str | None = None
    content: str


class ApprovalDraftResponse(BaseModel):
    content: str


_SSE_200 = {
    200: {
        "description": "Server-sent event stream",
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    }
}


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _message_role(message) -> str:
    if isinstance(message, HumanMessage):
        return "user"
    if isinstance(message, AIMessage):
        return "assistant"
    if isinstance(message, ToolMessage):
        return "tool"
    if isinstance(message, SystemMessage):
        return "system"
    return "other"


def _sse(event: str, payload: dict) -> str:
    """Format one server-sent event: ``data: {"event": "<name>", ...}\\n\\n``."""
    return f"data: {json.dumps({'event': event, **payload})}\n\n"


def _job_events_stream(
    store: JobStore,
    job_id: str,
    after_seq: int = 0,
    limit: int = 200,
) -> Iterator[str]:
    """Tail durable ``job_events`` for one job, closing with a ``done`` frame.

    Each stored event is emitted as ``seq``, ``job_id``, ``kind``, ``payload``
    (parsed from its JSON string) and ``created_at``. Polling sleeps between
    reads and has both a keepalive interval and a maximum wait so a stalled
    non-terminal job still closes cleanly; client disconnect simply abandons
    the generator without touching the store.
    """
    started = time.monotonic()
    last_activity = started
    seq = after_seq
    while True:
        events = store.events_since(job_id, seq, limit)
        for event in events:
            seq = event.seq
            try:
                payload: Any = json.loads(event.payload)
            except (TypeError, ValueError):
                payload = event.payload
            yield _sse(
                event.kind,
                {
                    "seq": event.seq,
                    "job_id": event.job_id,
                    "kind": event.kind,
                    "payload": payload,
                    "created_at": event.created_at,
                },
            )
        if events:
            last_activity = time.monotonic()
        job = store.get(job_id)
        terminal = job is None or job.status in _TERMINAL_JOB_STATUSES
        now = time.monotonic()
        timed_out = now - started >= _JOB_EVENTS_MAX_WAIT_S
        if len(events) == limit and terminal and not timed_out:
            continue  # drain the rest of a finished job without sleeping
        if terminal or timed_out:
            yield _sse("done", {"seq": store.latest_seq(job_id)})
            return
        if now - last_activity >= _JOB_EVENTS_HEARTBEAT_S:
            yield ": keepalive\n\n"
            last_activity = now
        time.sleep(_JOB_EVENTS_POLL_S)


def create_app(
    config_dir: Path | None = None, checkpointer: BaseCheckpointSaver | None = None
) -> FastAPI:
    config_dir = config_dir or Path(__file__).parents[2] / "config"
    cfg = load_config(config_dir)
    trust.configure_a2a(cfg.a2a)
    shell.configure_permissions(cfg.permissions)
    workspace.configure_permissions(cfg.permissions)
    fleet.configure_fleet(cfg.permissions.hosts)
    fleet.configure_permissions(cfg.permissions)
    configure_opencode(cfg.opencode.agents)
    pentagi_tools.configure_pentagi(cfg.pentagi)
    skills = discover_skills(cfg.skills.dirs)
    setup_logging(cfg.staff["ops"].workspace / "state/logs/staffd.log")

    stack = contextlib.ExitStack()
    if checkpointer is None:
        db = cfg.staff["ops"].workspace / "state/staffd.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        checkpointer = stack.enter_context(SqliteSaver.from_conn_string(str(db)))

    graph = build_graph(cfg, checkpointer)
    ephemeral_graph = build_graph(cfg, None)
    store = JobStore(cfg.staff["ops"].workspace / "state/jobs.db")
    spend.configure(cfg.staff["ops"].workspace / "state/spend.db", cfg.budget)
    crm_store = CrmStore(cfg.staff["ops"].workspace / "state/crm.db")
    crm_tools.configure_crm(cfg.staff["ops"].workspace / "state/crm.db")
    traces.configure(cfg.staff["ops"].workspace / "state/jobs.db")
    registry = McpRegistry(cfg.mcp.servers)
    mcp_enabled = any(spec.enabled for spec in cfg.mcp.servers)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        if not os.environ.get(cfg.service.token_env):
            if cfg.service.allow_unauthenticated:
                logger.warning(
                    "API token not configured (%s unset); serving unauthenticated "
                    "because allow_unauthenticated is set - loopback only",
                    cfg.service.token_env,
                )
            else:
                logger.error(
                    "API token not configured (%s unset); every request will be "
                    "rejected until a token is provided",
                    cfg.service.token_env,
                )
        stop = threading.Event()
        thread: threading.Thread | None = None
        # Startup runs inside the try so a failure part-way (e.g. pool.start())
        # still stops whatever already started - MCP servers are subprocesses
        # and must not leak.
        try:
            if mcp_enabled:
                registry.start()
                # MCP tools exist only after the servers start; resolve toolsets
                # again so MCP-backed toolsets get their tools at startup.
                _install_toolsets(cfg.toolsets)
            pool.start()
            if scheduler is not None:
                def _tick_forever() -> None:
                    while not stop.is_set():
                        try:
                            scheduler.tick()
                        except Exception:  # noqa: BLE001 - the loop must survive a bad tick
                            logger.exception("scheduler tick failed")
                        stop.wait(_TICK_SECONDS)

                thread = threading.Thread(
                    target=_tick_forever, name="staffd-scheduler", daemon=True
                )
                thread.start()
            app.state.scheduler_thread = thread
            yield
        finally:
            if thread is not None:
                stop.set()
                thread.join(timeout=5)
            pool.stop()
            # MCP servers are network children: they outlive jobs, not the reverse.
            if mcp_enabled:
                registry.stop()
            stack.close()

    app = FastAPI(title="staffd", lifespan=lifespan)
    if cfg.service.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.service.cors_origins,
            allow_methods=["*"],
            allow_headers=["authorization", "content-type"],
        )
    app.state.config = cfg
    app.state.checkpointer = checkpointer
    app.state.graph = graph
    app.state.ephemeral_graph = ephemeral_graph
    # One permit per open A2A stream: a stream pins a threadpool thread while it
    # polls, so an unbounded number of idle streams would starve every sync route.
    app.state.a2a_streams = threading.BoundedSemaphore(cfg.a2a.card.max_streams)

    def _install_toolsets(toolsets_cfg: ToolsetsConfig) -> ToolsetRegistry:
        """Build a registry and swap it in for new runs, keeping the old one intact.

        ``app.state.toolset_tools`` is the dict ``_cfg`` hands to each invocation;
        replacing it (never mutating it) is what lets in-flight jobs keep the
        tools they captured when they started.
        """
        fresh = ToolsetRegistry(toolsets_cfg, registry.tools())
        fresh.build()
        # Compute both sides first, then assign, so a reader never sees a
        # registry and tool dict from different builds.
        per_role = {role: fresh.tools_for(role) for role in cfg.staff}
        app.state.toolsets = fresh
        app.state.toolset_tools = per_role
        return fresh

    _install_toolsets(cfg.toolsets)

    subgraph_runner = make_subgraph_runner(graph)
    ephemeral_subgraph_runner = make_subgraph_runner(ephemeral_graph)

    def _a2a_delegate(arguments: dict) -> str:
        """Call one allow-listed peer agent and return its task text (untrusted).

        The peer's text is capped like any other A2A text: it lands in a tool
        observation, so it must not be able to blow up the caller's prompt.
        """
        url = str(arguments.get("url") or "")
        message = str(arguments.get("message") or "")
        if not url or not message:
            raise ValueError("a2a_delegate needs 'url' and 'message'")
        # Re-check the allow-list here, not only in the tool: this is where the
        # bearer token is attached, and the dispatcher keys on the tool name, so
        # a colliding tool's approval must never become an unchecked delegation.
        if not is_allowlisted(url, cfg.a2a.card.delegate_urls):
            return f"delegation refused: {url} is not allow-listed"
        skill = str(arguments.get("skill") or "") or None
        origin = url_origin(url)
        token_env = next(
            (
                env
                for candidate, env in cfg.a2a.card.delegate_tokens.items()
                if url_origin(candidate) == origin
            ),
            None,
        )
        token = os.environ.get(token_env) if token_env else None
        if not token:
            # Never fall back to the inbound A2A token: it authenticates
            # callers TO staffd and must not be handed to a peer.
            return f"delegation refused: no outbound token configured for {url}"
        with A2aClient(url, token) as client:
            task = client.send(message, skill=skill)
            task = client.wait(str(task.get("id") or ""))
        text = _task_text(task)
        cap = cfg.a2a.card.max_text_chars
        if len(text) > cap:
            text = text[: max(0, cap - len(_TRUNCATED))] + _TRUNCATED
        return text

    def _approved_action(tool: str, arguments: dict) -> str:
        """Execute one human-approved call: A2A, PentAGI toolsets, then MCP."""
        if tool == "a2a_delegate":
            return _a2a_delegate(arguments)
        executor = pentagi_tools.APPROVED_EXECUTORS.get(tool)
        if executor is not None:
            return executor(arguments)
        if tool == "fleet_restart":
            return fleet.execute_approved_restart(arguments)
        return registry.execute_approved(tool, arguments)

    def _cfg(thread_id: str, *, ephemeral: bool = False) -> dict:
        return {
            "configurable": {
                "thread_id": thread_id,
                "app_config": cfg,
                "workspace": cfg.staff["ops"].workspace,
                "mcp_tools": registry.tools(),
                "mcp_registry": registry,
                "approved_actions": _approved_action,
                "toolset_tools": app.state.toolset_tools,
                "skills": skills,
                "dispatch_runner": (
                    ephemeral_subgraph_runner if ephemeral else subgraph_runner
                ),
                "dispatch_depth": 0,
                **({"ephemeral": True} if ephemeral else {}),
            }
        }

    pool = WorkerPool(
        store=store,
        graph=graph,
        workspace=cfg.staff["ops"].workspace,
        config_for=_cfg,
        max_workers=cfg.workers.max_concurrency,
        job_timeout_seconds=cfg.workers.job_timeout_minutes * 60,
        max_retries=cfg.workers.max_retries,
        retry_backoff_seconds=cfg.workers.retry_backoff_seconds,
    )
    app.state.store = store
    app.state.crm = crm_store
    app.state.pool = pool
    app.state.mcp_registry = registry

    scheduler: Scheduler | None = None
    if any(entry.enabled for entry in cfg.schedules.entries):
        def _submit(entry: ScheduleEntry, when: datetime) -> None:
            job = store.create(
                thread_id=f"sched-{entry.name}-{when:%Y%m%d%H%M}",
                agent=entry.agent,
                prompt=entry.prompt,
                origin=f"schedule:{entry.name}",
            )
            metrics.SCHEDULER_SUBMISSIONS.inc()
            pool.submit(job)

        scheduler = Scheduler(
            cfg.schedules.entries,
            cfg.staff["ops"].workspace / "state/scheduler.json",
            submit=_submit,
        )
        scheduler.load()
    app.state.scheduler = scheduler

    @app.exception_handler(ModelUnavailable)
    def _model_unavailable(request, exc: ModelUnavailable):
        logger.warning("model_unavailable: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc), "code": "model_unavailable"},
        )

    @app.exception_handler(BudgetExceeded)
    def _budget_exceeded(request, exc: BudgetExceeded):
        logger.warning("budget_exceeded: %s", exc)
        return JSONResponse(status_code=402, content={"detail": str(exc), "code": "budget_exceeded"})

    def _shape(thread_id: str, out: dict) -> dict:
        interrupts = out.get("__interrupt__") or []
        body = {"thread_id": thread_id, "result": final_result(out)}
        if interrupts:
            body["interrupt"] = interrupts[0].value
        return body

    @app.get("/health", response_model=HealthResponse, response_model_exclude_unset=True)
    def health():
        return {"status": "ok", "staff": sorted(cfg.staff)}

    @app.get(
        "/.well-known/agent-card.json",
        response_model=AgentCardResponse,
        response_model_exclude_unset=True,
    )
    def agent_card_endpoint(response: Response) -> dict:
        """The public Agent Card - discovery metadata only, never a secret."""
        response.headers["Cache-Control"] = "no-store"
        return agent_card(cfg.a2a.card)

    @app.post(
        "/a2a",
        response_model=DynamicResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_a2a_token)],
    )
    def a2a_endpoint(request: Request, body: dict) -> dict:
        """A2A JSON-RPC - the A2A token only, never the operator token."""

        def dispatch(method: str, params: dict) -> dict:
            return dispatch_rpc(method, params, store=store, pool=pool, cfg=cfg)

        return handle_rpc(body, dispatch, version=request.headers.get("A2A-Version"))

    @app.post(
        "/a2a/stream",
        response_class=StreamingResponse,
        responses=_SSE_200,
        dependencies=[Depends(require_a2a_token)],
    )
    def a2a_stream_endpoint(request: Request, body: dict) -> Response:
        """A2A streaming JSON-RPC over SSE - the A2A token only, never the operator token.

        Each stream holds one of ``a2a.card.max_streams`` permits for its whole
        life. A request that finds none free is refused with HTTP 429 instead of
        queueing on the shared threadpool; the permit is released when the
        stream finishes, errors or the client disconnects.
        """
        streams: threading.BoundedSemaphore = request.app.state.a2a_streams
        if not streams.acquire(blocking=False):
            return JSONResponse(
                status_code=429,
                content={"detail": "too many concurrent A2A streams"},
                headers={"Retry-After": "1"},
            )

        release_lock = threading.Lock()
        released = False

        def release() -> None:
            nonlocal released
            with release_lock:
                if released:
                    return
                released = True
            streams.release()

        def dispatch(method: str, params: dict) -> Iterator[str]:
            return dispatch_stream_rpc(method, params, store=store, pool=pool, cfg=cfg)

        frames = handle_rpc_stream(
            body, dispatch, version=request.headers.get("A2A-Version")
        )

        def _releasing() -> Iterator[str]:
            try:
                yield from frames
            finally:
                release()

        return _PermitReleasingResponse(
            _releasing(),
            on_close=release,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    def _request_path(request: Request) -> str:
        route = request.scope.get("route")
        return getattr(route, "path_format", None) or request.url.path

    @app.middleware("http")
    async def record_request(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.monotonic()
        try:
            response = await call_next(request)
        except Exception:
            elapsed = time.monotonic() - started
            path = _request_path(request)
            metrics.REQUESTS.inc(method=request.method, path=path, status="500")
            metrics.REQUEST_DURATION.inc(
                elapsed, method=request.method, path=path
            )
            raise
        elapsed = time.monotonic() - started
        path = _request_path(request)
        metrics.REQUESTS.inc(
            method=request.method,
            path=path,
            status=str(response.status_code),
        )
        metrics.REQUEST_DURATION.inc(elapsed, method=request.method, path=path)
        return response

    @app.get("/metrics", response_class=PlainTextResponse, dependencies=[Depends(require_token)])
    def metrics_endpoint() -> PlainTextResponse:
        """Prometheus exposition.

        Metrics carry no secrets, but this stays behind the bearer token like
        every non-/health route so the whole API surface is protected uniformly.
        """
        return PlainTextResponse(metrics.render())

    @app.get(
        "/schedule",
        response_model=ScheduleResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def schedule() -> dict:
        entries = [
            {
                "name": entry.name,
                "cron": entry.cron,
                "enabled": entry.enabled,
                "last_run": scheduler.last_run.get(entry.name) if scheduler else None,
            }
            for entry in cfg.schedules.entries
        ]
        return {"entries": entries}

    @app.get(
        "/mcp",
        response_model=McpResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def mcp() -> dict:
        tools = registry.tools()
        return {
            "servers": sorted({name.split("__", 1)[0] for name in tools}),
            "tools": sorted(tools),
        }

    @app.get(
        "/spend",
        response_model=SpendSummaryResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def spend_summary() -> dict:
        return spend.summary()

    @app.get(
        "/agents",
        response_model=AgentsResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def agents() -> dict:
        """Everything a client may pick as a chat target: staffd staff roles, the
        allow-listed opencode agents on this Mac, and the local chat models."""
        return {
            "staff": sorted(cfg.staff),
            "pods": sorted(cfg.pods.pods),
            "opencode": list(cfg.opencode.agents),
            "chat_models": sorted(cfg.models.chat_models),
        }

    @app.get(
        "/graph",
        response_model=TopologyResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def graph_topology() -> dict:
        """The staff graph topology: nodes, edges and model-routing chains.

        Read-only config view - never touches models or circuit-breaker state.
        """
        return build_topology(cfg)

    @app.get(
        "/graph/health",
        response_model=GraphHealthResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def graph_health() -> dict:
        """Real circuit-breaker state per model endpoint plus aggregated model cost."""
        return {
            "endpoints": _BREAKER.snapshot(),
            "model_cost_usd": _model_cost_by_model(),
        }

    @app.get(
        "/crm/deals",
        response_model=CrmDealsResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def list_crm_deals(status: str | None = None, stage: str | None = None) -> dict:
        return {"deals": crm_store.list_deals(status=status, stage=stage)}

    @app.post(
        "/crm/deals",
        status_code=201,
        response_model=CrmDealCreatedResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def create_crm_deal(req: CreateDealRequest) -> dict:
        return {
            "deal": crm_store.create_deal(
                title=req.title,
                company_id=req.company_id,
                contact_id=req.contact_id,
                stage=req.stage,
                value_usd=req.value_usd,
                notes=req.notes,
            )
        }

    @app.get(
        "/crm/deals/{deal_id}",
        response_model=CrmDealDetailResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def get_crm_deal(deal_id: str) -> dict:
        deal = crm_store.get_deal(deal_id)
        if deal is None:
            return JSONResponse(status_code=404, content={"detail": "deal not found"})
        return {
            "deal": deal,
            "activities": crm_store.list_activities(deal_id=deal_id),
        }

    voice_state_path = cfg.staff["ops"].workspace / "state/voice-state.json"
    voice_control_path = cfg.staff["ops"].workspace / "state/voice-control.json"

    @app.get(
        "/voice/state",
        response_model=DynamicResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def voice_state() -> dict:
        """The voice loop's published state plus the current control values."""
        data = _read_json(voice_state_path)
        if not data:
            data = {"state": "stopped"}
        elif voice_state_path.exists():
            age = time.time() - voice_state_path.stat().st_mtime
            if age > 60:
                data = {**data, "state": "stopped", "stale_s": round(age)}
        return {**data, "control": _read_json(voice_control_path)}

    @app.post(
        "/voice/control",
        response_model=DynamicResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def voice_control(req: VoiceControlRequest) -> dict:
        """Merge a control change for the voice loop (it polls this file)."""
        current = _read_json(voice_control_path)
        current.update({k: v for k, v in req.model_dump().items() if v is not None})
        current.setdefault("muted", False)
        voice_control_path.parent.mkdir(parents=True, exist_ok=True)
        voice_control_path.write_text(json.dumps(current))
        return current

    @app.post(
        "/admin/reload",
        response_model=AdminReloadResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def admin_reload() -> dict:
        """Re-read toolsets.yaml and swap the registry for new runs.

        Only ``toolsets.yaml`` is re-read. On a load or build failure nothing
        is swapped: the old registry keeps serving. The swapped registry is the
        only authority for toolset tools - ``app.state.config.toolsets`` is
        deliberately left alone, since in-flight jobs share that object.
        """
        try:
            toolsets_cfg = _load_toolsets(config_dir)
            fresh = _install_toolsets(toolsets_cfg)
        except (ToolsetError, ValueError, OSError, yaml.YAMLError) as exc:
            # pydantic.ValidationError is a ValueError, so this also covers a
            # malformed toolsets.yaml.
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "toolsets": sorted(toolsets_cfg.toolsets),
            "tools": sorted(fresh.all_tools()),
            "roles": {
                role: len(fresh.tools_for(role))
                for role in sorted(toolsets_cfg.agents.roles)
            },
        }

    def _stream_result_path(job_id: str) -> Path:
        path = cfg.staff["ops"].workspace / "state/jobs" / job_id / "result.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _track_stream(thread_id: str, agent: str, prompt: str):
        """Record a streamed run as a job so it appears in the jobs list."""
        job = store.create(thread_id, agent, prompt)
        store.set_status(job.id, JobStatus.running)
        return job

    def _finish_stream(job, text: str, error: str | None = None) -> None:
        path = _stream_result_path(job.id)
        if error is not None:
            path.write_text(f"error: {error}")
            store.set_status(job.id, JobStatus.failed, result_path=str(path), error=error)
        else:
            path.write_text(text)
            store.set_status(job.id, JobStatus.done, result_path=str(path))
        store.mark_delivered(job.id)  # the client already got the output over SSE

    def _entry_state(req: RunRequest) -> dict:
        entry_state: dict = {"messages": [HumanMessage(req.message)]}
        if req.style:
            entry_state["style"] = req.style
        if req.stream_tokens:
            entry_state["stream_tokens"] = True
        if req.agent and req.agent != "supervisor":
            if req.agent in cfg.staff or req.agent in cfg.pods.pods:
                entry_state["direct_agent"] = req.agent
            elif req.agent in cfg.models.chat_models:
                entry_state["direct_agent"] = "assistant"
                entry_state["chat_model"] = req.agent
        return entry_state

    @app.post(
        "/run",
        status_code=202,
        response_model=RunAcceptedResponse,
        response_model_exclude_unset=True,
        responses={200: {"model": RunSyncResponse}},
        dependencies=[Depends(require_token)],
    )
    def run(req: RunRequest):
        logger.info("run thread_id=%s mode=%s", req.thread_id, req.mode)
        if req.mode == "sync":
            with traces.trace_job(f"api-{req.thread_id}"):
                out = _invoke_as(
                    req.origin,
                    lambda: graph.invoke(_entry_state(req), config=_cfg(req.thread_id)),
                    scope_id=req.thread_id,
                )
            response = _shape(req.thread_id, out)
            return JSONResponse(status_code=200, content=response)
        job = store.create(req.thread_id, req.agent, req.message, origin=req.origin)
        pool.submit(job)
        return {"job_id": job.id, "thread_id": req.thread_id, "status": job.status.value}

    @app.post(
        "/events/{source}",
        status_code=202,
        response_model=EventAcceptedResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def events(source: str, req: EventRequest):
        """Accept one external event, deduped on ``(source, event_id)``.

        The first submission creates and queues a job; repeats of the same
        event return the stored job without enqueuing a second one.
        """
        source = source.strip()
        if not source:
            raise HTTPException(status_code=400, detail="source must not be empty")
        event_id = (req.event_id or "").strip() or uuid.uuid4().hex
        allowed = {"supervisor", *cfg.staff, *cfg.pods.pods}
        if req.agent not in allowed:
            return JSONResponse(
                status_code=400,
                content={"detail": f"unknown agent {req.agent!r}"},
            )
        thread_id = req.thread_id or f"event-{source}-{event_id}"
        origin = req.origin or f"event:{source}"
        outcome, job = store.create_event_job(
            source=source,
            event_id=event_id,
            thread_id=thread_id,
            agent=req.agent,
            prompt=req.message,
            origin=origin,
        )
        if outcome is EventJobOutcome.created:
            pool.submit(job)
            metrics.EVENT_SUBMISSIONS.inc(source=source)
        return {
            "job_id": job.id,
            "thread_id": job.thread_id,
            "event_id": event_id,
            "status": job.status.value,
            "duplicate": outcome is EventJobOutcome.duplicate,
        }

    @app.post(
        "/chat",
        response_model=(
            ChatOpencodeResponse
            | RunAcceptedResponse
            | ChatEphemeralResponse
            | RunSyncResponse
        ),
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def chat(req: ChatRequest):
        """One chat turn. Staff backends run through the graph like /run;
        ``opencode:<agent>`` runs that opencode agent inline (sync only)."""
        if req.ephemeral and "mode" in req.model_fields_set and req.mode != "sync":
            return JSONResponse(
                status_code=400,
                content={"detail": "ephemeral requests must use sync mode"},
            )
        if req.agent.startswith("opencode:"):
            name = req.agent.split(":", 1)[1]
            if req.mode != "sync":
                return JSONResponse(
                    status_code=400,
                    content={"detail": "opencode backends are sync-only"},
                )
            tool = opencode_dispatch_tool(timeout=float(cfg.opencode.timeout_s))
            try:
                reply = tool.invoke({"agent": name, "prompt": req.message})
            except OpencodeDenied as exc:
                return JSONResponse(status_code=400, content={"detail": str(exc)})
            return {"thread_id": req.thread_id, "backend": req.agent, "reply": reply}
        run_req = RunRequest(
            thread_id=req.thread_id,
            message=req.message,
            mode="sync" if req.ephemeral else req.mode,
            agent=req.agent,
            style=req.style,
        )
        if req.ephemeral:
            with traces.trace_job(f"api-{req.thread_id}"):
                out = _invoke_as(
                    "",
                    lambda: ephemeral_graph.invoke(
                        _entry_state(run_req), config=_cfg(req.thread_id, ephemeral=True)
                    ),
                    scope_id=req.thread_id,
                )
            result = "ephemeral requests cannot be paused for approval" if (
                out.get("__interrupt__")
            ) else final_result(out)
            return JSONResponse(
                status_code=200,
                content={
                    "thread_id": req.thread_id,
                    "result": result,
                    "ephemeral": True,
                },
            )
        return run(run_req)

    @app.post(
        "/chat/stream",
        response_class=StreamingResponse,
        responses=_SSE_200,
        dependencies=[Depends(require_token)],
    )
    def chat_stream(req: ChatRequest):
        """Stream one assistant turn as SSE ``token`` events plus ``final``.

        Only local chat-model backends stream - staff roles run multi-step tool
        loops whose output is not a token stream.
        """
        if req.agent not in cfg.models.chat_models:
            return JSONResponse(
                status_code=400,
                content={"detail": "streaming chat is only for local chat models"},
            )
        events: queue.Queue = queue.Queue()
        job = _track_stream(req.thread_id, req.agent, req.message)

        def _run() -> None:
            out: dict = {}
            try:
                run_req = RunRequest(
                    thread_id=req.thread_id,
                    message=req.message,
                    agent=req.agent,
                    style=req.style,
                    stream_tokens=True,
                )
                for mode, chunk in graph.stream(
                    _entry_state(run_req),
                    config=_cfg(req.thread_id),
                    stream_mode=["messages", "values"],
                ):
                    if mode == "values":
                        out = chunk
                        continue
                    message, metadata = chunk
                    if (
                        (metadata or {}).get("langgraph_node") == "assistant"
                        and isinstance(message.content, str)
                        and message.content
                    ):
                        events.put(_sse("token", {"text": message.content}))
            except Exception as exc:  # noqa: BLE001 - the stream reports, never dies
                logger.exception("chat/stream thread_id=%s failed", req.thread_id)
                _finish_stream(job, "", error=str(exc))
                events.put(("error", str(exc)))
                return
            _finish_stream(job, final_result(out))
            events.put(("final", out))

        threading.Thread(target=_run, daemon=True).start()

        def _events() -> Iterator[str]:
            while True:
                item = events.get()
                if isinstance(item, tuple):
                    kind, payload = item
                    if kind == "error":
                        yield _sse("error", {"detail": payload})
                    else:
                        yield _sse(
                            "final",
                            {"result": final_result(payload), "thread_id": req.thread_id},
                        )
                    return
                yield item

        return StreamingResponse(_events(), media_type="text/event-stream")

    @app.get(
        "/threads/{thread_id}/messages",
        response_model=ThreadMessagesResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def thread_messages(thread_id: str):
        """The conversation stored in the thread's checkpoint, oldest first."""
        snapshot = graph.get_state({"configurable": {"thread_id": thread_id}})
        messages = snapshot.values.get("messages", []) if snapshot else []
        return {
            "thread_id": thread_id,
            "messages": [
                {"role": _message_role(m), "content": m.content}
                for m in messages
                if isinstance(m.content, str)
            ],
        }

    @app.post(
        "/audio/transcribe",
        response_model=TranscribeResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    async def audio_transcribe(file: UploadFile = File(...)):
        """Speech to text through llm-stack (whisper on node-b)."""
        data = await file.read()
        try:
            return await audio.transcribe(
                cfg.audio.base_url,
                filename=file.filename or "audio.wav",
                data=data,
                content_type=file.content_type or "application/octet-stream",
                timeout=cfg.audio.timeout_s,
            )
        except audio.AudioError as exc:
            raise HTTPException(status_code=502, detail=f"audio backend: {exc}") from exc

    @app.post(
        "/audio/synthesize",
        response_class=Response,
        responses={
            200: {
                "description": "Synthesized WAV audio",
                "content": {"audio/wav": {"schema": {"type": "string", "format": "binary"}}},
            }
        },
        dependencies=[Depends(require_token)],
    )
    async def audio_synthesize(req: SynthesizeRequest):
        """Text to speech through llm-stack (kokoro on node-b); returns the WAV."""
        try:
            wav, media_type = await audio.synthesize(
                cfg.audio.base_url,
                text=req.text,
                voice=req.voice or cfg.audio.default_voice,
                speed=req.speed,
                timeout=cfg.audio.timeout_s,
            )
        except audio.AudioError as exc:
            raise HTTPException(status_code=502, detail=f"audio backend: {exc}") from exc
        return Response(content=wav, media_type=media_type)

    @app.post(
        "/run/stream",
        response_class=StreamingResponse,
        responses=_SSE_200,
        dependencies=[Depends(require_token)],
    )
    def run_stream(req: RunRequest):
        """Stream a run as server-sent events; no background job is created.

        The graph is invoked synchronously in a worker thread - the checkpointer
        is sync (SqliteSaver), so async graph APIs are not available. A callback
        handler captures the same event semantics as before: node starts/ends
        become ``agent_started``/``agent_finished``, tool starts become
        ``tool_called`` with only the tool name (never input or output), and the
        root output becomes ``final``. A failure is reported as an ``error``
        event because the response has already started streaming.
        """
        logger.info("run/stream thread_id=%s", req.thread_id)
        events: queue.Queue = queue.Queue()
        job = _track_stream(req.thread_id, req.agent, req.message)

        class _ToolEvents(BaseCallbackHandler):
            """Tool starts -> SSE lines (name only, never input or output)."""

            def on_tool_start(self, serialized, input_str, **kwargs) -> None:
                events.put(_sse("tool_called", {"tool": (serialized or {}).get("name") or ""}))

        def _run() -> None:
            out: dict = {}
            try:
                stream = graph.stream(
                    _entry_state(req),
                    config={**_cfg(req.thread_id), "callbacks": [_ToolEvents()]},
                    stream_mode=["tasks", "values"],
                )
                for mode, chunk in stream:
                    if mode == "values":
                        out = chunk
                    elif "result" in chunk or "error" in chunk:
                        events.put(_sse("agent_finished", {"agent": chunk.get("name") or ""}))
                    else:
                        events.put(_sse("agent_started", {"agent": chunk.get("name") or ""}))
            except Exception as exc:  # noqa: BLE001 - the stream reports, never dies
                logger.exception("run/stream thread_id=%s failed", req.thread_id)
                _finish_stream(job, "", error=str(exc))
                events.put(("error", str(exc)))
                return
            _finish_stream(job, final_result(out))
            events.put(("final", out))

        threading.Thread(target=_run, daemon=True).start()

        def _events() -> Iterator[str]:
            while True:
                item = events.get()
                if isinstance(item, tuple):
                    kind, payload = item
                    if kind == "error":
                        yield _sse("error", {"detail": payload})
                    else:
                        yield _sse(
                            "final",
                            {"result": final_result(payload), "thread_id": req.thread_id},
                        )
                    return
                yield item

        return StreamingResponse(_events(), media_type="text/event-stream")

    @app.get(
        "/jobs",
        response_model=JobListResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def list_jobs(
        status: str | None = None,
        undelivered: bool = False,
        origin: str | None = None,
        agent: str | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 200,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        try:
            st = JobStatus(status) if status else None
        except ValueError:
            valid = ", ".join(s.value for s in JobStatus)
            raise HTTPException(
                status_code=400,
                detail=f"invalid status {status!r}; valid values: {valid}",
            )
        total = store.count(
            status=st, undelivered=undelivered, origin=origin, agent=agent
        )
        jobs = store.list(
            status=st, undelivered=undelivered, origin=origin, agent=agent,
            limit=limit, offset=offset,
        )
        return {
            "jobs": [
                j.model_dump(include={"id", "thread_id", "agent", "origin", "status",
                                      "draft_slug", "delivered", "created_at", "prompt"})
                for j in jobs
            ],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    @app.get(
        "/jobs/{job_id}",
        response_model=JobDetailResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def get_job(job_id: str):
        job = store.get(job_id)
        if job is None:
            return JSONResponse(status_code=404, content={"detail": "job not found"})
        result = Path(job.result_path).read_text() if job.result_path else None
        return {"job": {**job.model_dump(), "result": result}}

    @app.get(
        "/jobs/{job_id}/trace",
        response_model=JobTraceResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def get_job_trace(job_id: str):
        """The dispatch trace for one job: ordered model turns plus status events.

        Background jobs record every model turn (role, model, tool calls,
        latency) against their job id, so this reconstructs the exact
        supervisor -> staff -> supervisor traversal. Sync `/run` and `/chat`
        turns are recorded under an `api-<thread_id>` key, not a job id, so
        those jobs have no turns here.
        """
        job = store.get(job_id)
        if job is None:
            return JSONResponse(status_code=404, content={"detail": "job not found"})
        turns: list[dict] = []
        trace_store = traces.store()
        if trace_store is not None:
            for row in trace_store.turns_for(job_id):
                try:
                    tool_calls = json.loads(row["tool_calls"] or "[]")
                except (TypeError, ValueError):
                    tool_calls = []
                turns.append(
                    {
                        "turn": row["turn"],
                        "role": row["role"],
                        "model": row["model"],
                        "provider": row["provider"],
                        "completion": row["completion"],
                        "tool_calls": tool_calls,
                        "latency_ms": row["latency_ms"],
                        "created_at": row["created_at"],
                    }
                )
        events: list[dict] = []
        for event in store.events_since(job_id, 0, 500):
            try:
                payload = json.loads(event.payload)
            except (TypeError, ValueError):
                payload = {}
            events.append(
                {
                    "seq": event.seq,
                    "kind": event.kind,
                    "payload": payload,
                    "created_at": event.created_at,
                }
            )
        return {
            "job": job.model_dump(
                include={
                    "id", "thread_id", "agent", "origin", "status",
                    "draft_slug", "delivered", "created_at", "prompt",
                }
            ),
            "turns": turns,
            "events": events,
        }

    @app.get(
        "/jobs/{job_id}/events",
        response_class=StreamingResponse,
        responses=_SSE_200,
        dependencies=[Depends(require_token)],
    )
    def job_events(
        job_id: str,
        after_seq: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 200,
    ):
        """Stream durable job status events by seq, ending with a ``done`` frame."""
        if store.get(job_id) is None:
            return JSONResponse(status_code=404, content={"detail": "job not found"})
        return StreamingResponse(
            _job_events_stream(store, job_id, after_seq, limit),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    @app.post(
        "/jobs/{job_id}/cancel",
        response_model=CancelJobResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def cancel_job(job_id: str):
        return {"cancelled": pool.cancel(job_id)}

    @app.post(
        "/jobs/{job_id}/delivered",
        response_model=DeliveredResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def mark_delivered(job_id: str):
        store.mark_delivered(job_id)
        return {"delivered": True}

    def _pending_approval(job_id: str):
        """Resolve a parked job's interrupt value and its safe draft path."""
        job = store.get(job_id)
        if job is None:
            return None, JSONResponse(status_code=404, content={"detail": "job not found"})
        if job.status is not JobStatus.awaiting_approval:
            return None, JSONResponse(
                status_code=409,
                content={
                    "detail": f"job {job_id} is not awaiting approval",
                    "status": job.status.value,
                },
            )
        try:
            value = graph.get_state(_cfg(job.thread_id)).tasks[0].interrupts[0].value
        except (AttributeError, IndexError, TypeError):
            return None, JSONResponse(
                status_code=409,
                content={
                    "detail": f"job {job_id} has no pending approval interrupt",
                    "status": job.status.value,
                },
            )
        if not isinstance(value, dict):
            value = {}
        draft = str(value.get("draft") or "")
        action = str(value.get("action") or "")
        slug = Path(draft).stem if draft else job.draft_slug
        try:
            safe_slug = workspace.sanitize_slug(slug or "")
        except PermissionDenied as exc:
            return None, JSONResponse(status_code=409, content={"detail": str(exc)})
        root = (cfg.staff["ops"].workspace / "drafts").resolve()
        path = (root / f"{safe_slug}.md").resolve()
        if not path.is_relative_to(root):
            return None, JSONResponse(
                status_code=409, content={"detail": "draft path escapes drafts root"}
            )
        return (action, draft, safe_slug, path), None

    @app.get(
        "/jobs/{job_id}/approval",
        response_model=ApprovalInfoResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def get_job_approval(job_id: str):
        info, err = _pending_approval(job_id)
        if err is not None:
            return err
        action, draft, slug, path = info
        content = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        return {
            "job_id": job_id,
            "action": action,
            "draft": draft,
            "draft_slug": slug,
            "content": content,
        }

    @app.put(
        "/jobs/{job_id}/approval/draft",
        response_model=ApprovalDraftResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def put_job_approval_draft(job_id: str, req: ApprovalDraftRequest):
        info, err = _pending_approval(job_id)
        if err is not None:
            return err
        _, _, _, path = info
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(req.content, encoding="utf-8")
        return {"content": req.content}

    @app.post(
        "/jobs/{job_id}/resume",
        response_model=JobResumeStatusResponse | JobResumeDoneResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def resume_job(job_id: str, req: JobResumeRequest):
        job = store.get(job_id)
        if job is None:
            return JSONResponse(status_code=404, content={"detail": "job not found"})
        if job.status is not JobStatus.awaiting_approval:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": f"job {job_id} is not awaiting approval",
                    "status": job.status.value,
                },
            )
        try:
            store.set_status(job_id, JobStatus.running)
        except ValueError:
            current = store.get(job_id) or job
            return JSONResponse(
                status_code=409,
                content={
                    "detail": f"job {job_id} is not awaiting approval",
                    "status": current.status.value,
                },
            )
        try:
            with traces.trace_job(job.id):
                out = _invoke_as(
                    job.origin,
                    lambda: graph.invoke(Command(resume=req.decision), config=_cfg(job.thread_id)),
                    cancel_check=lambda: pool._is_cancelled_now(job_id),
                    scope_id=job.thread_id,
                )
        except trust.JobCancelled:
            pool._is_cancelled(job_id)  # consume the in-memory marker
            try:
                store.set_status(job_id, JobStatus.cancelled)
            except ValueError:
                logger.info("job %s: cancelled transition skipped after resume", job_id)
            return {"job_id": job_id, "status": "cancelled"}
        except Exception as exc:
            logger.exception("job %s failed while resuming", job_id)
            path = pool._result_path(job_id)
            path.write_text(f"error: {exc}")
            try:
                store.set_status(job_id, JobStatus.failed,
                                 result_path=str(path), error=str(exc))
            except ValueError:
                logger.info("job %s: failed transition skipped after resume", job_id)
            raise
        interrupts = out.get("__interrupt__") or []
        if interrupts:
            try:
                store.set_status(job_id, JobStatus.awaiting_approval)
            except ValueError:
                logger.info("job %s still awaiting approval; status unchanged", job_id)
            return {"job_id": job_id, "status": "awaiting_approval"}
        path = pool._result_path(job_id)
        path.write_text(out.get("result") or "")
        try:
            store.set_status(job_id, JobStatus.done, result_path=str(path))
        except ValueError:
            logger.info("job %s: done transition skipped after resume", job_id)
        current = store.get(job_id)
        status = current.status.value if current is not None else "done"
        return {"job_id": job_id, "status": status, "result": out.get("result")}

    @app.post(
        "/resume",
        response_model=RunSyncResponse,
        response_model_exclude_unset=True,
        dependencies=[Depends(require_token)],
    )
    def resume(req: ResumeRequest):
        logger.info("resume thread_id=%s", req.thread_id)
        # The resumed work belongs to the parked job, which is not necessarily
        # the thread's newest row: derive the origin ceiling and cancel target
        # from it, falling back to the latest job when nothing is parked.
        parked = [
            job
            for job in store.list(status=JobStatus.awaiting_approval)
            if job.thread_id == req.thread_id
        ]
        target = parked[-1] if parked else store.latest_for_thread(req.thread_id)
        try:
            with traces.trace_job(f"api-{req.thread_id}"):
                out = _invoke_as(
                    target.origin if target is not None else "",
                    lambda: graph.invoke(Command(resume=req.decision), config=_cfg(req.thread_id)),
                    cancel_check=(
                        (lambda: pool._is_cancelled_now(target.id))
                        if target is not None
                        else None
                    ),
                    scope_id=req.thread_id,
                )
        except trust.JobCancelled:
            if target is not None:
                pool._is_cancelled(target.id)  # consume the in-memory marker
                try:
                    store.set_status(target.id, JobStatus.cancelled)
                except ValueError:
                    logger.info("job %s: cancelled transition skipped after resume", target.id)
            return _shape(req.thread_id, {"result": "cancelled"})
        return _shape(req.thread_id, out)

    return app
