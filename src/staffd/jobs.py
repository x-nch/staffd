"""Background job ledger: SQLite-backed state machine for dispatched work."""

import json
import sqlite3
import uuid
from datetime import datetime, timezone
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


class A2aJobOutcome(StrEnum):
    """What ``JobStore.create_a2a_job`` did for one send."""

    created = "created"
    duplicate = "duplicate"
    busy = "busy"


class EventJobOutcome(StrEnum):
    """What ``JobStore.create_event_job`` did for one event."""

    created = "created"
    duplicate = "duplicate"


ALLOWED_TRANSITIONS: dict[JobStatus, set[JobStatus]] = {
    JobStatus.queued: {JobStatus.running, JobStatus.cancelled, JobStatus.failed},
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


class JobEvent(BaseModel):
    seq: int
    job_id: str
    kind: str      # "status"
    payload: str   # JSON: {"status": ..., "draft_slug": ..., "error": ...}
    created_at: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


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
            conn.execute(
                "CREATE TABLE IF NOT EXISTS a2a_messages (client TEXT, message_id TEXT, "
                "job_id TEXT, PRIMARY KEY (client, message_id))"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS event_jobs (source TEXT, event_id TEXT, "
                "job_id TEXT, created_at TEXT, PRIMARY KEY (source, event_id))"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS job_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                "job_id TEXT, kind TEXT, payload TEXT, created_at TEXT)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_job_events_job_seq ON job_events (job_id, seq)"
            )

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _row(self, row: sqlite3.Row) -> Job:
        data = dict(row)
        data["delivered"] = bool(data["delivered"])
        return Job.model_validate(data)

    def _insert(self, conn: sqlite3.Connection, job: Job) -> None:
        conn.execute(
            "INSERT INTO jobs (id, thread_id, agent, prompt, origin, status, "
            "delivered, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (job.id, job.thread_id, job.agent, job.prompt, job.origin,
             job.status.value, int(job.delivered), job.created_at, job.updated_at),
        )

    def create(self, thread_id: str, agent: str, prompt: str, origin: str = "") -> Job:
        now = _now()
        job = Job(id=uuid.uuid4().hex[:12], thread_id=thread_id, agent=agent,
                  prompt=prompt, origin=origin, status=JobStatus.queued,
                  created_at=now, updated_at=now)
        with self._conn() as conn:
            self._insert(conn, job)
        return job

    def create_a2a_job(
        self,
        *,
        client: str,
        message_id: str,
        thread_id: str,
        agent: str,
        prompt: str,
        origin: str,
    ) -> tuple[A2aJobOutcome, Job]:
        """Create a job once per ``(client, message_id)``, one active job per thread.

        Runs under ``BEGIN IMMEDIATE`` so the dedupe lookup, the active-job
        check and both inserts are one atomic step: concurrent sends cannot
        both create a job, and two messages cannot both start work on one
        thread. Returns ``(outcome, job)``:

        - ``created``: a new committed job - the caller submits it to the pool;
        - ``duplicate``: the message was accepted before - ``job`` is the one
          stored for the first send;
        - ``busy``: the thread already has an active job - ``job`` is that job
          and nothing was written.
        """
        now = _now()
        job = Job(id=uuid.uuid4().hex[:12], thread_id=thread_id, agent=agent,
                  prompt=prompt, origin=origin, status=JobStatus.queued,
                  created_at=now, updated_at=now)
        conn = self._conn()
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT job_id FROM a2a_messages WHERE client = ? AND message_id = ?",
                (client, message_id),
            ).fetchone()
            if row is not None:
                stored = conn.execute(
                    f"SELECT {_COLUMNS} FROM jobs WHERE id = ?", (row["job_id"],)
                ).fetchone()
                if stored is not None:
                    conn.execute("COMMIT")
                    return A2aJobOutcome.duplicate, self._row(stored)
                # A dangling dedupe row (its job is gone): forget it here, in
                # the same transaction, so there is nothing to retry.
                conn.execute(
                    "DELETE FROM a2a_messages WHERE client = ? AND message_id = ?",
                    (client, message_id),
                )
            active = conn.execute(
                f"SELECT {_COLUMNS} FROM jobs WHERE thread_id = ? AND status IN (?,?,?) "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (
                    thread_id,
                    JobStatus.queued.value,
                    JobStatus.running.value,
                    JobStatus.awaiting_approval.value,
                ),
            ).fetchone()
            if active is not None:
                conn.execute("COMMIT")
                return A2aJobOutcome.busy, self._row(active)
            conn.execute(
                "INSERT INTO a2a_messages (client, message_id, job_id) VALUES (?, ?, ?)",
                (client, message_id, job.id),
            )
            self._insert(conn, job)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass  # never mask the original failure
            raise
        finally:
            conn.close()
        return A2aJobOutcome.created, job

    def create_event_job(
        self,
        *,
        source: str,
        event_id: str,
        thread_id: str,
        agent: str,
        prompt: str,
        origin: str,
    ) -> tuple[EventJobOutcome, Job]:
        """Create one job per ``(source, event_id)``, atomically deduped.

        Runs under ``BEGIN IMMEDIATE`` so the dedupe lookup and both inserts
        are one atomic step: concurrent events cannot both create a job.
        Returns ``(outcome, job)``:

        - ``created``: a new committed job - the caller submits it to the pool;
        - ``duplicate``: the event was accepted before - ``job`` is the one
          stored for the first send.
        """
        now = _now()
        job = Job(id=uuid.uuid4().hex[:12], thread_id=thread_id, agent=agent,
                  prompt=prompt, origin=origin, status=JobStatus.queued,
                  created_at=now, updated_at=now)
        conn = self._conn()
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT job_id FROM event_jobs WHERE source = ? AND event_id = ?",
                (source, event_id),
            ).fetchone()
            if row is not None:
                stored = conn.execute(
                    f"SELECT {_COLUMNS} FROM jobs WHERE id = ?", (row["job_id"],)
                ).fetchone()
                if stored is not None:
                    conn.execute("COMMIT")
                    return EventJobOutcome.duplicate, self._row(stored)
                # A dangling dedupe row (its job is gone): forget it here, in
                # the same transaction, so there is nothing to retry.
                conn.execute(
                    "DELETE FROM event_jobs WHERE source = ? AND event_id = ?",
                    (source, event_id),
                )
            conn.execute(
                "INSERT INTO event_jobs (source, event_id, job_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (source, event_id, job.id, now),
            )
            self._insert(conn, job)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass  # never mask the original failure
            raise
        finally:
            conn.close()
        return EventJobOutcome.created, job

    def a2a_message_job(self, client: str, message_id: str) -> str | None:
        """The job id recorded for a previously accepted ``(client, message_id)``."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT job_id FROM a2a_messages WHERE client = ? AND message_id = ?",
                (client, message_id),
            ).fetchone()
        return row["job_id"] if row else None

    def get(self, job_id: str) -> Job | None:
        with self._conn() as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row(row) if row else None

    def latest_for_thread(self, thread_id: str) -> Job | None:
        with self._conn() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM jobs WHERE thread_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
        return self._row(row) if row else None

    def _list_filters(
        self,
        status: JobStatus | None = None,
        undelivered: bool = False,
        origin: str | None = None,
        agent: str | None = None,
    ) -> tuple[str, list]:
        sql = " WHERE 1=1"
        params: list = []
        if status is not None:
            sql += " AND status = ?"
            params.append(status.value)
        if undelivered:
            sql += " AND delivered = 0 AND status IN ('done','failed','cancelled')"
        if origin is not None:
            sql += " AND origin = ?"
            params.append(origin)
        if agent is not None:
            sql += " AND agent = ?"
            params.append(agent)
        return sql, params

    def list(
        self,
        status: JobStatus | None = None,
        undelivered: bool = False,
        origin: str | None = None,
        agent: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Job]:
        where, params = self._list_filters(status, undelivered, origin, agent)
        sql = f"SELECT {_COLUMNS} FROM jobs{where} ORDER BY created_at DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        elif offset:
            sql += " LIMIT -1"
        if offset:
            sql += " OFFSET ?"
            params.append(offset)
        with self._conn() as conn:
            return [self._row(r) for r in conn.execute(sql, params).fetchall()]

    def count(
        self,
        status: JobStatus | None = None,
        undelivered: bool = False,
        origin: str | None = None,
        agent: str | None = None,
    ) -> int:
        where, params = self._list_filters(status, undelivered, origin, agent)
        with self._conn() as conn:
            return conn.execute(f"SELECT COUNT(*) FROM jobs{where}", params).fetchone()[0]

    def list_page(
        self,
        *,
        origin: str,
        page_size: int,
        after: str | None = None,
    ) -> "tuple[list[Job], str | None]":
        """One newest-first page of an origin's jobs, cursored by job id.

        Returns ``(jobs, next_token)``: ``next_token`` is the id of the last
        job on the page when older jobs remain, else ``None``. Passing it back
        as ``after`` continues right after that job - the cursor is the
        ``(created_at, rowid)`` of the anchor, so it stays correct when many
        jobs share a timestamp. A token that does not name a job of this
        origin is rejected with ``ValueError`` (never silently restarted, and
        never revealing whether the job exists at another origin).
        """
        with self._conn() as conn:
            sql = f"SELECT {_COLUMNS} FROM jobs WHERE origin = ?"
            params: list = [origin]
            if after is not None:
                anchor = conn.execute(
                    "SELECT created_at, rowid FROM jobs WHERE id = ? AND origin = ?",
                    (after, origin),
                ).fetchone()
                if anchor is None:
                    raise ValueError(f"unknown page token {after!r}")
                sql += " AND (created_at < ? OR (created_at = ? AND rowid < ?))"
                params += [anchor["created_at"], anchor["created_at"], anchor["rowid"]]
            sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
            params.append(page_size + 1)
            rows = conn.execute(sql, params).fetchall()
        jobs = [self._row(row) for row in rows]
        if len(jobs) <= page_size:
            return jobs, None
        jobs = jobs[:page_size]
        return jobs, jobs[-1].id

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
            row = conn.execute(
                "SELECT draft_slug, error FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            payload = json.dumps(
                {"status": status.value, "draft_slug": row["draft_slug"], "error": row["error"]}
            )
            conn.execute(
                "INSERT INTO job_events (job_id, kind, payload, created_at) VALUES (?,?,?,?)",
                (job_id, "status", payload, fields["updated_at"]),
            )
        return self.get(job_id)

    def events_since(self, job_id: str, after_seq: int = 0, limit: int = 200) -> "list[JobEvent]":
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT seq, job_id, kind, payload, created_at FROM job_events "
                "WHERE job_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (job_id, after_seq, limit),
            ).fetchall()
        return [JobEvent.model_validate(dict(row)) for row in rows]

    def latest_seq(self, job_id: str) -> int:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM job_events WHERE job_id = ?", (job_id,)
            ).fetchone()
        return row[0]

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
