"""Async SQLite persistence layer with WAL mode, migrations, and serialized writes."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from email_triage.models import (
    VALID_CATEGORIES,
    VALID_STATUSES,
    Category,
    EmailStatus,
    ParsedEmail,
    SenderRule,
    TriageDecision,
    TriagedEmailRecord,
)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _row_to_email(row: aiosqlite.Row) -> TriagedEmailRecord:
    reasons_raw = row["reasons_json"]
    try:
        parsed_reasons = json.loads(reasons_raw)
        reasons = (
            tuple(str(item) for item in parsed_reasons) if isinstance(parsed_reasons, list) else ()
        )
    except json.JSONDecodeError:
        reasons = ()

    return TriagedEmailRecord(
        id=int(row["id"]),
        message_uid=str(row["message_uid"]),
        sender=str(row["sender"]),
        subject=str(row["subject"]),
        received_at=str(row["received_at"]),
        category=row["category"],
        priority=int(row["priority"]),
        is_urgent=bool(row["is_urgent"]),
        summary=str(row["summary"]),
        reasons=reasons,
        draft_reply=str(row["draft_reply"]),
        status=row["status"],
        created_at=str(row["created_at"]),
    )


def _row_to_rule(row: aiosqlite.Row) -> SenderRule:
    return SenderRule(
        pattern=str(row["pattern"]),
        category=row["category"],
        priority_boost=int(row["priority_boost"]),
        is_vip=bool(row["is_vip"]),
    )


class Database:
    """Async SQLite store managing triaged emails and sender rules."""

    def __init__(self, database_path: Path | str) -> None:
        self.database_path = (
            Path(database_path) if str(database_path) != ":memory:" else database_path
        )
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Open connection, enable WAL & foreign keys, and apply pending SQL migrations."""
        if self._conn is not None:
            return

        db_target = str(self.database_path)
        if db_target != ":memory:":
            Path(db_target).parent.mkdir(parents=True, exist_ok=True)

        self._conn = await aiosqlite.connect(db_target)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._apply_migrations()

    async def close(self) -> None:
        """Close the underlying SQLite connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database has not been initialized. Call initialize() first.")
        return self._conn

    async def _apply_migrations(self) -> None:
        conn = self._require_conn()
        async with self._write_lock:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                """
            )
            await conn.commit()

            cursor = await conn.execute("SELECT version FROM schema_migrations;")
            applied = {int(row["version"]) for row in await cursor.fetchall()}

            migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
            for path in migration_files:
                prefix = path.name.split("_", 1)[0]
                if not prefix.isdigit():
                    continue
                version = int(prefix)
                if version in applied:
                    continue

                sql_text = path.read_text(encoding="utf-8")
                await conn.executescript(sql_text)
                await conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                    (version, _utc_now_iso()),
                )
                await conn.commit()

    async def get_by_uid(self, message_uid: str) -> TriagedEmailRecord | None:
        """Fetch a triaged email by its unique message_uid."""
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM triaged_emails WHERE message_uid = ?;",
            (message_uid,),
        )
        row = await cursor.fetchone()
        return _row_to_email(row) if row is not None else None

    async def get_email(self, email_id: int) -> TriagedEmailRecord | None:
        """Fetch a triaged email by integer primary key."""
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM triaged_emails WHERE id = ?;",
            (email_id,),
        )
        row = await cursor.fetchone()
        return _row_to_email(row) if row is not None else None

    async def save_triaged_email(
        self,
        email: ParsedEmail,
        decision: TriageDecision,
    ) -> tuple[TriagedEmailRecord, bool]:
        """Insert a triaged email if new; return `(record, created)` for UID deduplication."""
        conn = self._require_conn()
        async with self._write_lock:
            cursor = await conn.execute(
                "SELECT * FROM triaged_emails WHERE message_uid = ?;",
                (email.message_uid,),
            )
            existing = await cursor.fetchone()
            if existing is not None:
                return _row_to_email(existing), False

            now_iso = _utc_now_iso()
            reasons_json = json.dumps(list(decision.reasons))
            insert_cursor = await conn.execute(
                """
                INSERT INTO triaged_emails (
                    message_uid,
                    sender,
                    subject,
                    received_at,
                    category,
                    priority,
                    is_urgent,
                    summary,
                    reasons_json,
                    draft_reply,
                    status,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?);
                """,
                (
                    email.message_uid,
                    email.sender,
                    email.subject,
                    email.received_at,
                    decision.category,
                    decision.priority,
                    1 if decision.is_urgent else 0,
                    decision.summary,
                    reasons_json,
                    decision.draft_reply,
                    now_iso,
                ),
            )
            await conn.commit()

            row_id = insert_cursor.lastrowid
            fetch_cursor = await conn.execute(
                "SELECT * FROM triaged_emails WHERE id = ?;",
                (row_id,),
            )
            inserted = await fetch_cursor.fetchone()
            assert inserted is not None
            return _row_to_email(inserted), True

    async def list_emails(
        self,
        *,
        urgent_only: bool = False,
        category: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[TriagedEmailRecord]:
        """Return triaged emails ordered by priority descending, then newest first."""
        conn = self._require_conn()
        clauses: list[str] = []
        params: list[Any] = []

        if urgent_only:
            clauses.append("is_urgent = 1")
        if category is not None:
            if category not in VALID_CATEGORIES:
                raise ValueError(f"Unsupported category filter: {category}")
            clauses.append("category = ?")
            params.append(category)
        if status is not None:
            if status not in VALID_STATUSES:
                raise ValueError(f"Unsupported status filter: {status}")
            clauses.append("status = ?")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"SELECT * FROM triaged_emails {where_sql} ORDER BY priority DESC, id DESC LIMIT ?;"
        params.append(max(1, limit))

        cursor = await conn.execute(query, tuple(params))
        rows = await cursor.fetchall()
        return [_row_to_email(row) for row in rows]

    async def update_status(
        self,
        email_id: int,
        status: EmailStatus,
        draft_reply: str | None = None,
    ) -> TriagedEmailRecord | None:
        """Update an email's status and optionally its draft reply."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: {status}")

        conn = self._require_conn()
        async with self._write_lock:
            if draft_reply is not None:
                await conn.execute(
                    "UPDATE triaged_emails SET status = ?, draft_reply = ? WHERE id = ?;",
                    (status, draft_reply, email_id),
                )
            else:
                await conn.execute(
                    "UPDATE triaged_emails SET status = ? WHERE id = ?;",
                    (status, email_id),
                )
            await conn.commit()

            cursor = await conn.execute(
                "SELECT * FROM triaged_emails WHERE id = ?;",
                (email_id,),
            )
            row = await cursor.fetchone()
            return _row_to_email(row) if row is not None else None

    async def add_sender_rule(
        self,
        pattern: str,
        *,
        category: Category | None = None,
        priority_boost: int = 0,
        is_vip: bool = False,
    ) -> SenderRule:
        """Create or update a sender/domain rule."""
        normalized = pattern.strip().lower()
        if not normalized:
            raise ValueError("Sender pattern cannot be empty.")
        if category is not None and category not in VALID_CATEGORIES:
            raise ValueError(f"Invalid category: {category}")

        conn = self._require_conn()
        async with self._write_lock:
            await conn.execute(
                """
                INSERT INTO sender_rules (pattern, category, priority_boost, is_vip)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(pattern) DO UPDATE SET
                    category = excluded.category,
                    priority_boost = excluded.priority_boost,
                    is_vip = excluded.is_vip;
                """,
                (normalized, category, int(priority_boost), 1 if is_vip else 0),
            )
            await conn.commit()

            cursor = await conn.execute(
                "SELECT * FROM sender_rules WHERE pattern = ?;",
                (normalized,),
            )
            row = await cursor.fetchone()
            assert row is not None
            return _row_to_rule(row)

    async def list_sender_rules(self) -> list[SenderRule]:
        """List all configured sender rules."""
        conn = self._require_conn()
        cursor = await conn.execute("SELECT * FROM sender_rules ORDER BY pattern ASC;")
        rows = await cursor.fetchall()
        return [_row_to_rule(row) for row in rows]

    async def get_stats(self) -> dict[str, Any]:
        """Compute aggregate dashboard statistics."""
        conn = self._require_conn()
        total_cur = await conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN is_urgent = 1 THEN 1 ELSE 0 END), 0) AS urgent_count,
                COALESCE(SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END), 0) AS pending_count,
                COALESCE(SUM(CASE WHEN status = 'replied' THEN 1 ELSE 0 END), 0) AS replied_count
            FROM triaged_emails;
            """
        )
        totals = await total_cur.fetchone()

        cat_cur = await conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM triaged_emails GROUP BY category;"
        )
        by_category = {str(row["category"]): int(row["cnt"]) for row in await cat_cur.fetchall()}

        status_cur = await conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM triaged_emails GROUP BY status;"
        )
        by_status = {str(row["status"]): int(row["cnt"]) for row in await status_cur.fetchall()}

        return {
            "total": int(totals["total"]) if totals else 0,
            "urgent_count": int(totals["urgent_count"]) if totals else 0,
            "pending_count": int(totals["pending_count"]) if totals else 0,
            "replied_count": int(totals["replied_count"]) if totals else 0,
            "by_category": by_category,
            "by_status": by_status,
        }
