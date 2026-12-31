from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..models import (
    EvaluatedPostGroup,
    SupportedMediaItem,
    ThreadPlan,
    WarningCode,
    WarningItem,
)
from .footer import strip_bot_footer
from .transformer import transform_telegram_text_for_x
from .utf16 import utf16_len
from .x_text import plan_x_thread

TG_BOT_API_MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MB Telegram getFile limit
X_IMAGE_MAX_BYTES = 5 * 1024 * 1024  # 5 MB X image upload limit


@dataclass(frozen=True)
class SkipDecision:
    skip: bool
    reason: str | None = None


def classify_channel_post(msg: dict[str, Any]) -> SkipDecision:
    """Determines if an incoming Telegram channel_post must be skipped outright."""
    if msg.get("forward_origin") is not None:
        return SkipDecision(skip=True, reason="forwarded_message")
    if msg.get("external_reply") is not None:
        return SkipDecision(skip=True, reason="external_reply")
    if msg.get("poll") is not None:
        return SkipDecision(skip=True, reason="poll")
    if msg.get("story") is not None:
        return SkipDecision(skip=True, reason="story")
    return SkipDecision(skip=False)


def _pick_best_photo(photos: list[dict[str, Any]]) -> tuple[dict[str, Any], bool] | None:
    if not photos:
        return None
    largest = photos[-1]
    largest_size = largest.get("file_size")
    if largest_size is None or int(largest_size) <= X_IMAGE_MAX_BYTES:
        return largest, False

    for candidate in reversed(photos[:-1]):
        cand_size = candidate.get("file_size")
        if cand_size is None or int(cand_size) <= X_IMAGE_MAX_BYTES:
            return candidate, True
    return None


def _add_warning_unique(
    warnings: list[WarningItem],
    seen: set[WarningCode],
    code: WarningCode,
    message: str,
) -> None:
    if code not in seen:
        seen.add(code)
        warnings.append(WarningItem(code=code, message=message))


def _detect_ignored_attachment_label(msg: dict[str, Any]) -> str | None:
    # CRITICAL: Check animation BEFORE document because Telegram sets `document` alongside `animation`.
    if msg.get("animation") or msg.get("photo") or msg.get("video"):
        return None
    if msg.get("document"):
        return "文档"
    if msg.get("audio"):
        return "音频"
    if msg.get("voice"):
        return "语音"
    if msg.get("sticker"):
        return "贴纸"
    if msg.get("video_note"):
        return "圆形视频"
    if msg.get("location") or msg.get("venue"):
        return "位置"
    if msg.get("contact"):
        return "名片"
    if msg.get("checklist"):
        return "清单"
    if msg.get("paid_media"):
        return "付费媒体"
    if msg.get("dice"):
        return "骰子/表情动画"
    if msg.get("game"):
        return "游戏"
    if msg.get("widget"):
        return "微件"
    if msg.get("invoice"):
        return "账单"
    return None


