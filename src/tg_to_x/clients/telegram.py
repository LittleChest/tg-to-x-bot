from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from ..core.filter import TG_BOT_API_MAX_FILE_BYTES


class TelegramApiError(Exception):
    def __init__(
        self,
        method: str,
        error_code: int,
        description: str,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(f"Telegram API {method} failed ({error_code}): {description}")
        self.method = method
        self.error_code = error_code
        self.description = description
        self.retry_after = retry_after

    @property
    def is_message_not_modified(self) -> bool:
        return "message is not modified" in self.description.lower()

    @property
    def is_message_too_long(self) -> bool:
        d = self.description.lower()
        return (
            "message is too long" in d
            or "message_caption_too_long" in d
            or "caption is too long" in d
        )

    @property
    def is_message_to_delete_not_found(self) -> bool:
        d = self.description.lower()
        return "message to delete not found" in d or "message_id_invalid" in d


@dataclass(frozen=True)
class DownloadedTelegramFile:
    data: bytes
    mime_type: str
    file_path: str


def _infer_mime_type_from_path(file_path: str, fallback: str) -> str:
    lower = file_path.lower()
    if lower.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith(".webp"):
        return "image/webp"
    if lower.endswith(".gif"):
        return "image/gif"
    if lower.endswith((".mp4", ".m4v")):
        return "video/mp4"
    if lower.endswith(".mov"):
        return "video/quicktime"
    return fallback


class TelegramClient:
    """Async Telegram Bot API 10.5 client with getUpdates long-polling support."""

    def __init__(
        self,
        bot_token: str,
        proxy: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._bot_token = bot_token
        self._api_base = f"https://api.telegram.org/bot{bot_token}"
        self._file_base = f"https://api.telegram.org/file/bot{bot_token}"
        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(
            proxy=proxy,
            timeout=httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0),
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    async def _call_api(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        read_timeout: float | None = None,
    ) -> Any:
        timeout = (
            httpx.Timeout(connect=15.0, read=read_timeout, write=30.0, pool=15.0)
            if read_timeout is not None
            else None
        )
        res = await self._http.post(
            f"{self._api_base}/{method}",
            json=payload or {},
            timeout=timeout,
        )

        try:
            data = res.json()
        except Exception as exc:
            raise TelegramApiError(
                method,
                res.status_code,
                f"Invalid JSON response (HTTP {res.status_code})",
            ) from exc

        if not res.is_success or not isinstance(data, dict) or not data.get("ok"):
            params = data.get("parameters") if isinstance(data, dict) else None
            retry_after = params.get("retry_after") if isinstance(params, dict) else None
            raise TelegramApiError(
                method,
                int(data.get("error_code") or res.status_code) if isinstance(data, dict) else res.status_code,
                str(data.get("description") or res.reason_phrase) if isinstance(data, dict) else res.reason_phrase,
                int(retry_after) if retry_after is not None else None,
            )

        return data.get("result")

    async def get_me(self) -> dict[str, Any]:
        return await self._call_api("getMe")

    async def delete_webhook(self, drop_pending_updates: bool = False) -> bool:
        return bool(
            await self._call_api(
                "deleteWebhook",
                {"drop_pending_updates": drop_pending_updates},
            )
        )

    async def get_updates(
        self,
        offset: int | None = None,
        timeout: int = 30,
        limit: int = 100,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        body: dict[str, Any] = {
            "timeout": timeout,
            "limit": limit,
        }
        if offset is not None:
            body["offset"] = offset
        if allowed_updates is not None:
            body["allowed_updates"] = allowed_updates
        result = await self._call_api("getUpdates", body, read_timeout=float(timeout) + 20.0)
        return list(result or [])

    async def send_message(
        self,
        *,
        chat_id: int | str,
        text: str,
        entities: list[dict[str, Any]] | None = None,
        reply_parameters: dict[str, Any] | None = None,
        reply_markup: dict[str, Any] | None = None,
        link_preview_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
        }
        if entities:
            body["entities"] = entities
        if reply_parameters is not None:
            body["reply_parameters"] = reply_parameters
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        if link_preview_options is not None:
            body["link_preview_options"] = link_preview_options
        return await self._call_api("sendMessage", body)

    async def edit_message_text(
        self,
        *,
        chat_id: int | str,
        message_id: int,
        text: str,
        entities: list[dict[str, Any]] | None = None,
        link_preview_options: dict[str, Any] | None = None,
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        if entities is not None:
            body["entities"] = entities
        if link_preview_options is not None:
            body["link_preview_options"] = link_preview_options
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        return await self._call_api("editMessageText", body)

    async def edit_message_caption(
        self,
        *,
        chat_id: int | str,
        message_id: int,
        caption: str,
        caption_entities: list[dict[str, Any]] | None = None,
        show_caption_above_media: bool | None = None,
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "caption": caption,
        }
        if caption_entities is not None:
            body["caption_entities"] = caption_entities
        if show_caption_above_media is not None:
            body["show_caption_above_media"] = show_caption_above_media
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        return await self._call_api("editMessageCaption", body)

    async def delete_message(self, chat_id: int | str, message_id: int) -> bool:
        return bool(
            await self._call_api(
                "deleteMessage",
                {"chat_id": chat_id, "message_id": message_id},
            )
        )

    async def answer_callback_query(
        self,
        *,
        callback_query_id: str,
        text: str | None = None,
        show_alert: bool | None = None,
    ) -> bool:
        body: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text is not None:
            body["text"] = text
        if show_alert is not None:
            body["show_alert"] = show_alert
        return bool(await self._call_api("answerCallbackQuery", body))

    async def get_chat_member(self, chat_id: int | str, user_id: int) -> dict[str, Any]:
        return await self._call_api(
            "getChatMember",
            {"chat_id": chat_id, "user_id": user_id},
        )

    async def is_admin_in_channel_or_group(
        self,
        channel_id: int,
        discussion_group_id: int,
        user_id: int,
    ) -> bool:
        admin_statuses = {"creator", "administrator"}
        for chat_id in (channel_id, discussion_group_id):
            try:
                member = await self.get_chat_member(chat_id, user_id)
                if member.get("status") in admin_statuses:
                    return True
            except Exception:
                continue
        return False

    async def get_file(self, file_id: str) -> dict[str, Any]:
        return await self._call_api("getFile", {"file_id": file_id})

    async def download_file_bytes(
        self,
        file_id: str,
        fallback_mime_type: str,
        max_bytes: int = TG_BOT_API_MAX_FILE_BYTES,
    ) -> DownloadedTelegramFile:
        file_info = await self.get_file(file_id)
        file_path = file_info.get("file_path")
        if not file_path:
            raise TelegramApiError("getFile", 400, "Missing file_path in getFile result")

        file_size = file_info.get("file_size")
        if file_size is not None and int(file_size) > max_bytes:
            raise TelegramApiError(
                "getFile",
                413,
                f"File exceeds {max_bytes // (1024 * 1024)}MB limit",
            )

        res = await self._http.get(
            f"{self._file_base}/{file_path}",
            timeout=httpx.Timeout(connect=15.0, read=120.0, write=30.0, pool=15.0),
        )
        if not res.is_success:
            raise TelegramApiError(
                "downloadFile",
                res.status_code,
                f"Failed to download Telegram file (HTTP {res.status_code})",
            )

        content_length = res.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > max_bytes:
            raise TelegramApiError(
                "downloadFile",
                413,
                f"File exceeds {max_bytes // (1024 * 1024)}MB limit",
            )

        raw_bytes = res.content
        if len(raw_bytes) > max_bytes:
            raise TelegramApiError(
                "downloadFile",
                413,
                f"File exceeds {max_bytes // (1024 * 1024)}MB limit",
            )

        mime_type = _infer_mime_type_from_path(str(file_path), fallback_mime_type)
        return DownloadedTelegramFile(
            data=raw_bytes,
            mime_type=mime_type,
            file_path=str(file_path),
        )
