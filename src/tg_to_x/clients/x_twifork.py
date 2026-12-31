from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from twikit import Client
from twikit.errors import (
    AccountLocked,
    AccountSuspended,
    ClientTransactionError,
    Forbidden,
    InvalidSession,
    NotFound,
    TweetNotAvailable,
    Unauthorized,
)

from ..models import MediaKind
from .twifork_patch import apply_twifork_importmap_patch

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


def _normalize_cookie_name(raw_name: str) -> str:
    name = raw_name.strip()
    lower = name.lower().replace("-", "_").replace(" ", "_")
    if lower == "auth_token":
        return "auth_token"
    if lower == "ct0":
        return "ct0"
    return name


def _parse_cookies_json(raw_data: Any) -> dict[str, str]:
    """
    Parses common browser cookie JSON formats into a normalized `{name: value}` dict:
    1. Flat object: `{"auth_token": "...", "ct0": "..."}`
    2. Browser extension list (Cookie-Editor / EditThisCookie): `[{"name": "...", "value": "..."}, ...]`
    3. Playwright storage_state wrapper: `{"cookies": [...]}`
    """
    if isinstance(raw_data, dict) and isinstance(raw_data.get("cookies"), list):
        raw_data = raw_data["cookies"]

    parsed: dict[str, str] = {}
    if isinstance(raw_data, list):
        for item in raw_data:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            value = item.get("value")
            if name is None or value is None:
                continue
            norm_name = _normalize_cookie_name(str(name))
            norm_val = str(value).strip()
            if norm_name and norm_val:
                parsed[norm_name] = norm_val
    elif isinstance(raw_data, dict):
        for key, value in raw_data.items():
            if value is None or isinstance(value, (dict, list)):
                continue
            norm_name = _normalize_cookie_name(str(key))
            norm_val = str(value).strip()
            if norm_name and norm_val:
                parsed[norm_name] = norm_val
    else:
        raise XAuthError(
            "cookies.json 格式无效：顶层必须是 JSON 对象或 Cookie 数组"
        )
    return parsed


def _summarize_response_error(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    headers = getattr(exc, "headers", None)
    cf_hints: list[str] = []
    if isinstance(headers, dict):
        for h_key in ("cf-mitigated", "cf-ray", "server"):
            for k, v in headers.items():
                if str(k).lower() == h_key:
                    cf_hints.append(f"{h_key}={v}")
                    break
    snippet = text[:350] + ("…" if len(text) > 350 else "")
    if cf_hints:
        return f"{snippet} ({', '.join(cf_hints)})"
    return snippet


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
        user_agent: str | None = None,
        proxy: str | None = None,
        twikit_client: Any | None = None,
    ) -> None:
        if twikit_client is None:
            apply_twifork_importmap_patch()
        self._client = twikit_client or Client(
            language=language,
            proxy=proxy,
            user_agent=user_agent,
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
        merged_cookies: dict[str, str] = {}

        if cookies_file:
            path = Path(cookies_file)
            if path.exists():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8-sig"))
                except json.JSONDecodeError as exc:
                    raise XAuthError(
                        f"解析 X cookies 文件 {path} 失败（不是合法 JSON）: {exc}"
                    ) from exc
                merged_cookies.update(_parse_cookies_json(raw))
                logger.info("已读取 X cookies 文件: %s", path)
            elif not auth_token:
                raise XAuthError(
                    f"未找到 X cookies 文件: {path}。请确认路径或设置 X_COOKIES_FILE / X_AUTH_TOKEN。"
                )

        if auth_token:
            merged_cookies["auth_token"] = auth_token.strip()
            if ct0:
                merged_cookies["ct0"] = ct0.strip()
            logger.info("已从环境变量加载 X cookies")

        if not merged_cookies:
            raise XAuthError("未配置 X cookies（请设置 X_COOKIES_FILE 或 X_AUTH_TOKEN）")

        if not merged_cookies.get("auth_token"):
            found_keys = sorted(merged_cookies.keys())
            raise XAuthError(
                f"X cookies 中缺少 auth_token 字段（当前检测到的键名: {found_keys}）。"
                '请确认为 {"auth_token": "...", "ct0": "..."} 或 Cookie-Editor 导出的 JSON 数组。'
            )

        self._client.set_cookies(merged_cookies, clear_cookies=True)
        logger.info(
            "X cookies 已载入 (keys=%s, auth_token_len=%d, ct0_len=%d)",
            sorted(merged_cookies.keys()),
            len(merged_cookies.get("auth_token", "")),
            len(merged_cookies.get("ct0", "")),
        )

    async def verify_session(self) -> str | None:
        """
        Verifies X cookies by calling `v11.settings()` directly so the exact root cause
        (expired cookie vs Cloudflare 403/IP block vs account lock vs handshake error)
        is surfaced instead of being hidden behind `is_logged_in() -> False`.
        """
        async with self._lock:
            try:
                response, http_res = await self._client.v11.settings()
            except AccountLocked as exc:
                raise XAuthError(
                    "X 账号触发安全验证/临时锁定（重定向到 /account/access），"
                    f"请先在浏览器登录 x.com 完成验证。详细错误: {_summarize_response_error(exc)}"
                ) from exc
            except AccountSuspended as exc:
                raise XAuthError(
                    f"X 账号已被暂停/封禁。详细错误: {_summarize_response_error(exc)}"
                ) from exc
            except InvalidSession as exc:
                raise XAuthError(
                    "X 拒绝了当前 Cookie（返回未登录页，auth_token/ct0 无效、已过期或已在浏览器退出登录）。"
                    f"详细错误: {_summarize_response_error(exc)}"
                ) from exc
            except ClientTransactionError as exc:
                raise XAuthError(
                    "x.com 握手失败（很可能是当前云服务器出口 IP 被 X/Cloudflare 拦截，"
                    "刷新 Cookie 无效，建议配置 X_PROXY 或更换出口 IP）。"
                    f"详细错误: {_summarize_response_error(exc)}"
                ) from exc
            except Forbidden as exc:
                raise XAuthError(
                    "X 接口返回 403 Forbidden（常见原因：服务器 IP 被 Cloudflare 拦截需配 X_PROXY、"
                    "ct0 与 auth_token 不匹配，或 X_IMPERSONATE 被风控）。"
                    f"详细错误: {_summarize_response_error(exc)}"
                ) from exc
            except Unauthorized as exc:
                raise XAuthError(
                    "X 接口返回 401 Unauthorized（auth_token 无效或已失效，请重新导出且不要点退出登录）。"
                    f"详细错误: {_summarize_response_error(exc)}"
                ) from exc

            if not isinstance(response, dict):
                status = getattr(http_res, "status_code", "?")
                preview = str(response)[:220].replace("\n", " ")
                raise XAuthError(
                    f"X 接口返回非 JSON 响应 (HTTP {status}，通常为 Cloudflare 质询/拦截页，"
                    f"建议配置 X_PROXY)。响应片段: {preview!r}"
                )

            screen_name = response.get("screen_name")
            if not screen_name:
                raise XAuthError(
                    f"X settings 响应中缺少 screen_name（Cookie 未处于有效登录态），返回键: {sorted(response.keys())}"
                )

            self._username = str(screen_name)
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