def evaluate_post_group(
    items: list[dict[str, Any]],
    channel_id: int,
    known_x_url: str | None = None,
) -> EvaluatedPostGroup:
    """
    Evaluates a single channel message or aggregated media group into a complete X thread plan,
    collecting all warnings and determining whether the group has any forwardable content.
    """
    sorted_items = sorted(items, key=lambda m: int(m["message_id"]))
    primary = sorted_items[0]
    primary_id = int(primary["message_id"])

    for item in sorted_items:
        decision = classify_channel_post(item)
        if decision.skip:
            return EvaluatedPostGroup(
                skip=True,
                skip_reason=decision.reason,
                caption_message_id=primary_id,
                raw_text="",
                raw_entities=[],
                transformed_text="",
                media=[],
                plan=ThreadPlan(segments=[], warnings=[]),
                warnings=[],
            )

    warnings: list[WarningItem] = []
    seen: set[WarningCode] = set()
    media: list[SupportedMediaItem] = []
    has_media_spoiler = False

    caption_message_id = primary_id
    text_parts: list[tuple[str, list[dict[str, Any]]]] = []

    for item in sorted_items:
        msg_id = int(item["message_id"])
        if item.get("has_media_spoiler"):
            has_media_spoiler = True

        raw_item_text = str(
            item.get("text") if item.get("text") is not None else (item.get("caption") or "")
        )
        raw_item_entities = list(
            item.get("entities")
            if item.get("entities") is not None
            else (item.get("caption_entities") or [])
        )
        if raw_item_text:
            if not text_parts:
                caption_message_id = msg_id
            stripped = strip_bot_footer(raw_item_text, raw_item_entities, known_x_url)
            if stripped.text:
                text_parts.append((stripped.text, stripped.entities))

        # Supported media extraction (animation MUST precede document!)
        animation = item.get("animation")
        video = item.get("video")
        photos = item.get("photo")

        if isinstance(animation, dict):
            size = animation.get("file_size")
            if size is not None and int(size) > TG_BOT_API_MAX_FILE_BYTES:
                _add_warning_unique(
                    warnings,
                    seen,
                    "OVERSIZED_MEDIA_SKIPPED",
                    "包含超过 20MB 的 GIF/动画（受 Telegram Bot API 下载上限限制将跳过该媒体）",
                )
            else:
                media.append(
                    SupportedMediaItem(
                        kind="animation",
                        file_id=str(animation["file_id"]),
                        file_unique_id=str(animation["file_unique_id"]),
                        mime_type=str(animation.get("mime_type") or "video/mp4"),
                        file_size=int(size) if size is not None else None,
                        file_name=animation.get("file_name"),
                        source_channel_message_id=msg_id,
                        has_media_spoiler=bool(item.get("has_media_spoiler")),
                    )
                )
        elif isinstance(video, dict):
            size = video.get("file_size")
            if size is not None and int(size) > TG_BOT_API_MAX_FILE_BYTES:
                _add_warning_unique(
                    warnings,
                    seen,
                    "OVERSIZED_MEDIA_SKIPPED",
                    "包含超过 20MB 的视频（受 Telegram Bot API 下载上限限制将跳过该视频）",
                )
            else:
                media.append(
                    SupportedMediaItem(
                        kind="video",
                        file_id=str(video["file_id"]),
                        file_unique_id=str(video["file_unique_id"]),
                        mime_type=str(video.get("mime_type") or "video/mp4"),
                        file_size=int(size) if size is not None else None,
                        file_name=video.get("file_name"),
                        source_channel_message_id=msg_id,
                        has_media_spoiler=bool(item.get("has_media_spoiler")),
                    )
                )
        elif isinstance(photos, list) and photos:
            picked = _pick_best_photo(photos)
            if picked is None:
                _add_warning_unique(
                    warnings,
                    seen,
                    "OVERSIZED_MEDIA_SKIPPED",
                    "包含超过 X 5MB 上限的图片，已跳过该图片",
                )
            else:
                photo, downscaled = picked
                if downscaled:
                    _add_warning_unique(
                        warnings,
                        seen,
                        "PHOTO_DOWNSCALED",
                        "部分原图超过 X 5MB 上限，已自动选用清晰度次高且 <=5MB 的版本",
                    )
                size = photo.get("file_size")
                media.append(
                    SupportedMediaItem(
                        kind="photo",
                        file_id=str(photo["file_id"]),
                        file_unique_id=str(photo["file_unique_id"]),
                        mime_type="image/jpeg",
                        file_size=int(size) if size is not None else None,
                        source_channel_message_id=msg_id,
                        has_media_spoiler=bool(item.get("has_media_spoiler")),
                    )
                )
        else:
            ignored_label = _detect_ignored_attachment_label(item)
            if ignored_label:
                _add_warning_unique(
                    warnings,
                    seen,
                    "UNSUPPORTED_ATTACHMENT_IGNORED",
                    f"包含未支持的附件类型（{ignored_label}），转发时将忽略附件仅转发支持的文本/媒体",
                )

    # Merge text parts using UTF-16 offsets for Telegram entities
    combined_raw_text = ""
    combined_raw_entities: list[dict[str, Any]] = []
    for idx, (part_text, part_entities) in enumerate(text_parts):
        if idx > 0:
            combined_raw_text += "\n\n"
        base_offset_u16 = utf16_len(combined_raw_text)
        combined_raw_text += part_text
        for entity in part_entities:
            shifted = dict(entity)
            shifted["offset"] = int(entity.get("offset", 0)) + base_offset_u16
            combined_raw_entities.append(shifted)

    transformed = transform_telegram_text_for_x(
        combined_raw_text,
        combined_raw_entities,
        has_media_spoiler,
    )
    for w in transformed.warnings:
        _add_warning_unique(warnings, seen, w.code, w.message)

    if not transformed.text.strip() and not media:
        return EvaluatedPostGroup(
            skip=True,
            skip_reason="no_supported_content",
            caption_message_id=caption_message_id,
            raw_text=combined_raw_text,
            raw_entities=combined_raw_entities,
            transformed_text="",
            media=[],
            plan=ThreadPlan(segments=[], warnings=[]),
            warnings=[],
        )

    plan = plan_x_thread(transformed.text, media)
    for w in plan.warnings:
        _add_warning_unique(warnings, seen, w.code, w.message)

    reply_to_channel_msg_id: int | None = None
    for item in sorted_items:
        reply_msg = item.get("reply_to_message")
        if (
            isinstance(reply_msg, dict)
            and isinstance(reply_msg.get("chat"), dict)
            and int(reply_msg["chat"]["id"]) == channel_id
        ):
            reply_to_channel_msg_id = int(reply_msg["message_id"])
            break

    return EvaluatedPostGroup(
        skip=False,
        caption_message_id=caption_message_id,
        raw_text=combined_raw_text,
        raw_entities=combined_raw_entities,
        transformed_text=transformed.text,
        media=media,
        plan=plan,
        warnings=warnings,
        reply_to_channel_message_id=reply_to_channel_msg_id,
    )
