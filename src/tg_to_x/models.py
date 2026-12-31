from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

MediaKind = Literal["photo", "video", "animation"]

WarningCode = Literal[
    "MENTION_ESCAPED",
    "TEXT_LINK_EXPANDED",
    "BLOCKQUOTE_FORMATTED",
    "SPOILER_TEXT",
    "MEDIA_SPOILER",
    "CODE_BLOCK",
    "UNSUPPORTED_ATTACHMENT_IGNORED",
    "OVERSIZED_MEDIA_SKIPPED",
    "PHOTO_DOWNSCALED",
    "THREAD_SPLIT",
]

PostGroupStatus = Literal[
    "collecting",
    "pending_confirm",
    "forwarding",
    "forwarded",
    "resyncing",
    "skipped",
]


@dataclass(frozen=True)
class WarningItem:
    code: WarningCode
    message: str


@dataclass(frozen=True)
class SupportedMediaItem:
    kind: MediaKind
    file_id: str
    file_unique_id: str
    mime_type: str
    source_channel_message_id: int
    file_size: int | None = None
    file_name: str | None = None
    has_media_spoiler: bool = False


@dataclass(frozen=True)
class MediaBatch:
    kind: Literal["photos", "video", "animation"]
    items: list[SupportedMediaItem]


@dataclass(frozen=True)
class TweetSegment:
    text: str
    media_batch: MediaBatch | None = None


@dataclass(frozen=True)
class ThreadPlan:
    segments: list[TweetSegment]
    warnings: list[WarningItem] = field(default_factory=list)


@dataclass(frozen=True)
class EvaluatedPostGroup:
    skip: bool
    caption_message_id: int
    raw_text: str
    raw_entities: list[dict[str, Any]]
    transformed_text: str
    media: list[SupportedMediaItem]
    plan: ThreadPlan
    warnings: list[WarningItem]
    skip_reason: str | None = None
    reply_to_channel_message_id: int | None = None
