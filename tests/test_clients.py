from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from twikit.errors import ClientTransactionError, Forbidden, InvalidSession, NotFound

from tg_to_x.clients.telegram import TelegramClient
from tg_to_x.clients.x_twifork import TwiforkXClient, XAuthError


class _FakeV11:
    def __init__(self, settings_result=None, error: Exception | None = None) -> None:
        self.settings_result = settings_result
        self.error = error

    async def settings(self):
        if self.error is not None:
            raise self.error
        return self.settings_result, SimpleNamespace(status_code=200)


class _FakeTwikitClient:
    def __init__(self, settings_result=None, settings_error: Exception | None = None) -> None:
        self.v11 = _FakeV11(
            settings_result={"screen_name": "demo_x_account"}
            if settings_result is None
            else settings_result,
            error=settings_error,
        )
        self.set_cookies_calls: list[tuple[dict, bool]] = []
        self.upload_calls: list[dict] = []
        self.create_calls: list[dict] = []
        self.deleted_ids: list[str] = []
        self.raise_not_found_on_delete = False

    def set_cookies(self, cookies: dict, clear_cookies: bool = False) -> None:
        self.set_cookies_calls.append((cookies, clear_cookies))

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
    # Even if user accidentally writes "auth token" with a space, normalize gracefully
    cookies_file.write_text(
        json.dumps({"auth token": " tok_val ", "ct0": " csrf_val "}),
        encoding="utf-8",
    )

    fake = _FakeTwikitClient()
    client = TwiforkXClient(twikit_client=fake)
    client.load_auth(cookies_file=str(cookies_file))
    assert fake.set_cookies_calls[-1][0] == {"auth_token": "tok_val", "ct0": "csrf_val"}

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


async def test_twifork_client_cookie_formats_and_detailed_errors(tmp_path: Path):
    # Cookie-Editor / Playwright wrapped array format
    wrapped = tmp_path / "wrapped.json"
    wrapped.write_text(
        json.dumps({"cookies": [{"name": "auth_token", "value": "abc"}, {"name": "ct0", "value": "xyz"}]}),
        encoding="utf-8",
    )
    fake_ok = _FakeTwikitClient()
    c_ok = TwiforkXClient(twikit_client=fake_ok)
    c_ok.load_auth(cookies_file=str(wrapped))
    assert fake_ok.set_cookies_calls[-1][0] == {"auth_token": "abc", "ct0": "xyz"}

    # Missing auth_token caught immediately with helpful key list
    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps({"ct0": "only_ct0"}), encoding="utf-8")
    with pytest.raises(XAuthError, match="缺少 auth_token"):
        TwiforkXClient(twikit_client=_FakeTwikitClient()).load_auth(cookies_file=str(bad_file))

    # Distinct root cause errors surfaced from v11.settings()
    c_tx = TwiforkXClient(twikit_client=_FakeTwikitClient(settings_error=ClientTransactionError("HTTP 403 0 bytes")))
    c_tx.load_auth(auth_token="tok", ct0="ct0")
    with pytest.raises(XAuthError, match="握手失败"):
        await c_tx.verify_session()

    c_403 = TwiforkXClient(twikit_client=_FakeTwikitClient(settings_error=Forbidden("cf blocked")))
    c_403.load_auth(auth_token="tok", ct0="ct0")
    with pytest.raises(XAuthError, match="403 Forbidden"):
        await c_403.verify_session()

    c_inv = TwiforkXClient(twikit_client=_FakeTwikitClient(settings_error=InvalidSession("logged-out shell")))
    c_inv.load_auth(auth_token="tok", ct0="ct0")
    with pytest.raises(XAuthError, match="未登录页"):
        await c_inv.verify_session()

    c_html = TwiforkXClient(twikit_client=_FakeTwikitClient(settings_result="<html>Just a moment...</html>"))
    c_html.load_auth(auth_token="tok", ct0="ct0")
    with pytest.raises(XAuthError, match="非 JSON 响应"):
        await c_html.verify_session()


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
