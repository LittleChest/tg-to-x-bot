from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from .utf16 import build_utf16_index_maps, utf16_len, utf16_offset_to_py

FOOTER_LABEL = "在 X 上查看"
FOOTER_LABEL_UTF16_LEN = utf16_len(FOOTER_LABEL)
TG_MAX_TEXT_LENGTH = 4096
TG_MAX_CAPTION_LENGTH = 1024

_X_STATUS_URL_RE = re.compile(r"^https://(x|twitter)\.com/[^/\s]+/status/\d+", re.IGNORECASE)
_TRAILING_WS_RE = re.compile(r"[\s\u200B]+$")


@dataclass(frozen=True)
class StrippedTextResult:
    text: str
    entities: list[dict[str, Any]]
    had_footer: bool
    found_x_url: str | None = None


@dataclass(frozen=True)
class ChannelFooterEditPlan:
    ok: bool
    method: Literal["editMessageText", "editMessageCaption"] | None = None
    chat_id: int | None = None
    message_id: int | None = None
    text: str | None = None
    entities: list[dict[str, Any]] | None = None
    link_preview_options: dict[str, Any] | None = None
    caption: str | None = None
    caption_entities: list[dict[str, Any]] | None = None
    show_caption_above_media: bool | None = None
    reason: Literal["EXCEEDS_LIMIT", "UNEDITABLE_MESSAGE"] | None = None
    max_length: int | None = None
    actual_length: int | None = None


def _clone_entities(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(e) for e in entities]


def strip_bot_footer(
    text: str,
    entities: list[dict[str, Any]] | None = None,
    known_x_url: str | None = None,
) -> StrippedTextResult:
    """
    Strips the bot-appended "\\n\\n[**在 X 上查看**](https://x.com/...)" footer if present
    at the end of a Telegram channel message text or caption, preserving UTF-16 entity offsets.
    """
    entity_list = entities or []
    if not text:
        return StrippedTextResult(
            text="",
            entities=_clone_entities(entity_list),
            had_footer=False,
        )

    trimmed_end = _TRAILING_WS_RE.sub("", text)
    if not trimmed_end.endswith(FOOTER_LABEL):
        return StrippedTextResult(
            text=text,
            entities=_clone_entities(entity_list),
            had_footer=False,
        )

    label_end_u16 = utf16_len(trimmed_end)
    label_start_u16 = label_end_u16 - FOOTER_LABEL_UTF16_LEN

    matching_link: dict[str, Any] | None = None
    for entity in entity_list:
        if entity.get("type") != "text_link" or not entity.get("url"):
            continue
        if (
            entity.get("offset") == label_start_u16
            and entity.get("length") == FOOTER_LABEL_UTF16_LEN
        ):
            url = str(entity["url"])
            if (known_x_url and url == known_x_url) or _X_STATUS_URL_RE.match(url):
                matching_link = entity
                break

    if matching_link is None:
        return StrippedTextResult(
            text=text,
            entities=_clone_entities(entity_list),
            had_footer=False,
        )

    py_to_u16, u16_to_py = build_utf16_index_maps(text)
    label_start_py = utf16_offset_to_py(text, label_start_u16, u16_to_py)

    cut_start_py = label_start_py
    if cut_start_py >= 2 and text[cut_start_py - 2 : cut_start_py] == "\n\n":
        cut_start_py -= 2
    elif cut_start_py >= 1 and text[cut_start_py - 1 : cut_start_py] == "\n":
        cut_start_py -= 1

    cut_start_u16 = py_to_u16[cut_start_py]
    cleaned_text = text[:cut_start_py]
    cleaned_entities: list[dict[str, Any]] = []

    for entity in entity_list:
        offset = int(entity.get("offset", 0))
        length = int(entity.get("length", 0))
        entity_end = offset + length
        if offset >= cut_start_u16:
            continue
        if offset == label_start_u16 and entity_end == label_end_u16:
            continue
        if entity_end > cut_start_u16:
            clamped_length = cut_start_u16 - offset
            if clamped_length > 0:
                updated = dict(entity)
                updated["length"] = clamped_length
                cleaned_entities.append(updated)
        else:
            cleaned_entities.append(dict(entity))

    return StrippedTextResult(
        text=cleaned_text,
        entities=cleaned_entities,
        had_footer=True,
        found_x_url=str(matching_link["url"]),
    )


def _find_first_original_url(text: str, entities: list[dict[str, Any]]) -> str | None:
    if not entities:
        return None
    _, u16_to_py = build_utf16_index_maps(text)
    for entity in sorted(entities, key=lambda e: int(e.get("offset", 0))):
        etype = entity.get("type")
        if etype == "text_link" and entity.get("url"):
            return str(entity["url"])
        if etype == "url":
            offset = int(entity.get("offset", 0))
            length = int(entity.get("length", 0))
            start_py = utf16_offset_to_py(text, offset, u16_to_py)
            end_py = utf16_offset_to_py(text, offset + length, u16_to_py)
            return text[start_py:end_py]
    return None


