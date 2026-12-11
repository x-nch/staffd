import contextlib
import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from pydantic import BaseModel

from .config import load_config
from .graph import build_graph
from .logging import setup_logging
from .models import ModelUnavailable
from .tools import shell, workspace

logger = logging.getLogger("staffd.api")


class RunRequest(BaseModel):
    thread_id: str
    message: str


class ResumeRequest(BaseModel):
    thread_id: str
    decision: str


def create_app(
    config_dir: Path | None = None, checkpointer: BaseCheckpointSaver | None = None
) -> FastAPI:
    config_dir = config_dir or Path(__file__).parents[2] / "config"
    cfg = load_config(config_dir)
    shell.configure_permissions(cfg.permissions)
    workspace.configure_permissions(cfg.permissions)
    setup_logging(cfg.staff["ops"].workspace / "state/logs/staffd.log")

    stack = contextlib.ExitStack()
    if checkpointer is None:
        db = cfg.staff["ops"].workspace / "state/staffd.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        checkpointer = stack.enter_context(SqliteSaver.from_conn_string(str(db)))

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            stack.close()

    graph = build_graph(cfg, checkpointer)
    app = FastAPI(title="staffd", lifespan=lifespan)
    app.state.config = cfg
    app.state.checkpointer = checkpointer
    app.state.graph = graph

    def _cfg(thread_id: str) -> dict:
        return {
            "configurable": {
                "thread_id": thread_id,
                "app_config": cfg,
                "workspace": cfg.staff["ops"].workspace,
            }
        }

    @app.exception_handler(ModelUnavailable)
    def _model_unavailable(request, exc: ModelUnavailable):
        logger.warning("model_unavailable: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc), "code": "model_unavailable"},
        )

    def _shape(thread_id: str, out: dict) -> dict:
        interrupts = out.get("__interrupt__") or []
        body = {"thread_id": thread_id, "result": out.get("result")}
        if interrupts:
            body["interrupt"] = interrupts[0].value
        return body

    @app.get("/health")
    def health():
        return {"status": "ok", "staff": sorted(cfg.staff)}

    @app.post("/run")
    def run(req: RunRequest):
        logger.info("run thread_id=%s", req.thread_id)
        out = graph.invoke(
            {"messages": [HumanMessage(req.message)]}, config=_cfg(req.thread_id)
        )
        return _shape(req.thread_id, out)

    @app.post("/resume")
    def resume(req: ResumeRequest):
        logger.info("resume thread_id=%s", req.thread_id)
        out = graph.invoke(Command(resume=req.decision), config=_cfg(req.thread_id))
        return _shape(req.thread_id, out)

    return app
