"""Spend ledger + hard caps for model calls.

SQLite-backed ledger of estimated model spend, with per-day / per-month /
per-scope (job) caps that raise :class:`BudgetExceeded` before a call is made.
Never breaks a model call: sqlite failures are logged and fail-open.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from . import metrics
from .config import BudgetConfig

logger = logging.getLogger("staffd.spend")

_db_path: Path | None = None
_budget: BudgetConfig = BudgetConfig()
_scope: ContextVar[str] = ContextVar("spend.scope", default="")
_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


class BudgetExceeded(RuntimeError):
    """Raised when a configured spend cap would be exceeded."""


def configure(db_path: Path | None, budget: BudgetConfig | None = None) -> None:
    global _db_path, _budget, _conn
    if _conn is not None:
        try:
            _conn.close()
        except sqlite3.Error:
            pass
    _db_path = Path(db_path) if db_path is not None else None
    _budget = budget or BudgetConfig()
    if _db_path is not None:
        _db_path.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(_db_path), check_same_thread=False)
        _conn.execute(
            "CREATE TABLE IF NOT EXISTS spend ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "ts TEXT NOT NULL, "
            "scope TEXT NOT NULL DEFAULT '', "
            "role TEXT NOT NULL, "
            "provider TEXT NOT NULL, "
            "model TEXT NOT NULL, "
            "input_tokens INTEGER NOT NULL DEFAULT 0, "
            "output_tokens INTEGER NOT NULL DEFAULT 0, "
            "cost_usd REAL NOT NULL DEFAULT 0.0)"
        )
        _conn.execute("CREATE INDEX IF NOT EXISTS ix_spend_ts ON spend(ts)")
        _conn.commit()
    else:
        _conn = None


def reset() -> None:
    global _db_path, _budget, _conn
    if _conn is not None:
        try:
            _conn.close()
        except sqlite3.Error:
            pass
    _db_path = None
    _budget = BudgetConfig()
    _conn = None


@contextmanager
def scoped(scope_id: str):
    token = _scope.set(scope_id)
    try:
        yield
    finally:
        _scope.reset(token)


def estimate_tokens(chars: int) -> int:
    return (chars + 3) // 4 if chars > 0 else 0


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def record_call(
    *,
    role: str,
    provider: str,
    model: str,
    input_chars: int = 0,
    output_chars: int = 0,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    price_in_per_m: float = 0.0,
    price_out_per_m: float = 0.0,
) -> float:
    if _conn is None:
        return 0.0
    in_tokens = input_tokens if input_tokens is not None else estimate_tokens(input_chars)
    out_tokens = output_tokens if output_tokens is not None else estimate_tokens(output_chars)
    cost = in_tokens / 1_000_000 * price_in_per_m + out_tokens / 1_000_000 * price_out_per_m
    try:
        with _lock:
            _conn.execute(
                "INSERT INTO spend (ts, scope, role, provider, model, input_tokens, "
                "output_tokens, cost_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (_utc_now(), _scope.get(), role, provider, model, in_tokens, out_tokens, cost),
            )
            _conn.commit()
    except sqlite3.Error as exc:
        logger.warning("spend record failed: %s", exc)
        return 0.0
    try:
        metrics.MODEL_COST_USD.inc(cost, role=role, model=model)
    except Exception:  # metrics must never break a model call
        logger.exception("spend metric failed")
    return cost


def check_budget(role: str = "") -> None:
    if _conn is None:
        return
    now = datetime.now(timezone.utc)
    today_prefix = now.date().isoformat()
    month_prefix = now.strftime("%Y-%m")
    try:
        with _lock:
            today = _conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) FROM spend WHERE ts LIKE ?",
                (f"{today_prefix}%",),
            ).fetchone()[0]
            month = _conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) FROM spend WHERE ts LIKE ?",
                (f"{month_prefix}%",),
            ).fetchone()[0]
            scope = _scope.get()
            scope_total = 0.0
            if scope:
                scope_total = _conn.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0.0) FROM spend WHERE scope = ?",
                    (scope,),
                ).fetchone()[0]
    except sqlite3.Error as exc:
        logger.warning("spend budget check failed: %s", exc)
        return
    if _budget.daily_usd > 0 and today >= _budget.daily_usd:
        raise BudgetExceeded(
            f"daily spend cap reached: ${today:.4f} >= ${_budget.daily_usd:.4f} (role {role})"
        )
    if _budget.monthly_usd > 0 and month >= _budget.monthly_usd:
        raise BudgetExceeded(
            f"monthly spend cap reached: ${month:.4f} >= ${_budget.monthly_usd:.4f} (role {role})"
        )
    if _budget.job_usd > 0 and scope and scope_total >= _budget.job_usd:
        raise BudgetExceeded(
            f"job spend cap reached: ${scope_total:.4f} >= ${_budget.job_usd:.4f} (role {role})"
        )


def summary() -> dict:
    if _conn is None:
        return {
            "budget": {
                "daily_usd": _budget.daily_usd,
                "monthly_usd": _budget.monthly_usd,
                "job_usd": _budget.job_usd,
            },
            "today_usd": 0.0,
            "month_usd": 0.0,
            "by_role_today": {},
            "recent": [],
        }
    now = datetime.now(timezone.utc)
    today_prefix = now.date().isoformat()
    month_prefix = now.strftime("%Y-%m")
    try:
        with _lock:
            today = _conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) FROM spend WHERE ts LIKE ?",
                (f"{today_prefix}%",),
            ).fetchone()[0]
            month = _conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) FROM spend WHERE ts LIKE ?",
                (f"{month_prefix}%",),
            ).fetchone()[0]
            by_role = dict(
                _conn.execute(
                    "SELECT role, COALESCE(SUM(cost_usd), 0.0) FROM spend "
                    "WHERE ts LIKE ? GROUP BY role",
                    (f"{today_prefix}%",),
                ).fetchall()
            )
            recent = [
                {
                    "ts": row[0],
                    "scope": row[1],
                    "role": row[2],
                    "provider": row[3],
                    "model": row[4],
                    "input_tokens": row[5],
                    "output_tokens": row[6],
                    "cost_usd": row[7],
                }
                for row in _conn.execute(
                    "SELECT ts, scope, role, provider, model, input_tokens, output_tokens, cost_usd "
                    "FROM spend ORDER BY id DESC LIMIT 50"
                ).fetchall()
            ]
    except sqlite3.Error as exc:
        logger.warning("spend summary failed: %s", exc)
        today = month = 0.0
        by_role = {}
        recent = []
    return {
        "budget": {
            "daily_usd": _budget.daily_usd,
            "monthly_usd": _budget.monthly_usd,
            "job_usd": _budget.job_usd,
        },
        "today_usd": float(today),
        "month_usd": float(month),
        "by_role_today": {str(k): float(v) for k, v in by_role.items()},
        "recent": recent,
    }
