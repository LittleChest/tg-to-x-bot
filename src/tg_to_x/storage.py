from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Sequence

import httpx

logger = logging.getLogger(__name__)

CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4"

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS kv_store (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at INTEGER NOT NULL
    )
    """,
    """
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
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS channel_items (
        channel_msg_id INTEGER PRIMARY KEY,
        group_key TEXT NOT NULL,
        discussion_msg_id INTEGER,
        is_skipped INTEGER NOT NULL DEFAULT 0,
        skip_reason TEXT,
        message_json TEXT NOT NULL,
        updated_at INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_discussion_links (
        channel_msg_id INTEGER PRIMARY KEY,
        discussion_msg_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_channel_items_group
    ON channel_items(group_key)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_post_groups_status
    ON post_groups(status, ready_at)
    """,
)


class CloudflareD1Error(RuntimeError):
    """Raised when a Cloudflare D1 REST API query fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.errors = errors or []


def _normalize_param(value: Any) -> Any:
    if isinstance(value, bool):
        return 1 if value else 0
    return value


class CloudflareD1Storage:
    """
    Async persistence backend powered by Cloudflare D1 REST API:
    POST /client/v4/accounts/{account_id}/d1/database/{database_id}/query
    """

    def __init__(
        self,
        *,
        account_id: str,
        database_id: str,
        api_token: str,
        proxy: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        max_retries: int = 3,
    ) -> None:
        self._account_id = account_id.strip()
        self._database_id = database_id.strip()
        self._api_token = api_token.strip()
        self._query_url = (
            f"{CLOUDFLARE_API_BASE}/accounts/{self._account_id}"
            f"/d1/database/{self._database_id}/query"
        )
        self._max_retries = max(0, max_retries)
        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(
            proxy=proxy,
            timeout=httpx.Timeout(connect=15.0, read=30.0, write=30.0, pool=15.0),
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    async def _run_query(
        self,
        sql: str,
        params: Sequence[Any] = (),
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"sql": sql.strip()}
        if params:
            # Omit `params` when empty to avoid D1 REST API multi-statement / empty-params quirks
            payload["params"] = [_normalize_param(v) for v in params]

        headers = {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
        }

        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                res = await self._http.post(
                    self._query_url,
                    headers=headers,
                    json=payload,
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    delay = min(1.0 * (2**attempt), 8.0)
                    logger.warning("Cloudflare D1 网络请求失败 (%s)，%.1f 秒后重试", exc, delay)
                    await asyncio.sleep(delay)
                    continue
                raise CloudflareD1Error(f"Cloudflare D1 网络请求失败: {exc}") from exc

            if res.status_code in (429, 500, 502, 503, 504) and attempt < self._max_retries:
                retry_after = res.headers.get("retry-after")
                try:
                    delay = float(retry_after) if retry_after else min(1.0 * (2**attempt), 8.0)
                except ValueError:
                    delay = min(1.0 * (2**attempt), 8.0)
                logger.warning(
                    "Cloudflare D1 返回 HTTP %d，%.1f 秒后重试", res.status_code, delay
                )
                await asyncio.sleep(delay)
                continue

            try:
                body = res.json()
            except Exception as exc:
                raise CloudflareD1Error(
                    f"Cloudflare D1 返回了非 JSON 响应 (HTTP {res.status_code})",
                    status_code=res.status_code,
                ) from exc

            if not res.is_success or not isinstance(body, dict) or not body.get("success"):
                errors = body.get("errors") if isinstance(body, dict) else None
                err_desc = _format_cf_errors(errors) or res.reason_phrase
                raise CloudflareD1Error(
                    f"Cloudflare D1 查询失败 (HTTP {res.status_code}): {err_desc}",
                    status_code=res.status_code,
                    errors=errors if isinstance(errors, list) else [],
                )

            result_list = body.get("result")
            if not isinstance(result_list, list) or not result_list:
                return {"results": [], "meta": {"changes": 0}, "success": True}

            first = result_list[0]
            if not isinstance(first, dict) or first.get("success") is False:
                raise CloudflareD1Error(
                    f"Cloudflare D1 SQL 执行失败: {first}",
                    status_code=res.status_code,
                )
            return first

        raise CloudflareD1Error(f"Cloudflare D1 查询重试耗尽: {last_exc}")

    async def init_schema(self) -> None:
        """Creates required tables and indexes in Cloudflare D1 if they do not exist."""
        for stmt in _SCHEMA_STATEMENTS:
            await self._run_query(stmt)

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Executes a write SQL statement and returns the number of affected rows."""
        entry = await self._run_query(sql, params)
        meta = entry.get("meta")
        if isinstance(meta, dict) and meta.get("changes") is not None:
            return int(meta["changes"])
        return 0

    async def query_all(
        self,
        sql: str,
        params: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        """Executes a SELECT query and returns all rows as dictionaries."""
        entry = await self._run_query(sql, params)
        rows = entry.get("results")
        if not isinstance(rows, list):
            return []
        return [dict(r) for r in rows if isinstance(r, dict)]

    async def query_one(
        self,
        sql: str,
        params: Sequence[Any] = (),
    ) -> dict[str, Any] | None:
        """Executes a SELECT query and returns the first row or None."""
        rows = await self.query_all(sql, params)
        return rows[0] if rows else None

    async def get_kv(self, key: str) -> Any | None:
        row = await self.query_one("SELECT value FROM kv_store WHERE key = ?", (key,))
        if row is None:
            return None
        try:
            return json.loads(str(row["value"]))
        except json.JSONDecodeError:
            return None

    async def set_kv(self, key: str, value: Any, now_ms: int) -> None:
        await self.execute(
            """
            INSERT INTO kv_store (key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, json.dumps(value, ensure_ascii=False), now_ms),
        )

    async def get_last_update_id(self) -> int | None:
        val = await self.get_kv("telegram_last_update_id")
        return int(val) if isinstance(val, int) else None

    async def set_last_update_id(self, update_id: int, now_ms: int) -> None:
        await self.set_kv("telegram_last_update_id", int(update_id), now_ms)


def _format_cf_errors(errors: Any) -> str:
    if not isinstance(errors, list) or not errors:
        return ""
    parts: list[str] = []
    for err in errors:
        if isinstance(err, dict):
            code = err.get("code")
            msg = err.get("message") or str(err)
            parts.append(f"[{code}] {msg}" if code is not None else str(msg))
        else:
            parts.append(str(err))
    return "; ".join(parts)


# Alias kept for clear readability across modules
BotStorage = CloudflareD1Storage
