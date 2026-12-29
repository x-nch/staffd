"""Per-turn model I/O capture, stored in the jobs SQLite DB."""

import argparse
import json
import logging
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS turns ("
    "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
    "job_id TEXT NOT NULL, turn INTEGER NOT NULL, "
    "role TEXT, model TEXT, provider TEXT, "
    "messages TEXT, completion TEXT, tool_calls TEXT, "
    "prompt_tokens INTEGER, completion_tokens INTEGER, "
    "latency_ms INTEGER, created_at TEXT)"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class TraceStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(_SCHEMA)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_job ON turns (job_id, turn)")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def record_turn(
        self,
        job_id: str,
        *,
        role: str | None,
        model: str | None,
        provider: str | None,
        messages: list[dict],
        completion: str,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        latency_ms: int | None = None,
    ) -> int:
        with self._conn() as conn:
            turn = conn.execute(
                "SELECT COALESCE(MAX(turn), 0) + 1 FROM turns WHERE job_id = ?", (job_id,)
            ).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO turns (job_id, turn, role, model, provider, messages, "
                "completion, tool_calls, prompt_tokens, completion_tokens, latency_ms, "
                "created_at) VALUES (?,?,?,?,?,?,?,NULL,?,?,?,?)",
                (
                    job_id, turn, role, model, provider, json.dumps(messages), completion,
                    prompt_tokens, completion_tokens, latency_ms, _now(),
                ),
            )
            return cur.lastrowid

    def iter_turns(
        self,
        *,
        since: str | None = None,
        until: str | None = None,
        role: str | None = None,
    ) -> Iterator[sqlite3.Row]:
        sql = "SELECT * FROM turns"
        where: list[str] = []
        args: list[str] = []
        if since:
            where.append("created_at >= ?")
            args.append(since)
        if until:
            where.append("created_at <= ?")
            args.append(until)
        if role:
            where.append("role = ?")
            args.append(role)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY seq"
        with self._conn() as conn:
            yield from conn.execute(sql, args)

    def turns_for(self, job_id: str) -> list[dict]:
        """All model turns for one job, oldest first (by the per-job ``turn`` counter)."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT turn, role, model, provider, completion, tool_calls, "
                "latency_ms, created_at FROM turns WHERE job_id = ? ORDER BY turn",
                (job_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def count(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]

    def record_tool_call(self, job_id: str, name: str, args: dict) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT seq, tool_calls FROM turns WHERE job_id = ? ORDER BY seq DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            if row is None:
                return False
            calls = json.loads(row["tool_calls"] or "[]")
            calls.append({"tool": name, "args": args})
            conn.execute(
                "UPDATE turns SET tool_calls = ? WHERE seq = ?", (json.dumps(calls), row["seq"])
            )
            return True

    def prune(self, older_than_days: int) -> int:
        cutoff = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() - older_than_days * 86400, tz=timezone.utc
        ).isoformat(timespec="seconds").replace("+00:00", "Z")
        with self._conn() as conn:
            return conn.execute("DELETE FROM turns WHERE created_at < ?", (cutoff,)).rowcount


logger = logging.getLogger("staffd.traces")

_store: TraceStore | None = None
_current_job: ContextVar[str | None] = ContextVar("staffd_trace_job", default=None)


def configure(db_path: Path | None) -> None:
    global _store
    _store = TraceStore(db_path) if db_path is not None else None


def store() -> TraceStore | None:
    return _store


def set_job(job_id: str) -> Token:
    return _current_job.set(job_id)


def reset_job(token: Token) -> None:
    _current_job.reset(token)


def current_job() -> str | None:
    return _current_job.get()


@contextmanager
def trace_job(job_id: str):
    token = set_job(job_id)
    try:
        yield
    finally:
        reset_job(token)


def record_turn(**kwargs) -> int | None:
    job_id = _current_job.get()
    if _store is None or job_id is None:
        return None
    try:
        return _store.record_turn(job_id, **kwargs)
    except Exception as exc:  # tracing must never break a model call
        logger.warning("trace_write_failed", extra={"error": str(exc)})
        return None


def record_tool_call(name: str, args: dict) -> bool:
    job_id = _current_job.get()
    if _store is None or job_id is None:
        return False
    try:
        return _store.record_tool_call(job_id, name, args)
    except Exception as exc:
        logger.warning("trace_write_failed", extra={"error": str(exc)})
        return False


def _jobs_columns(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='jobs'"
    ).fetchone()
    return row is not None


def _export(db: Path, out: Path, since: str | None, until: str | None, role: str | None) -> int:
    store = TraceStore(db)
    count = 0
    with sqlite3.connect(db) as conn, out.open("w") as fh:
        conn.row_factory = sqlite3.Row
        has_jobs = _jobs_columns(conn)
        for row in store.iter_turns(since=since, until=until, role=role):
            job = None
            if has_jobs:
                j = conn.execute(
                    "SELECT status, agent, delivered, result_path, draft_slug FROM jobs WHERE id = ?",
                    (row["job_id"],),
                ).fetchone()
                job = dict(j) if j else None
            line = dict(row)
            line["messages"] = json.loads(line["messages"] or "[]")
            line["tool_calls"] = json.loads(line["tool_calls"] or "null")
            line["job"] = job
            fh.write(json.dumps(line) + "\n")
            count += 1
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m staffd.traces")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("export", help="export turns as JSONL")
    ex.add_argument("--db", type=Path, required=True)
    ex.add_argument("--out", type=Path, required=True)
    ex.add_argument("--since")
    ex.add_argument("--until")
    ex.add_argument("--role")
    pr = sub.add_parser("prune", help="delete turns older than N days")
    pr.add_argument("--db", type=Path, required=True)
    pr.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)
    if args.cmd == "export":
        _export(args.db, args.out, args.since, args.until, args.role)
    else:
        TraceStore(args.db).prune(args.days)
    return 0


if __name__ == "__main__":
    sys.exit(main())
