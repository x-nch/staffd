"""Background job ledger: SQLite-backed state machine for dispatched work."""

import sqlite3
import uuid
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

_COLUMNS = (
    "id, thread_id, agent, prompt, origin, status, result_path, draft_slug, "
    "delivered, error, created_at, updated_at"
)


class JobStatus(StrEnum):
    queued = "queued"
    running = "running"
    awaiting_approval = "awaiting_approval"
    done = "done"
    failed = "failed"
    cancelled = "cancelled"


ALLOWED_TRANSITIONS: dict[JobStatus, set[JobStatus]] = {
    JobStatus.queued: {JobStatus.running, JobStatus.cancelled},
    JobStatus.running: {
        JobStatus.awaiting_approval, JobStatus.done, JobStatus.failed,
        JobStatus.cancelled, JobStatus.queued,  # queued: restart recovery
    },
    JobStatus.awaiting_approval: {JobStatus.running, JobStatus.done, JobStatus.cancelled},
    JobStatus.done: set(),
    JobStatus.failed: set(),
    JobStatus.cancelled: set(),
}


class Job(BaseModel):
    id: str
    thread_id: str
    agent: str
    prompt: str
    origin: str = ""
    status: JobStatus
    result_path: str | None = None
    draft_slug: str | None = None
    delivered: bool = False
    error: str | None = None
    created_at: str
    updated_at: str


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class JobStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, thread_id TEXT, "
                "agent TEXT, prompt TEXT, origin TEXT, status TEXT, result_path TEXT, "
                "draft_slug TEXT, delivered INTEGER DEFAULT 0, error TEXT, "
                "created_at TEXT, updated_at TEXT)"
            )

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _row(self, row: sqlite3.Row) -> Job:
        data = dict(row)
        data["delivered"] = bool(data["delivered"])
        return Job.model_validate(data)

    def create(self, thread_id: str, agent: str, prompt: str, origin: str = "") -> Job:
        now = _now()
        job = Job(id=uuid.uuid4().hex[:12], thread_id=thread_id, agent=agent,
                  prompt=prompt, origin=origin, status=JobStatus.queued,
                  created_at=now, updated_at=now)
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO jobs (id, thread_id, agent, prompt, origin, status, "
                "delivered, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (job.id, job.thread_id, job.agent, job.prompt, job.origin,
                 job.status.value, 0, now, now),
            )
        return job

    def get(self, job_id: str) -> Job | None:
        with self._conn() as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, status: JobStatus | None = None, undelivered: bool = False) -> list[Job]:
        sql = f"SELECT {_COLUMNS} FROM jobs WHERE 1=1"
        params: list = []
        if status is not None:
            sql += " AND status = ?"
            params.append(status.value)
        if undelivered:
            sql += " AND delivered = 0 AND status IN ('done','failed','cancelled')"
        sql += " ORDER BY created_at"
        with self._conn() as conn:
            return [self._row(r) for r in conn.execute(sql, params).fetchall()]

    def set_status(
        self,
        job_id: str,
        status: JobStatus,
        *,
        result_path: str | None = None,
        draft_slug: str | None = None,
        error: str | None = None,
    ) -> Job:
        job = self.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if status not in ALLOWED_TRANSITIONS[job.status]:
            raise ValueError(f"invalid transition {job.status} -> {status}")
        fields = {"status": status.value, "updated_at": _now()}
        if result_path is not None:
            fields["result_path"] = result_path
        if draft_slug is not None:
            fields["draft_slug"] = draft_slug
        if error is not None:
            fields["error"] = error
        assignments = ", ".join(f"{k} = ?" for k in fields)
        with self._conn() as conn:
            cur = conn.execute(
                f"UPDATE jobs SET {assignments} WHERE id = ? AND status = ?",
                (*fields.values(), job_id, job.status.value),
            )
            if cur.rowcount == 0:
                raise ValueError(
                    f"invalid transition for {job_id} -> {status.value} "
                    "(job changed concurrently)"
                )
        return self.get(job_id)

    def mark_delivered(self, job_id: str) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE jobs SET delivered = 1, updated_at = ? WHERE id = ?",
                         (_now(), job_id))

    def recover_running(self) -> int:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE jobs SET status = 'queued', updated_at = ? WHERE status = 'running'",
                (_now(),),
            )
        return cur.rowcount
