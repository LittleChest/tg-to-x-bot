from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from twikit.errors import NotFound

from tg_to_x.clients.telegram import TelegramClient
from tg_to_x.clients.x_twifork import TwiforkXClient, XAuthError


class _FakeTwikitClient:
    def __init__(self, logged_in: bool = True) -> None:
        self.logged_in = logged_in
        self.loaded_cookies_path: str | None = None
        self.set_cookies_calls: list[tuple[dict, bool]] = []
        self.upload_calls: list[dict] = []
        self.create_calls: list[dict] = []
        self.deleted_ids: list[str] = []
        self.raise_not_found_on_delete = False

    def load_cookies(self, path: str) -> None:
        self.loaded_cookies_path = path

    def set_cookies(self, cookies: dict, clear_cookies: bool = False) -> None:
        self.set_cookies_calls.append((cookies, clear_cookies))

    async def is_logged_in(self) -> bool:
        return self.logged_in

    async def user(self):
        return SimpleNamespace(screen_name="demo_x_account")

    async def upload_media(self, source, **kwargs):
        self.upload_calls.append({"source": source, **kwargs})
        return 998877

    async def create_tweet(self, **kwargs):
        self.create_calls.append(kwargs)
        return SimpleNamespace(
            id="1899999999",
            user=SimpleNamespace(screen_name="demo_x_account"),
        )

    async def delete_tweet(self, tweet_id: str):
        if self.raise_not_found_on_delete:
            raise NotFound("not found")
        self.deleted_ids.append(tweet_id)


async def test_twifork_client_auth_upload_create_delete(tmp_path: Path):
    cookies_file = tmp_path / "cookies.json"
    cookies_file.write_text(json.dumps({"auth_token": "tok", "ct0": "csrf"}), encoding="utf-8")

    fake = _FakeTwikitClient(logged_in=True)
    client = TwiforkXClient(twikit_client=fake)
    client.load_auth(cookies_file=str(cookies_file))
    assert fake.loaded_cookies_path == str(cookies_file)

    username = await client.verify_session()
    assert username == "demo_x_account"
    assert client.username == "demo_x_account"

    img_id = await client.upload_media(b"jpg-bytes", "image/jpeg", "photo")
    assert img_id == "998877"
    assert fake.upload_calls[-1]["media_category"] == "tweet_image"
    assert fake.upload_calls[-1]["wait_for_completion"] is False

    gif_id = await client.upload_media(b"gif-bytes", "image/gif", "animation")
    assert gif_id == "998877"
    assert fake.upload_calls[-1]["media_category"] == "tweet_gif"
    assert fake.upload_calls[-1]["wait_for_completion"] is True

    vid_id = await client.upload_media(b"mp4-bytes", "video/mp4", "video")
    assert vid_id == "998877"
    assert fake.upload_calls[-1]["media_category"] == "tweet_video"
    assert fake.upload_calls[-1]["wait_for_completion"] is True

    created = await client.create_tweet(text="hello", media_ids=[img_id], reply_to="123")
    assert created.id == "1899999999"
    assert created.username == "demo_x_account"

    fake.raise_not_found_on_delete = True
    await client.delete_tweet("1899999999", ignore_not_found=True)


async def test_twifork_client_stale_cookies_raises():
    fake = _FakeTwikitClient(logged_in=False)
    client = TwiforkXClient(twikit_client=fake)
    client.load_auth(auth_token="bad_token", ct0="bad_ct0")
    with pytest.raises(XAuthError):
        await client.verify_session()


async def test_telegram_client_get_updates_and_delete_webhook():
    requests_seen: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8"))
        requests_seen.append((method, payload))
        if method == "deleteWebhook":
            return httpx.Response(200, json={"ok": True, "result": True})
        if method == "getUpdates":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [{"update_id": 42, "channel_post": {"message_id": 1}}],
                },
            )
        return httpx.Response(404, json={"ok": False, "error_code": 404, "description": "unknown"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        tg = TelegramClient("test-token", http_client=http)
        assert await tg.delete_webhook(drop_pending_updates=False) is True
        updates = await tg.get_updates(offset=41, timeout=25, allowed_updates=["channel_post"])
        assert len(updates) == 1
        assert updates[0]["update_id"] == 42

    assert requests_seen[0] == ("deleteWebhook", {"drop_pending_updates": False})
    assert requests_seen[1][0] == "getUpdates"
    assert requests_seen[1][1]["offset"] == 41
    assert requests_seen[1][1]["timeout"] == 25