def build_channel_footer_edit(
    msg: dict[str, Any],
    x_url: str,
    known_old_x_url: str | None = None,
) -> ChannelFooterEditPlan:
    """
    Builds the lossless Telegram edit payload to append "\\n\\n[**在 X 上查看**](x_url)"
    to the original channel post, preserving all existing UTF-16 entities and link preview settings.
    """
    if msg.get("is_paid_post"):
        return ChannelFooterEditPlan(ok=False, reason="UNEDITABLE_MESSAGE")

    is_text_message = msg.get("text") is not None
    is_captionable_media = any(
        msg.get(k) is not None
        for k in ("photo", "video", "animation", "document", "audio", "voice", "live_photo")
    )

    if not is_text_message and not is_captionable_media:
        return ChannelFooterEditPlan(ok=False, reason="UNEDITABLE_MESSAGE")

    raw_text = str(msg.get("text") or "") if is_text_message else str(msg.get("caption") or "")
    raw_entities = (
        list(msg.get("entities") or [])
        if is_text_message
        else list(msg.get("caption_entities") or [])
    )

    stripped = strip_bot_footer(raw_text, raw_entities, known_old_x_url)
    separator = "\n\n" if len(stripped.text) > 0 else ""
    new_text = f"{stripped.text}{separator}{FOOTER_LABEL}"
    max_length = TG_MAX_TEXT_LENGTH if is_text_message else TG_MAX_CAPTION_LENGTH

    # Telegram enforces message/caption character limits on Unicode code points
    if len(new_text) > max_length:
        return ChannelFooterEditPlan(
            ok=False,
            reason="EXCEEDS_LIMIT",
            max_length=max_length,
            actual_length=len(new_text),
        )

    footer_offset_u16 = utf16_len(stripped.text) + utf16_len(separator)
    footer_entities: list[dict[str, Any]] = [
        *stripped.entities,
        {
            "type": "bold",
            "offset": footer_offset_u16,
            "length": FOOTER_LABEL_UTF16_LEN,
        },
        {
            "type": "text_link",
            "offset": footer_offset_u16,
            "length": FOOTER_LABEL_UTF16_LEN,
            "url": x_url,
        },
    ]

    chat_id = int(msg["chat"]["id"])
    message_id = int(msg["message_id"])

    if is_text_message:
        existing_lpo = msg.get("link_preview_options")
        if isinstance(existing_lpo, dict):
            link_preview_options = dict(existing_lpo)
        else:
            original_url = _find_first_original_url(stripped.text, stripped.entities)
            link_preview_options = (
                {"url": original_url} if original_url else {"is_disabled": True}
            )

        return ChannelFooterEditPlan(
            ok=True,
            method="editMessageText",
            chat_id=chat_id,
            message_id=message_id,
            text=new_text,
            entities=footer_entities,
            link_preview_options=link_preview_options,
        )

    return ChannelFooterEditPlan(
        ok=True,
        method="editMessageCaption",
        chat_id=chat_id,
        message_id=message_id,
        caption=new_text,
        caption_entities=footer_entities,
        show_caption_above_media=True if msg.get("show_caption_above_media") else None,
    )


def compute_normalized_content_hash(
    items: list[dict[str, Any]],
    known_x_url: str | None = None,
) -> str:
    """
    Computes a deterministic SHA-256 hash of a channel post / album's substantive content
    AFTER stripping the bot's own footer. Used as a self-edit guard and real-edit detector.
    """
    sorted_items = sorted(items, key=lambda m: int(m["message_id"]))
    canonical: list[dict[str, Any]] = []

    for msg in sorted_items:
        raw_text = str(msg.get("text") if msg.get("text") is not None else (msg.get("caption") or ""))
        raw_entities = list(
            msg.get("entities")
            if msg.get("entities") is not None
            else (msg.get("caption_entities") or [])
        )
        stripped = strip_bot_footer(raw_text, raw_entities, known_x_url)

        normalized_entities = sorted(
            [
                {
                    "type": e.get("type"),
                    "offset": int(e.get("offset", 0)),
                    "length": int(e.get("length", 0)),
                    "url": e.get("url"),
                    "language": e.get("language"),
                    "custom_emoji_id": e.get("custom_emoji_id"),
                }
                for e in stripped.entities
            ],
            key=lambda e: (e["offset"], e["length"], str(e["type"] or "")),
        )

        photos = msg.get("photo") or []
        photo_unique_id = photos[-1].get("file_unique_id") if photos else None
        video = msg.get("video")
        animation = msg.get("animation")
        document = msg.get("document")

        canonical.append(
            {
                "message_id": int(msg["message_id"]),
                "text": stripped.text,
                "entities": normalized_entities,
                "has_media_spoiler": bool(msg.get("has_media_spoiler")),
                "photo_unique_id": photo_unique_id,
                "video_unique_id": video.get("file_unique_id") if isinstance(video, dict) else None,
                "animation_unique_id": (
                    animation.get("file_unique_id") if isinstance(animation, dict) else None
                ),
                "document_unique_id": (
                    document.get("file_unique_id")
                    if (not animation and isinstance(document, dict))
                    else None
                ),
            }
        )

    payload = json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
