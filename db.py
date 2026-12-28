"""Async database layer supporting PostgreSQL (Railway) and SQLite (local fallback)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import aiosqlite

try:
    import asyncpg
except ImportError:  # pragma: no cover - optional when running SQLite-only
    asyncpg = None  # type: ignore[assignment]

from config import Settings

logger = logging.getLogger(__name__)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    cid TEXT PRIMARY KEY,
    ign TEXT NOT NULL,
    server_id TEXT NOT NULL DEFAULT '90001',
    discord_id BIGINT UNIQUE,
    discord_tag TEXT,
    verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rewards (
    id SERIAL PRIMARY KEY,
    cid TEXT NOT NULL REFERENCES users(cid) ON DELETE CASCADE,
    event TEXT NOT NULL,
    code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    sent_at TEXT,
    claimed_at TEXT,
    created_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_rewards_cid_status ON rewards(cid, status);

CREATE TABLE IF NOT EXISTS redemptions (
    id SERIAL PRIMARY KEY,
    cid TEXT NOT NULL,
    server_id TEXT NOT NULL,
    code TEXT NOT NULL,
    status TEXT NOT NULL,
    portal_code INTEGER,
    message TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_redemptions_cid_code ON redemptions(cid, code);

CREATE TABLE IF NOT EXISTS audit_log (
    id SERIAL PRIMARY KEY,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    target_cid TEXT,
    details TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bulk_user_batches (
    id SERIAL PRIMARY KEY,
    actor TEXT NOT NULL,
    created_count INTEGER NOT NULL,
    updated_count INTEGER NOT NULL,
    total_count INTEGER NOT NULL,
    changes_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    undone_at TEXT,
    undone_by TEXT
);
"""

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    cid TEXT PRIMARY KEY,
    ign TEXT NOT NULL,
    server_id TEXT NOT NULL DEFAULT '90001',
    discord_id INTEGER UNIQUE,
    discord_tag TEXT,
    verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rewards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cid TEXT NOT NULL REFERENCES users(cid) ON DELETE CASCADE,
    event TEXT NOT NULL,
    code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    sent_at TEXT,
    claimed_at TEXT,
    created_by TEXT
);

CREATE INDEX IF NOT EXISTS idx_rewards_cid_status ON rewards(cid, status);

