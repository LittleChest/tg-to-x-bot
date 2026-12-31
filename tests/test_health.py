from __future__ import annotations

import httpx

from tg_to_x.health import start_health_server


async def test_health_server_always_returns_200():
    server = await start_health_server(host="127.0.0.1", port=0)
    port = server.sockets[0].getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient() as client:
            r1 = await client.get(f"{base_url}/")
            assert r1.status_code == 200
            assert r1.text == "ok"

            r2 = await client.get(f"{base_url}/healthz")
            assert r2.status_code == 200
            assert r2.text == "ok"

            r3 = await client.head(f"{base_url}/")
            assert r3.status_code == 200
            assert r3.content == b""

            r4 = await client.post(f"{base_url}/any-path", content=b"ping")
            assert r4.status_code == 200
            assert r4.text == "ok"
    finally:
        server.close()
        await server.wait_closed()
