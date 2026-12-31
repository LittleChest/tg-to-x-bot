from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class BotStorage:
    """SQLite persistence layer for post groups, albums, discussion links, and polling offset."""

    def __init__(self, db_path: str | Path = "data/bot.db") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            parent = Path(self._db_path).parent
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self._db_path)
        self.conn.row_factory = sqlite3.Row
        if self._db_path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv_store (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS post_groups (
                group_key TEXT PRIMARY KEY,
                primary_channel_msg_id INTEGER NOT NULL,
                caption_channel_msg_id INTEGER,
                primary_discussion_msg_id INTEGER,
                reply_to_channel_msg_id INTEGER,
                status TEXT NOT NULL,
                button_msg_id INTEGER,
                resync_button_msg_id INTEGER,
                x_post_ids_json TEXT,
                x_url TEXT,
                forwarded_content_hash TEXT,
                ready_at INTEGER,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS channel_items (
                channel_msg_id INTEGER PRIMARY KEY,
                group_key TEXT NOT NULL,
                discussion_msg_id INTEGER,
                is_skipped INTEGER NOT NULL DEFAULT 0,
                skip_reason TEXT,
                message_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pending_discussion_links (
                channel_msg_id INTEGER PRIMARY KEY,
                discussion_msg_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_channel_items_group
            ON channel_items(group_key);

            CREATE INDEX IF NOT EXISTS idx_post_groups_status
            ON post_groups(status, ready_at);
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        cur = self.conn.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        cur = self.conn.execute(sql, params)
        row = cur.fetchone()
        return dict(row) if row is not None else None

    def get_kv(self, key: str) -> Any | None:
        row = self.query_one("SELECT value FROM kv_store WHERE key = ?", (key,))
        if row is None:
            return None
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return None

    def set_kv(self, key: str, value: Any, now_ms: int) -> None:
        self.execute(
            """
            INSERT INTO kv_store (key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, ensure_ascii=False), now_ms),
        )

    def get_last_update_id(self) -> int | None:
        val = self.get_kv("telegram_last_update_id")
        return int(val) if isinstance(val, int) else None

    def set_last_update_id(self, update_id: int, now_ms: int) -> None:
        self.set_kv("telegram_last_update_id", int(update_id), now_ms)
