import contextlib
import hmac
import json
import logging
import os
import queue
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, TypeVar

import yaml
from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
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
from pydantic import BaseModel

from . import audio, metrics, spend, traces, trust
from .a2a.card import agent_card
from .a2a.client import A2aClient
from .a2a.rpc import dispatch as dispatch_rpc
from .a2a.rpc import dispatch_stream as dispatch_stream_rpc
from .a2a.rpc import handle_rpc, handle_rpc_stream
from .config import ScheduleEntry, ToolsetsConfig, load_config
from .crm import CrmStore
from .graph import build_graph
from .jobs import EventJobOutcome, JobStatus, JobStore
from .logging import setup_logging
from .mcp import McpRegistry
from .models import ModelUnavailable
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
from .worker import WorkerPool

logger = logging.getLogger("staffd.api")

_TICK_SECONDS = 30

_TRUNCATED = "[truncated]"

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


class VoiceControlRequest(BaseModel):
    muted: bool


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


class CreateDealRequest(BaseModel):
    title: str
    company_id: str | None = None
    contact_id: str | None = None
    stage: str = "new"
    value_usd: float = 0.0
    notes: str = ""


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

    def _cfg(thread_id: str) -> dict:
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
                "dispatch_runner": subgraph_runner,
                "dispatch_depth": 0,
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

    @app.get("/health")
    def health():
        return {"status": "ok", "staff": sorted(cfg.staff)}

    @app.get("/.well-known/agent-card.json")
    def agent_card_endpoint(response: Response) -> dict:
        """The public Agent Card - discovery metadata only, never a secret."""
        response.headers["Cache-Control"] = "no-store"
        return agent_card(cfg.a2a.card)

    @app.post("/a2a", dependencies=[Depends(require_a2a_token)])
    def a2a_endpoint(request: Request, body: dict) -> dict:
        """A2A JSON-RPC - the A2A token only, never the operator token."""

        def dispatch(method: str, params: dict) -> dict:
            return dispatch_rpc(method, params, store=store, pool=pool, cfg=cfg)

        return handle_rpc(body, dispatch, version=request.headers.get("A2A-Version"))

    @app.post("/a2a/stream", dependencies=[Depends(require_a2a_token)])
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

    @app.get("/metrics", dependencies=[Depends(require_token)])
    def metrics_endpoint() -> PlainTextResponse:
        """Prometheus exposition.

        Metrics carry no secrets, but this stays behind the bearer token like
        every non-/health route so the whole API surface is protected uniformly.
        """
        return PlainTextResponse(metrics.render())

    @app.get("/schedule", dependencies=[Depends(require_token)])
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

    @app.get("/mcp", dependencies=[Depends(require_token)])
    def mcp() -> dict:
        tools = registry.tools()
        return {
            "servers": sorted({name.split("__", 1)[0] for name in tools}),
            "tools": sorted(tools),
        }

    @app.get("/spend", dependencies=[Depends(require_token)])
    def spend_summary() -> dict:
        return spend.summary()

    @app.get("/agents", dependencies=[Depends(require_token)])
    def agents() -> dict:
        """Everything a client may pick as a chat target: staffd staff roles, the
        allow-listed opencode agents on this Mac, and the local chat models."""
        return {
            "staff": sorted(cfg.staff),
            "pods": sorted(cfg.pods.pods),
            "opencode": list(cfg.opencode.agents),
            "chat_models": sorted(cfg.models.chat_models),
        }

    @app.get("/crm/deals", dependencies=[Depends(require_token)])
    def list_crm_deals(status: str | None = None, stage: str | None = None) -> dict:
        return {"deals": crm_store.list_deals(status=status, stage=stage)}

    @app.post("/crm/deals", status_code=201, dependencies=[Depends(require_token)])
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

    @app.get("/crm/deals/{deal_id}", dependencies=[Depends(require_token)])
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

    @app.get("/voice/state", dependencies=[Depends(require_token)])
    def voice_state() -> dict:
        """The voice loop's published state; stopped when absent or stale."""
        try:
            data = json.loads(voice_state_path.read_text())
        except (OSError, ValueError):
            return {"state": "stopped"}
        age = time.time() - voice_state_path.stat().st_mtime
        if age > 60:
            return {**data, "state": "stopped", "stale_s": round(age)}
        return data

    @app.post("/voice/control", dependencies=[Depends(require_token)])
    def voice_control(req: VoiceControlRequest) -> dict:
        """Write the mute toggle the voice loop polls (it owns the mic, not us)."""
        voice_control_path.parent.mkdir(parents=True, exist_ok=True)
        voice_control_path.write_text(json.dumps({"muted": req.muted}))
        return {"muted": req.muted}

    @app.post("/admin/reload", dependencies=[Depends(require_token)])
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

    @app.post("/run", status_code=202, dependencies=[Depends(require_token)])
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

    @app.post("/events/{source}", status_code=202, dependencies=[Depends(require_token)])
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

    @app.post("/chat", dependencies=[Depends(require_token)])
    def chat(req: ChatRequest):
        """One chat turn. Staff backends run through the graph like /run;
        ``opencode:<agent>`` runs that opencode agent inline (sync only)."""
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
            mode=req.mode,
            agent=req.agent,
            style=req.style,
        )
        return run(run_req)

    @app.post("/chat/stream", dependencies=[Depends(require_token)])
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
                events.put(("error", str(exc)))
                return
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

    @app.get("/threads/{thread_id}/messages", dependencies=[Depends(require_token)])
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

    @app.post("/audio/transcribe", dependencies=[Depends(require_token)])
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

    @app.post("/audio/synthesize", dependencies=[Depends(require_token)])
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

    @app.post("/run/stream", dependencies=[Depends(require_token)])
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
                events.put(("error", str(exc)))
                return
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

    @app.get("/jobs", dependencies=[Depends(require_token)])
    def list_jobs(status: str | None = None, undelivered: bool = False):
        st = JobStatus(status) if status else None
        return {
            "jobs": [
                j.model_dump(include={"id", "thread_id", "agent", "origin", "status",
                                      "draft_slug", "delivered", "created_at"})
                for j in store.list(status=st, undelivered=undelivered)
            ]
        }

    @app.get("/jobs/{job_id}", dependencies=[Depends(require_token)])
    def get_job(job_id: str):
        job = store.get(job_id)
        if job is None:
            return JSONResponse(status_code=404, content={"detail": "job not found"})
        result = Path(job.result_path).read_text() if job.result_path else None
        return {"job": {**job.model_dump(), "result": result}}

    @app.post("/jobs/{job_id}/cancel", dependencies=[Depends(require_token)])
    def cancel_job(job_id: str):
        return {"cancelled": pool.cancel(job_id)}

    @app.post("/jobs/{job_id}/delivered", dependencies=[Depends(require_token)])
    def mark_delivered(job_id: str):
        store.mark_delivered(job_id)
        return {"delivered": True}

    @app.post("/jobs/{job_id}/resume", dependencies=[Depends(require_token)])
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

    @app.post("/resume", dependencies=[Depends(require_token)])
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
