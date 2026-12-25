"""CRM / deal-state store: SQLite-backed companies, contacts, deals, activities, signals."""

import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


class CrmStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS companies ("
                "id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, domain TEXT DEFAULT '', "
                "notes TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS contacts ("
                "id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT DEFAULT '', "
                "title TEXT DEFAULT '', company_id TEXT, linkedin_url TEXT DEFAULT '', "
                "notes TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS deals ("
                "id TEXT PRIMARY KEY, title TEXT NOT NULL, company_id TEXT, contact_id TEXT, "
                "stage TEXT NOT NULL DEFAULT 'new', status TEXT NOT NULL DEFAULT 'open', "
                "value_usd REAL NOT NULL DEFAULT 0, notes TEXT DEFAULT '', "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS activities ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, deal_id TEXT, company_id TEXT, "
                "kind TEXT NOT NULL, summary TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS signals ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, detail TEXT NOT NULL, "
                "source TEXT DEFAULT '', company_id TEXT, deal_id TEXT, created_at TEXT NOT NULL)"
            )

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _row_dict(row: sqlite3.Row) -> dict:
        return dict(row)

    # --- companies ---

    def create_company(self, name: str, domain: str = "", notes: str = "") -> dict:
        if not name or not name.strip():
            raise ValueError("company name must not be empty")
        now = _now()
        cid = _new_id()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO companies (id, name, domain, notes, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (cid, name, domain, notes, now, now),
            )
            row = conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()
        return self._row_dict(row)

    def list_companies(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM companies ORDER BY name").fetchall()
        return [self._row_dict(r) for r in rows]

    # --- contacts ---

    def create_contact(
        self,
        name: str,
        email: str = "",
        company_id: str | None = None,
        title: str = "",
        linkedin_url: str = "",
        notes: str = "",
    ) -> dict:
        if not name or not name.strip():
            raise ValueError("contact name must not be empty")
        now = _now()
        cid = _new_id()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO contacts (id, name, email, title, company_id, linkedin_url, "
                "notes, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (cid, name, email, title, company_id, linkedin_url, notes, now, now),
            )
            row = conn.execute("SELECT * FROM contacts WHERE id = ?", (cid,)).fetchone()
        return self._row_dict(row)

    def list_contacts(self, company_id: str | None = None) -> list[dict]:
        if company_id is None:
            sql = "SELECT * FROM contacts ORDER BY name"
            params: tuple = ()
        else:
            sql = "SELECT * FROM contacts WHERE company_id = ? ORDER BY name"
            params = (company_id,)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_dict(r) for r in rows]

    # --- deals ---

    def create_deal(
        self,
        title: str,
        company_id: str | None = None,
        contact_id: str | None = None,
        stage: str = "new",
        value_usd: float = 0.0,
        notes: str = "",
    ) -> dict:
        if not title or not title.strip():
            raise ValueError("deal title must not be empty")
        now = _now()
        did = _new_id()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO deals (id, title, company_id, contact_id, stage, status, "
                "value_usd, notes, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (did, title, company_id, contact_id, stage, "open", value_usd, notes, now, now),
            )
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (did,)).fetchone()
        return self._row_dict(row)

    def get_deal(self, deal_id: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        return self._row_dict(row) if row else None

    def list_deals(self, status: str | None = None, stage: str | None = None) -> list[dict]:
        sql = "SELECT * FROM deals WHERE 1=1"
        params: list = []
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        if stage is not None:
            sql += " AND stage = ?"
            params.append(stage)
        sql += " ORDER BY created_at DESC, id DESC"
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_dict(r) for r in rows]

    def update_deal(
        self,
        deal_id: str,
        *,
        stage: str | None = None,
        status: str | None = None,
        value_usd: float | None = None,
        notes: str | None = None,
        contact_id: str | None = None,
    ) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
            if row is None:
                return None
            old = self._row_dict(row)
            fields: dict[str, object] = {}
            if stage is not None:
                fields["stage"] = stage
            if status is not None:
                fields["status"] = status
            if value_usd is not None:
                fields["value_usd"] = value_usd
            if notes is not None:
                fields["notes"] = notes
            if contact_id is not None:
                fields["contact_id"] = contact_id
            if fields:
                fields["updated_at"] = _now()
                assignments = ", ".join(f"{k} = ?" for k in fields)
                conn.execute(
                    f"UPDATE deals SET {assignments} WHERE id = ?",
                    (*fields.values(), deal_id),
                )
                if "stage" in fields and fields["stage"] != old["stage"]:
                    conn.execute(
                        "INSERT INTO activities (deal_id, kind, summary, created_at) "
                        "VALUES (?,?,?,?)",
                        (
                            deal_id,
                            "stage_change",
                            f"{old['stage']} -> {fields['stage']}",
                            _now(),
                        ),
                    )
                if "status" in fields and fields["status"] != old["status"]:
                    conn.execute(
                        "INSERT INTO activities (deal_id, kind, summary, created_at) "
                        "VALUES (?,?,?,?)",
                        (
                            deal_id,
                            "status_change",
                            f"{old['status']} -> {fields['status']}",
                            _now(),
                        ),
                    )
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
        return self._row_dict(row)

    # --- activities ---

    def log_activity(
        self,
        kind: str,
        summary: str,
        deal_id: str | None = None,
        company_id: str | None = None,
    ) -> dict:
        if not kind or not kind.strip():
            raise ValueError("activity kind must not be empty")
        if not summary or not summary.strip():
            raise ValueError("activity summary must not be empty")
        now = _now()
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO activities (deal_id, company_id, kind, summary, created_at) "
                "VALUES (?,?,?,?,?)",
                (deal_id, company_id, kind, summary, now),
            )
            aid = cur.lastrowid
            row = conn.execute("SELECT * FROM activities WHERE id = ?", (aid,)).fetchone()
        return self._row_dict(row)

    def list_activities(self, deal_id: str | None = None, limit: int = 50) -> list[dict]:
        if deal_id is None:
            sql = "SELECT * FROM activities ORDER BY id DESC LIMIT ?"
            params: tuple = (limit,)
        else:
            sql = "SELECT * FROM activities WHERE deal_id = ? ORDER BY id DESC LIMIT ?"
            params = (deal_id, limit)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_dict(r) for r in rows]

    # --- signals ---

    def add_signal(
        self,
        kind: str,
        detail: str,
        source: str = "",
        company_id: str | None = None,
        deal_id: str | None = None,
    ) -> dict:
        if not detail or not detail.strip():
            raise ValueError("signal detail must not be empty")
        now = _now()
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO signals (kind, detail, source, company_id, deal_id, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (kind, detail, source, company_id, deal_id, now),
            )
            sid = cur.lastrowid
            row = conn.execute("SELECT * FROM signals WHERE id = ?", (sid,)).fetchone()
        return self._row_dict(row)

    def list_signals(self, company_id: str | None = None, limit: int = 50) -> list[dict]:
        if company_id is None:
            sql = "SELECT * FROM signals ORDER BY id DESC LIMIT ?"
            params: tuple = (limit,)
        else:
            sql = "SELECT * FROM signals WHERE company_id = ? ORDER BY id DESC LIMIT ?"
            params = (company_id, limit)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_dict(r) for r in rows]
