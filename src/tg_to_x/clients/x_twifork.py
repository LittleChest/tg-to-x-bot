from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from twikit import Client
from twikit.errors import NotFound, TweetNotAvailable

from ..models import MediaKind

logger = logging.getLogger(__name__)


class XAuthError(RuntimeError):
    """Raised when X cookies are missing, stale, or rejected."""


@dataclass(frozen=True)
class CreatedTweet:
    id: str
    username: str | None = None


class XPublisher(Protocol):
    @property
    def username(self) -> str | None: ...

    async def verify_session(self) -> str | None: ...

    async def upload_media(self, data: bytes, mime_type: str, kind: MediaKind) -> str: ...

    async def create_tweet(
        self,
        *,
        text: str = "",
        media_ids: list[str] | None = None,
        reply_to: str | None = None,
    ) -> CreatedTweet: ...

    async def delete_tweet(self, tweet_id: str, ignore_not_found: bool = True) -> None: ...


class TwiforkXClient:
    """
    X (Twitter) client powered by `twifork[impersonate]` (imported as `twikit`).
    Uses browser-exported cookies (`auth_token`, `ct0`) and browser TLS impersonation.
    """

    def __init__(
        self,
        *,
        language: str = "zh-CN",
        impersonate: str | None = "chrome124",
        proxy: str | None = None,
        twikit_client: Any | None = None,
    ) -> None:
        self._client = twikit_client or Client(
            language=language,
            proxy=proxy,
            impersonate=impersonate,
        )
        self._username: str | None = None
        self._lock = asyncio.Lock()

    @property
    def username(self) -> str | None:
        return self._username

    def load_auth(
        self,
        *,
        cookies_file: str | None = None,
        auth_token: str | None = None,
        ct0: str | None = None,
    ) -> None:
        loaded = False
        if cookies_file:
            path = Path(cookies_file)
            if path.exists():
                self._client.load_cookies(str(path))
                loaded = True
                logger.info("已从 %s 加载 X cookies", path)
            elif not auth_token:
                raise XAuthError(
                    f"未找到 X cookies 文件: {path}。请从浏览器导出 cookies.json 或设置 X_AUTH_TOKEN。"
                )

        if auth_token:
            cookie_dict: dict[str, str] = {"auth_token": auth_token}
            if ct0:
                cookie_dict["ct0"] = ct0
            self._client.set_cookies(cookie_dict, clear_cookies=not loaded)
            loaded = True
            logger.info("已从环境变量加载 X cookies")

        if not loaded:
            raise XAuthError("未配置 X cookies（请设置 X_COOKIES_FILE 或 X_AUTH_TOKEN）")

    async def verify_session(self) -> str | None:
        async with self._lock:
            logged_in = await self._client.is_logged_in()
            if not logged_in:
                raise XAuthError(
                    "X cookies 已失效或账号不可用，请重新从已登录浏览器导出 cookies（auth_token / ct0）。"
                )

            try:
                user = await self._client.user()
                if getattr(user, "screen_name", None):
                    self._username = str(user.screen_name)
            except Exception as exc:
                logger.warning("获取 X 用户名失败，将在发推时自动补全: %s", exc)

            return self._username

    async def upload_media(self, data: bytes, mime_type: str, kind: MediaKind) -> str:
        if kind == "photo":
            media_category = "tweet_image"
            wait_for_completion = False
        elif kind == "animation" and mime_type == "image/gif":
            media_category = "tweet_gif"
            wait_for_completion = True
        else:
            media_category = "tweet_video"
            wait_for_completion = True

        async with self._lock:
            media_id = await self._client.upload_media(
                data,
                wait_for_completion=wait_for_completion,
                media_type=mime_type,
                media_category=media_category,
            )
            return str(media_id)

    async def create_tweet(
        self,
        *,
        text: str = "",
        media_ids: list[str] | None = None,
        reply_to: str | None = None,
    ) -> CreatedTweet:
        async with self._lock:
            tweet = await self._client.create_tweet(
                text=text,
                media_ids=media_ids if media_ids else None,
                reply_to=reply_to,
            )
            tweet_user = getattr(tweet, "user", None)
            screen_name = getattr(tweet_user, "screen_name", None) if tweet_user else None
            if screen_name and not self._username:
                self._username = str(screen_name)
            return CreatedTweet(
                id=str(tweet.id),
                username=str(screen_name) if screen_name else self._username,
            )

    async def delete_tweet(self, tweet_id: str, ignore_not_found: bool = True) -> None:
        async with self._lock:
            try:
                await self._client.delete_tweet(tweet_id)
            except (NotFound, TweetNotAvailable):
                if ignore_not_found:
                    return
                raise
