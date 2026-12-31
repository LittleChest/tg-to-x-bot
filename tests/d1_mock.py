from __future__ import annotations

import json
import sqlite3
from typing import Any

import httpx

from tg_to_x.storage import CloudflareD1Storage


class FakeD1Server:
    """
    In-memory emulator for Cloudflare D1 REST API:
    POST /client/v4/accounts/{account_id}/d1/database/{database_id}/query
    """

    def __init__(
        self,
        *,
        account_id: str = "acc_test_123",
        database_id: str = "db_test_456",
        api_token: str = "cf_secret_token",
    ) -> None:
        self.account_id = account_id
        self.database_id = database_id
        self.api_token = api_token
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.requests: list[dict[str, Any]] = []

    def close(self) -> None:
        self.conn.close()

    def handler(self, request: httpx.Request) -> httpx.Response:
        expected_path = (
            f"/client/v4/accounts/{self.account_id}/d1/database/{self.database_id}/query"
        )
        if request.url.path != expected_path:
            return httpx.Response(
                404,
                json={"success": False, "errors": [{"code": 7003, "message": "No route"}], "result": None},
            )
        if request.headers.get("authorization") != f"Bearer {self.api_token}":
            return httpx.Response(
                401,
                json={"success": False, "errors": [{"code": 10000, "message": "Authentication error"}], "result": None},
            )

        body = json.loads(request.content.decode("utf-8"))
        self.requests.append(body)

        # Mirror Cloudflare D1 REST API quirk: reject empty params array
        if "params" in body and len(body["params"]) == 0:
            return httpx.Response(
                400,
                json={"success": False, "errors": [{"code": 7500, "message": "Empty params array"}], "result": None},
            )

        sql = body["sql"]
        params = body.get("params") or []
        try:
            cur = self.conn.execute(sql, params)
            rows = [dict(r) for r in cur.fetchall()] if cur.description else []
            changes = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
            self.conn.commit()
        except sqlite3.Error as exc:
            return httpx.Response(
                400,
                json={"success": False, "errors": [{"code": 7500, "message": str(exc)}], "result": None},
            )

        return httpx.Response(
            200,
            json={
                "success": True,
                "errors": [],
                "messages": [],
                "result": [
                    {
                        "success": True,
                        "results": rows,
                        "meta": {"changes": changes, "changed_db": changes > 0},
                    }
                ],
            },
        )

    def make_storage(self) -> tuple[CloudflareD1Storage, httpx.AsyncClient]:
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        storage = CloudflareD1Storage(
            account_id=self.account_id,
            database_id=self.database_id,
            api_token=self.api_token,
            http_client=http_client,
        )
        return storage, http_client
