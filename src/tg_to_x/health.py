from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)

_OK_BODY = b"ok"
_OK_HEADERS = (
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"Content-Length: 2\r\n"
    b"Connection: close\r\n"
    b"\r\n"
)
_OK_RESPONSE = _OK_HEADERS + _OK_BODY


async def _handle_health_connection(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    try:
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except asyncio.IncompleteReadError as exc:
            raw = exc.partial
        except (asyncio.LimitOverrunError, asyncio.TimeoutError):
            raw = b""

        first_line = raw.split(b"\r\n", 1)[0]
        is_head = first_line.upper().startswith(b"HEAD ")
        writer.write(_OK_HEADERS if is_head else _OK_RESPONSE)
        await writer.drain()
    except Exception:
        # Ignore abrupt peer disconnects from load balancer / probe checks
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def start_health_server(
    host: str = "0.0.0.0",
    port: int = 10000,
) -> asyncio.AbstractServer:
    """Starts a lightweight HTTP server that always responds with 200 OK."""
    server = await asyncio.start_server(_handle_health_connection, host=host, port=port)
    sockets = server.sockets or []
    bound = sockets[0].getsockname() if sockets else (host, port)
    logger.info("健康检查 HTTP 服务已启动: http://%s:%s", bound[0], bound[1])
    return server
