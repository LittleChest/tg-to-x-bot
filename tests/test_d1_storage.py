from __future__ import annotations

import httpx
import pytest

from tg_to_x.storage import CloudflareD1Error, CloudflareD1Storage
from d1_mock import FakeD1Server


async def test_d1_storage_schema_crud_and_offset():
    server = FakeD1Server()
    storage, http = server.make_storage()
    try:
        await storage.init_schema()
        # All 6 DDL statements must omit the `params` key
        assert len(server.requests) == 6
        assert all("params" not in req for req in server.requests)

        assert await storage.get_last_update_id() is None
        await storage.set_last_update_id(105, 1_700_000_000_000)
        assert await storage.get_last_update_id() == 105

        # Overwrite KV & check boolean/null param normalization
        await storage.set_kv("flag", {"enabled": True}, 1_700_000_001_000)
        assert await storage.get_kv("flag") == {"enabled": True}

        changes = await storage.execute(
            "INSERT INTO pending_discussion_links (channel_msg_id, discussion_msg_id, created_at) VALUES (?, ?, ?)",
            (10, 200, 12345),
        )
        assert changes == 1

        row = await storage.query_one(
            "SELECT * FROM pending_discussion_links WHERE channel_msg_id = ?",
            (10,),
        )
        assert row is not None and row["discussion_msg_id"] == 200
    finally:
        await http.aclose()
        server.close()


async def test_d1_storage_retries_on_429_and_raises_on_api_error():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"success": False})
        if attempts == 2:
            return httpx.Response(
                200,
                json={"success": True, "errors": [], "result": [{"success": True, "results": [{"ok": 1}], "meta": {"changes": 0}}]},
            )
        return httpx.Response(
            403,
            json={"success": False, "errors": [{"code": 10000, "message": "Forbidden"}], "result": None},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        storage = CloudflareD1Storage(
            account_id="acc",
            database_id="db",
            api_token="tok",
            http_client=http,
            max_retries=2,
        )
        row = await storage.query_one("SELECT 1 AS ok")
        assert row == {"ok": 1}
        assert attempts == 2

        with pytest.raises(CloudflareD1Error, match="10000"):
            await storage.query_one("SELECT 1")
