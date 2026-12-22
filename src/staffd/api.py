import contextlib
import hmac
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated

import yaml
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import (
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from pydantic import BaseModel

from . import metrics
from .config import ScheduleEntry, ToolsetsConfig, load_config
from .graph import build_graph
from .jobs import JobStatus, JobStore
from .logging import setup_logging
from .mcp import McpRegistry
from .models import ModelUnavailable
from .scheduler import Scheduler
from .state import final_result
from .skills import discover_skills
from .tools import fleet, shell, workspace
from .toolsets import ToolsetError, ToolsetRegistry
from .worker import WorkerPool

logger = logging.getLogger("staffd.api")

_TICK_SECONDS = 30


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


class RunRequest(BaseModel):
    thread_id: str
    message: str
    mode: str = "background"
    agent: str = "supervisor"
    origin: str = ""


class ResumeRequest(BaseModel):
    thread_id: str
    decision: str


class JobResumeRequest(BaseModel):
    decision: str


def _sse(event: str, payload: dict) -> str:
    """Format one server-sent event: ``data: {"event": "<name>", ...}\\n\\n``."""
    return f"data: {json.dumps({'event': event, **payload})}\n\n"


def create_app(
    config_dir: Path | None = None, checkpointer: BaseCheckpointSaver | None = None
) -> FastAPI:
    config_dir = config_dir or Path(__file__).parents[2] / "config"
    cfg = load_config(config_dir)
    shell.configure_permissions(cfg.permissions)
    workspace.configure_permissions(cfg.permissions)
    fleet.configure_fleet(cfg.permissions.hosts)
    fleet.configure_permissions(cfg.permissions)
    skills = discover_skills(cfg.skills.dirs)
    setup_logging(cfg.staff["ops"].workspace / "state/logs/staffd.log")

    stack = contextlib.ExitStack()
    if checkpointer is None:
        db = cfg.staff["ops"].workspace / "state/staffd.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        checkpointer = stack.enter_context(SqliteSaver.from_conn_string(str(db)))

    graph = build_graph(cfg, checkpointer)
    store = JobStore(cfg.staff["ops"].workspace / "state/jobs.db")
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
    app.state.config = cfg
    app.state.checkpointer = checkpointer
    app.state.graph = graph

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

    def _run_subgraph(agent: str, prompt: str, parent_cfg: dict) -> str:
        thread = f"{parent_cfg.get('thread_id', 'main')}:sub:{uuid.uuid4().hex[:8]}"
        sub_cfg = {"configurable": {**parent_cfg, "thread_id": thread}}
        out = graph.invoke(
            {
                "messages": [HumanMessage(f"[dispatch as {agent}] {prompt}")],
                "dispatch_depth": sub_cfg["configurable"].get("dispatch_depth", 0),
            },
            config=sub_cfg,
        )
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

    def _cfg(thread_id: str) -> dict:
        return {
            "configurable": {
                "thread_id": thread_id,
                "app_config": cfg,
                "workspace": cfg.staff["ops"].workspace,
                "mcp_tools": registry.tools(),
                "mcp_registry": registry,
                "toolset_tools": app.state.toolset_tools,
                "skills": skills,
                "dispatch_runner": _run_subgraph,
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

    def _shape(thread_id: str, out: dict) -> dict:
        interrupts = out.get("__interrupt__") or []
        body = {"thread_id": thread_id, "result": final_result(out)}
        if interrupts:
            body["interrupt"] = interrupts[0].value
        return body

    @app.get("/health")
    def health():
        return {"status": "ok", "staff": sorted(cfg.staff)}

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
        if req.agent and req.agent != "supervisor" and req.agent in cfg.staff:
            entry_state["direct_agent"] = req.agent
        return entry_state

    @app.post("/run", status_code=202, dependencies=[Depends(require_token)])
    def run(req: RunRequest):
        logger.info("run thread_id=%s mode=%s", req.thread_id, req.mode)
        if req.mode == "sync":
            out = graph.invoke(_entry_state(req), config=_cfg(req.thread_id))
            response = _shape(req.thread_id, out)
            return JSONResponse(status_code=200, content=response)
        job = store.create(req.thread_id, req.agent, req.message, origin=req.origin)
        pool.submit(job)
        return {"job_id": job.id, "thread_id": req.thread_id, "status": job.status.value}

    @app.post("/run/stream", dependencies=[Depends(require_token)])
    async def run_stream(req: RunRequest):
        """Stream a run as server-sent events; no background job is created.

        Events are deliberately small: node starts/ends become
        ``agent_started``/``agent_finished``, tool starts become
        ``tool_called`` with only the tool name (never input or output), and
        the root output becomes ``final``. A failure is reported as an
        ``error`` event because the response has already started streaming.
        """
        logger.info("run/stream thread_id=%s", req.thread_id)

        async def _events():
            out: dict = {}
            try:
                async for event in graph.astream_events(
                    _entry_state(req), config=_cfg(req.thread_id), version="v2"
                ):
                    kind = event.get("event")
                    name = event.get("name") or ""
                    node = (event.get("metadata") or {}).get("langgraph_node")
                    if kind in ("on_chain_start", "on_chain_end") and node == name:
                        label = (
                            "agent_started"
                            if kind == "on_chain_start"
                            else "agent_finished"
                        )
                        yield _sse(label, {"agent": name})
                    elif kind == "on_tool_start":
                        yield _sse("tool_called", {"tool": name})
                    elif kind == "on_chain_end" and not event.get("parent_ids"):
                        out = event.get("data", {}).get("output") or {}
            except Exception as exc:  # noqa: BLE001 - the stream reports, never dies
                logger.exception("run/stream thread_id=%s failed", req.thread_id)
                yield _sse("error", {"detail": str(exc)})
                return
            yield _sse(
                "final", {"result": final_result(out), "thread_id": req.thread_id}
            )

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
            out = graph.invoke(Command(resume=req.decision), config=_cfg(job.thread_id))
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
        out = graph.invoke(Command(resume=req.decision), config=_cfg(req.thread_id))
        return _shape(req.thread_id, out)

    return app