CREATE TABLE IF NOT EXISTS redemptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cid TEXT NOT NULL,
    server_id TEXT NOT NULL,
    code TEXT NOT NULL,
    status TEXT NOT NULL,
    portal_code INTEGER,
    message TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_redemptions_cid_code ON redemptions(cid, code);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    target_cid TEXT,
    details TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bulk_user_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    created_count INTEGER NOT NULL,
    updated_count INTEGER NOT NULL,
    total_count INTEGER NOT NULL,
    changes_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    undone_at TEXT,
    undone_by TEXT
);
"""


class Database:
    """Unified async database interface over PostgreSQL (asyncpg) or SQLite (aiosqlite)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.is_postgres = settings.use_postgres
        self._pg_pool: Any = None
        self._sqlite_conn: aiosqlite.Connection | None = None

    @property
    def backend_name(self) -> str:
        return "postgresql" if self.is_postgres else "sqlite"

    async def connect(self) -> None:
        if self.is_postgres:
            if asyncpg is None:
                raise RuntimeError("asyncpg is required when DATABASE_URL is set to PostgreSQL.")
            url = self.settings.normalized_postgres_url()
            logger.info("Connecting to PostgreSQL database...")
            self._pg_pool = await asyncpg.create_pool(url, min_size=1, max_size=5)
            async with self._pg_pool.acquire() as conn:
                await conn.execute(POSTGRES_SCHEMA)
                await conn.execute(
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS server_id TEXT NOT NULL DEFAULT '90001';"
                )
                await conn.execute(
                    """
                    UPDATE redemptions
                    SET status = 'ok'
                    WHERE status = 'fail'
                      AND (portal_code IN (0, 1) OR LOWER(COALESCE(message, '')) LIKE '%redemption successful%');
                    """
                )
            logger.info("PostgreSQL database initialized.")
        else:
            self.settings.ensure_sqlite_dir()
            logger.info("Connecting to SQLite database at %s", self.settings.sqlite_path)
            self._sqlite_conn = await aiosqlite.connect(self.settings.sqlite_path)
            self._sqlite_conn.row_factory = aiosqlite.Row
            await self._sqlite_conn.execute("PRAGMA foreign_keys = ON;")
            await self._sqlite_conn.executescript(SQLITE_SCHEMA)
            async with self._sqlite_conn.execute("PRAGMA table_info(users);") as cursor:
                columns = {str(row["name"]) for row in await cursor.fetchall()}
            if "server_id" not in columns:
                await self._sqlite_conn.execute(
                    "ALTER TABLE users ADD COLUMN server_id TEXT NOT NULL DEFAULT '90001';"
                )
            await self._sqlite_conn.execute(
                """
                UPDATE redemptions
                SET status = 'ok'
                WHERE status = 'fail'
                  AND (portal_code IN (0, 1) OR LOWER(COALESCE(message, '')) LIKE '%redemption successful%');
                """
            )
            await self._sqlite_conn.commit()
            logger.info("SQLite database initialized.")

    async def close(self) -> None:
        if self._pg_pool is not None:
            await self._pg_pool.close()
            self._pg_pool = None
        if self._sqlite_conn is not None:
            await self._sqlite_conn.close()
            self._sqlite_conn = None

    def _to_pg_query(self, query: str) -> str:
        # Convert ? placeholders to $1, $2, ... for asyncpg
        parts = query.split("?")
        if len(parts) == 1:
            return query
        out: list[str] = []
        for idx, part in enumerate(parts[:-1], start=1):
            out.append(part)
            out.append(f"${idx}")
        out.append(parts[-1])
        return "".join(out)

    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        if self.is_postgres:
            assert self._pg_pool is not None
            async with self._pg_pool.acquire() as conn:
                await conn.execute(self._to_pg_query(query), *params)
        else:
            assert self._sqlite_conn is not None
            await self._sqlite_conn.execute(query, params)
            await self._sqlite_conn.commit()

    async def execute_returning_id(self, query: str, params: tuple[Any, ...] = ()) -> int:
        if self.is_postgres:
            assert self._pg_pool is not None
            pg_query = self._to_pg_query(query)
            if "RETURNING" not in pg_query.upper():
                pg_query = f"{pg_query.rstrip(';')} RETURNING id"
            async with self._pg_pool.acquire() as conn:
                row = await conn.fetchrow(pg_query, *params)
                return int(row["id"])
        else:
            assert self._sqlite_conn is not None
            cursor = await self._sqlite_conn.execute(query, params)
            await self._sqlite_conn.commit()
            return int(cursor.lastrowid)

    async def fetch_one(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        if self.is_postgres:
            assert self._pg_pool is not None
            async with self._pg_pool.acquire() as conn:
                row = await conn.fetchrow(self._to_pg_query(query), *params)
                return dict(row) if row is not None else None
        else:
            assert self._sqlite_conn is not None
            async with self._sqlite_conn.execute(query, params) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row is not None else None

    async def fetch_all(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        if self.is_postgres:
            assert self._pg_pool is not None
            async with self._pg_pool.acquire() as conn:
                rows = await conn.fetch(self._to_pg_query(query), *params)
                return [dict(r) for r in rows]
        else:
            assert self._sqlite_conn is not None
            async with self._sqlite_conn.execute(query, params) as cursor:
                rows = await cursor.fetchall()
                return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Audit log
    # ------------------------------------------------------------------

    async def log_audit(
        self,
        action: str,
        actor: str,
        target_cid: str | None = None,
        details: str | None = None,
    ) -> None:
        await self.execute(
            """
            INSERT INTO audit_log (action, actor, target_cid, details, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (action, actor, target_cid, details, utc_now_iso()),
        )

    async def list_audit_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        return await self.fetch_all(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
            (limit,),
        )

    # ------------------------------------------------------------------
    # Users (CID + IGN + Discord link)
    # ------------------------------------------------------------------

    async def get_user_by_cid(self, cid: str) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM users WHERE cid = ?", (cid,))

    async def get_user_by_discord_id(self, discord_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM users WHERE discord_id = ?", (discord_id,))

    async def upsert_user(self, cid: str, ign: str) -> bool:
        """Insert a new CID+IGN or update IGN if CID exists. Returns True if newly created."""
        now = utc_now_iso()
        existing = await self.get_user_by_cid(cid)
        if existing is None:
            await self.execute(
                """
                INSERT INTO users (cid, ign, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (cid, ign, now, now),
            )
            return True
        await self.execute(
            """
            UPDATE users SET ign = ?, updated_at = ?
            WHERE cid = ?
            """,
            (ign, now, cid),
        )
        return False

    async def update_user(
        self,
        current_cid: str,
        new_cid: str,
        ign: str,
        server_id: str,
    ) -> dict[str, Any] | None:
        """Update a user's IGN, server, and optionally rename CID atomically without cascading deletes."""
        existing = await self.get_user_by_cid(current_cid)
        if existing is None:
            return None

        now = utc_now_iso()
        if new_cid == current_cid:
            await self.execute(
                """
                UPDATE users SET ign = ?, server_id = ?, updated_at = ?
                WHERE cid = ?
                """,
                (ign, server_id, now, current_cid),
            )
            return await self.get_user_by_cid(current_cid)

        if await self.get_user_by_cid(new_cid) is not None:
            raise ValueError(f"CID '{new_cid}' already exists.")

        insert_sql = """
            INSERT INTO users (cid, ign, server_id, discord_id, discord_tag, verified_at, created_at, updated_at)
            VALUES (?, ?, ?, NULL, ?, ?, ?, ?)
        """
        insert_params = (
            new_cid,
            ign,
            server_id,
            existing["discord_tag"],
            existing["verified_at"],
            existing["created_at"],
            now,
        )
        move_rewards_sql = "UPDATE rewards SET cid = ? WHERE cid = ?"
        move_redemptions_sql = "UPDATE redemptions SET cid = ? WHERE cid = ?"
        delete_old_sql = "DELETE FROM users WHERE cid = ?"
        restore_discord_sql = "UPDATE users SET discord_id = ? WHERE cid = ?"

        if self.is_postgres:
            assert self._pg_pool is not None
            async with self._pg_pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(self._to_pg_query(insert_sql), *insert_params)
                    await conn.execute(self._to_pg_query(move_rewards_sql), new_cid, current_cid)
                    await conn.execute(self._to_pg_query(move_redemptions_sql), new_cid, current_cid)
                    await conn.execute(self._to_pg_query(delete_old_sql), current_cid)
                    if existing["discord_id"] is not None:
                        await conn.execute(
                            self._to_pg_query(restore_discord_sql),
                            existing["discord_id"],
                            new_cid,
                        )
        else:
            assert self._sqlite_conn is not None
            try:
                await self._sqlite_conn.execute(insert_sql, insert_params)
                await self._sqlite_conn.execute(move_rewards_sql, (new_cid, current_cid))
                await self._sqlite_conn.execute(move_redemptions_sql, (new_cid, current_cid))
                await self._sqlite_conn.execute(delete_old_sql, (current_cid,))
                if existing["discord_id"] is not None:
                    await self._sqlite_conn.execute(
                        restore_discord_sql, (existing["discord_id"], new_cid)
                    )
                await self._sqlite_conn.commit()
            except Exception:
                await self._sqlite_conn.rollback()
                raise

        return await self.get_user_by_cid(new_cid)

    async def delete_user(self, cid: str) -> bool:
        existing = await self.get_user_by_cid(cid)
        if existing is None:
            return False
        await self.execute("DELETE FROM users WHERE cid = ?", (cid,))
        return True

    async def list_users(self, search: str = "") -> list[dict[str, Any]]:
        if search.strip():
            pattern = f"%{search.strip()}%"
            return await self.fetch_all(
                """
                SELECT * FROM users
                WHERE UPPER(cid) LIKE UPPER(?) OR UPPER(ign) LIKE UPPER(?) OR COALESCE(UPPER(discord_tag), '') LIKE UPPER(?)
                ORDER BY cid ASC
                """,
                (pattern, pattern, pattern),
            )
        return await self.fetch_all("SELECT * FROM users ORDER BY cid ASC")

    async def link_discord_user(self, cid: str, discord_id: int, discord_tag: str) -> bool:
        """Atomically link a Discord user to an unclaimed CID. Never overwrites an existing link."""
        now = utc_now_iso()
        if self.is_postgres:
            assert self._pg_pool is not None
            async with self._pg_pool.acquire() as conn:
                status = await conn.execute(
                    self._to_pg_query(
                        """
                        UPDATE users
                        SET discord_id = ?, discord_tag = ?, verified_at = ?, updated_at = ?
                        WHERE cid = ? AND discord_id IS NULL
                        """
                    ),
                    discord_id,
                    discord_tag,
                    now,
                    now,
                    cid,
                )
                return status.endswith(" 1")
        else:
            assert self._sqlite_conn is not None
            cursor = await self._sqlite_conn.execute(
                """
                UPDATE users
                SET discord_id = ?, discord_tag = ?, verified_at = ?, updated_at = ?
                WHERE cid = ? AND discord_id IS NULL
                """,
                (discord_id, discord_tag, now, now, cid),
            )
            await self._sqlite_conn.commit()
            return cursor.rowcount == 1

    async def unlink_discord_user(
        self, cid: str, expected_discord_id: int | None = None
    ) -> bool:
        """Unlink a Discord user from a CID, optionally requiring the caller to match the current linker."""
        now = utc_now_iso()
        if expected_discord_id is not None:
            query = """
                UPDATE users
                SET discord_id = NULL, discord_tag = NULL, verified_at = NULL, updated_at = ?
                WHERE cid = ? AND discord_id = ?
            """
            params: tuple[Any, ...] = (now, cid, expected_discord_id)
        else:
            query = """
                UPDATE users
                SET discord_id = NULL, discord_tag = NULL, verified_at = NULL, updated_at = ?
                WHERE cid = ? AND discord_id IS NOT NULL
            """
            params = (now, cid)

        if self.is_postgres:
            assert self._pg_pool is not None
            async with self._pg_pool.acquire() as conn:
                status = await conn.execute(self._to_pg_query(query), *params)
                return status.endswith(" 1")
        else:
            assert self._sqlite_conn is not None
            cursor = await self._sqlite_conn.execute(query, params)
            await self._sqlite_conn.commit()
            return cursor.rowcount == 1

    async def update_user_ign(self, cid: str, ign: str) -> None:
        now = utc_now_iso()
        await self.execute(
            "UPDATE users SET ign = ?, updated_at = ? WHERE cid = ?",
            (ign, now, cid),
        )

    async def update_user_server(self, cid: str, server_id: str) -> None:
        now = utc_now_iso()
        await self.execute(
            "UPDATE users SET server_id = ?, updated_at = ? WHERE cid = ?",
            (server_id, now, cid),
        )

    # ------------------------------------------------------------------
    # Rewards (codes per CID + event)
    # ------------------------------------------------------------------

    async def create_reward(
        self,
        cid: str,
        event: str,
        code: str,
        created_by: str = "admin",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        reward_id = await self.execute_returning_id(
            """
            INSERT INTO rewards (cid, event, code, status, created_at, created_by)
            VALUES (?, ?, ?, 'pending', ?, ?)
            """,
            (cid, event, code, now, created_by),
        )
        row = await self.fetch_one("SELECT * FROM rewards WHERE id = ?", (reward_id,))
        assert row is not None
        return row

    async def list_rewards(
        self,
        status: str | None = None,
        cid: str | None = None,
        search: str = "",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status in {"pending", "claimed"}:
            clauses.append("r.status = ?")
            params.append(status)
        if cid:
            clauses.append("r.cid = ?")
            params.append(cid)
        if search.strip():
            pattern = f"%{search.strip()}%"
            clauses.append(
                "(UPPER(r.cid) LIKE UPPER(?) OR UPPER(r.event) LIKE UPPER(?) OR UPPER(r.code) LIKE UPPER(?) OR UPPER(u.ign) LIKE UPPER(?))"
            )
            params.extend([pattern, pattern, pattern, pattern])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        return await self.fetch_all(
            f"""
            SELECT r.*, u.ign, u.discord_id, u.discord_tag
            FROM rewards r
            JOIN users u ON u.cid = r.cid
            {where}
            ORDER BY r.id DESC
            LIMIT ?
            """,
            tuple(params),
        )

    async def get_pending_rewards_for_cid(self, cid: str) -> list[dict[str, Any]]:
        return await self.fetch_all(
            """
            SELECT * FROM rewards
            WHERE cid = ? AND status = 'pending'
            ORDER BY event ASC, id ASC
            """,
            (cid,),
        )

    async def get_claimed_rewards_for_cid(
        self, cid: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        return await self.fetch_all(
            """
            SELECT * FROM rewards
            WHERE cid = ? AND status = 'claimed'
            ORDER BY COALESCE(claimed_at, sent_at, created_at) DESC, id DESC
            LIMIT ?
            """,
            (cid, limit),
        )

    async def mark_rewards_claimed(self, reward_ids: list[int], mark_sent: bool = True) -> None:
        if not reward_ids:
            return
        now = utc_now_iso()
        placeholders = ",".join("?" for _ in reward_ids)
        if mark_sent:
            await self.execute(
                f"""
                UPDATE rewards
                SET status = 'claimed', sent_at = ?, claimed_at = ?
                WHERE id IN ({placeholders}) AND status = 'pending'
                """,
                (now, now, *reward_ids),
            )
        else:
            await self.execute(
                f"""
                UPDATE rewards
                SET status = 'claimed', claimed_at = ?
                WHERE id IN ({placeholders}) AND status = 'pending'
                """,
                (now, *reward_ids),
            )

    async def delete_reward(self, reward_id: int) -> bool:
        existing = await self.fetch_one("SELECT id FROM rewards WHERE id = ?", (reward_id,))
        if existing is None:
            return False
        await self.execute("DELETE FROM rewards WHERE id = ?", (reward_id,))
        return True

    # ------------------------------------------------------------------
    # Redemptions (official portal submissions)
    # ------------------------------------------------------------------

    async def create_redemption(
        self,
        cid: str,
        server_id: str,
        code: str,
        status: str,
        portal_code: int | None,
        message: str,
        actor: str,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        redemption_id = await self.execute_returning_id(
            """
            INSERT INTO redemptions (cid, server_id, code, status, portal_code, message, actor, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (cid, server_id, code, status, portal_code, message, actor, now),
        )
        row = await self.fetch_one("SELECT * FROM redemptions WHERE id = ?", (redemption_id,))
        assert row is not None
        return row

    async def list_redemptions(
        self,
        cid: str | None = None,
        status: str | None = None,
        search: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if cid:
            clauses.append("r.cid = ?")
            params.append(cid)
        if status and status in {"ok", "skip", "captcha", "fail", "error"}:
            clauses.append("r.status = ?")
            params.append(status)
        if search.strip():
            pattern = f"%{search.strip()}%"
            clauses.append(
                "(UPPER(r.cid) LIKE UPPER(?) OR UPPER(r.code) LIKE UPPER(?) OR COALESCE(UPPER(u.ign), '') LIKE UPPER(?) OR COALESCE(UPPER(r.message), '') LIKE UPPER(?))"
            )
            params.extend([pattern, pattern, pattern, pattern])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        return await self.fetch_all(
            f"""
            SELECT r.*, u.ign
            FROM redemptions r
            LEFT JOIN users u ON u.cid = r.cid
            {where}
            ORDER BY r.id DESC
            LIMIT ?
            """,
            tuple(params),
        )

    # ------------------------------------------------------------------
    # Bulk user upload batches (undo support)
    # ------------------------------------------------------------------

    async def count_rewards_for_cid(self, cid: str) -> int:
        row = await self.fetch_one("SELECT COUNT(*) AS count FROM rewards WHERE cid = ?", (cid,))
        return int(row["count"]) if row else 0

    async def create_bulk_user_batch(
        self,
        actor: str,
        created_count: int,
        updated_count: int,
        total_count: int,
        changes_json: str,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        batch_id = await self.execute_returning_id(
            """
            INSERT INTO bulk_user_batches (actor, created_count, updated_count, total_count, changes_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (actor, created_count, updated_count, total_count, changes_json, now),
        )
        row = await self.fetch_one("SELECT * FROM bulk_user_batches WHERE id = ?", (batch_id,))
        assert row is not None
        return row

    async def get_bulk_user_batch(self, batch_id: int) -> dict[str, Any] | None:
        return await self.fetch_one("SELECT * FROM bulk_user_batches WHERE id = ?", (batch_id,))

    async def get_latest_undoable_bulk_user_batch(self) -> dict[str, Any] | None:
        return await self.fetch_one(
            """
            SELECT * FROM bulk_user_batches
            WHERE undone_at IS NULL
            ORDER BY id DESC
            LIMIT 1
            """
        )

    async def list_bulk_user_batches(self, limit: int = 10) -> list[dict[str, Any]]:
        return await self.fetch_all(
            """
            SELECT id, actor, created_count, updated_count, total_count, created_at, undone_at, undone_by
            FROM bulk_user_batches
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        )

    async def mark_bulk_user_batch_undone(self, batch_id: int, undone_by: str) -> bool:
        """Atomically mark a bulk user batch as undone so it cannot be undone twice."""
        now = utc_now_iso()
        query = """
            UPDATE bulk_user_batches
            SET undone_at = ?, undone_by = ?
            WHERE id = ? AND undone_at IS NULL
        """
        params: tuple[Any, ...] = (now, undone_by, batch_id)
        if self.is_postgres:
            assert self._pg_pool is not None
            async with self._pg_pool.acquire() as conn:
                status = await conn.execute(self._to_pg_query(query), *params)
                return status.endswith(" 1")
        else:
            assert self._sqlite_conn is not None
            cursor = await self._sqlite_conn.execute(query, params)
            await self._sqlite_conn.commit()
            return cursor.rowcount == 1

    async def get_stats(self) -> dict[str, Any]:
        total_users = await self.fetch_one("SELECT COUNT(*) AS count FROM users")
        linked_users = await self.fetch_one(
            "SELECT COUNT(*) AS count FROM users WHERE discord_id IS NOT NULL"
        )
        pending_rewards = await self.fetch_one(
            "SELECT COUNT(*) AS count FROM rewards WHERE status = 'pending'"
        )
        claimed_rewards = await self.fetch_one(
            "SELECT COUNT(*) AS count FROM rewards WHERE status = 'claimed'"
        )
        redeemed_rows = await self.fetch_one(
            "SELECT COUNT(*) AS count FROM redemptions WHERE status = 'ok'"
        )
        return {
            "total_users": int(total_users["count"]) if total_users else 0,
            "linked_users": int(linked_users["count"]) if linked_users else 0,
            "unlinked_users": (
                (int(total_users["count"]) if total_users else 0)
                - (int(linked_users["count"]) if linked_users else 0)
            ),
            "pending_rewards": int(pending_rewards["count"]) if pending_rewards else 0,
            "claimed_rewards": int(claimed_rewards["count"]) if claimed_rewards else 0,
            "redeemed_count": int(redeemed_rows["count"]) if redeemed_rows else 0,
            "database": self.backend_name,
        }
