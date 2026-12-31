from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from ..models import MediaBatch, SupportedMediaItem, ThreadPlan, TweetSegment, WarningItem

X_MAX_WEIGHTED_CHARS = 280
X_URL_WEIGHT = 23
X_MAX_PHOTOS_PER_TWEET = 4

_URL_CANDIDATE_RE = re.compile(
    r'https?://[^\s\u3000-\u303F\u4E00-\u9FFF\uFF00-\uFFEF<>"]+',
    re.IGNORECASE,
)
_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?]+$")
_SENTENCE_END_CHARS = set("。！？.!?；;")
_SOFT_BREAK_CHARS = set("，,、 \t")


@dataclass(frozen=True)
class UrlSpan:
    start: int
    end: int
    raw: str


@dataclass(frozen=True)
class _Token:
    kind: Literal["url", "char"]
    text: str
    weight: int


def extract_url_spans(text: str) -> list[UrlSpan]:
    """
    Extracts X-recognized URL spans, stopping before CJK / full-width punctuation
    (such as Chinese parentheses `（` `）`) and trimming unbalanced trailing parens/punctuation.
    """
    spans: list[UrlSpan] = []
    for match in _URL_CANDIDATE_RE.finditer(text):
        candidate = _TRAILING_PUNCT_RE.sub("", match.group(0))

        while candidate.endswith(")"):
            if candidate.count(")") > candidate.count("("):
                candidate = _TRAILING_PUNCT_RE.sub("", candidate[:-1])
            else:
                break

        while candidate.endswith("]"):
            if candidate.count("]") > candidate.count("["):
                candidate = _TRAILING_PUNCT_RE.sub("", candidate[:-1])
            else:
                break

        if len(candidate) > len("https://"):
            spans.append(
                UrlSpan(
                    start=match.start(),
                    end=match.start() + len(candidate),
                    raw=candidate,
                )
            )
    return spans


def code_point_weight(cp: int) -> int:
    """Returns X weighted character weight for a single Unicode code point (twitter-text v3)."""
    if (
        (0x0000 <= cp <= 0x10FF)
        or (0x2000 <= cp <= 0x200D)
        or (0x2010 <= cp <= 0x201F)
        or (0x2032 <= cp <= 0x2037)
    ):
        return 1
    return 2


def _tokenize_for_x(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    url_spans = extract_url_spans(text)
    cursor = 0

    def push_plain(segment: str) -> None:
        for ch in segment:
            tokens.append(_Token(kind="char", text=ch, weight=code_point_weight(ord(ch))))

    for span in url_spans:
        if span.start > cursor:
            push_plain(text[cursor : span.start])
        tokens.append(_Token(kind="url", text=span.raw, weight=X_URL_WEIGHT))
        cursor = span.end

    if cursor < len(text):
        push_plain(text[cursor:])

    return tokens


def count_x_weighted_length(text: str) -> int:
    return sum(t.weight for t in _tokenize_for_x(text))


def _find_best_split_index(tokens: list[_Token], start: int, max_end: int) -> int:
    min_preferred = start + int((max_end - start) * 0.35)

    # Priority 1: Paragraph break (\n\n)
    for i in range(max_end - 1, min_preferred - 1, -1):
        if (
            tokens[i].kind == "char"
            and tokens[i].text == "\n"
            and i > start
            and tokens[i - 1].kind == "char"
            and tokens[i - 1].text == "\n"
        ):
            return i + 1

    # Priority 2: Single newline (\n)
    for i in range(max_end - 1, min_preferred - 1, -1):
        if tokens[i].kind == "char" and tokens[i].text == "\n":
            return i + 1

    # Priority 3: Sentence-ending punctuation
    for i in range(max_end - 1, min_preferred - 1, -1):
        if tokens[i].kind == "char" and tokens[i].text in _SENTENCE_END_CHARS:
            return i + 1

    # Priority 4: Clause punctuation or space
    for i in range(max_end - 1, min_preferred - 1, -1):
        if tokens[i].kind == "char" and tokens[i].text in _SOFT_BREAK_CHARS:
            return i + 1

    return max_end


def split_text_for_x(text: str, max_weight: int) -> list[str]:
    """
    Splits text into X-compliant chunks where each chunk's weighted length <= max_weight.
    Never splits inside a URL; prefers paragraph, line, sentence, then space boundaries.
    """
    trimmed = text.strip()
    if not trimmed:
        return []
    if count_x_weighted_length(trimmed) <= max_weight:
        return [trimmed]

    tokens = _tokenize_for_x(trimmed)
    chunks: list[str] = []
    start = 0

    while start < len(tokens):
        while start < len(tokens) and tokens[start].kind == "char" and tokens[start].text.isspace():
            start += 1
        if start >= len(tokens):
            break

        weight = 0
        end = start
        while end < len(tokens) and weight + tokens[end].weight <= max_weight:
            weight += tokens[end].weight
            end += 1

        if end == start:
            end = start + 1

        if end < len(tokens):
            split_at = _find_best_split_index(tokens, start, end)
            if split_at > start:
                end = split_at

        piece = "".join(t.text for t in tokens[start:end]).strip()
        if piece:
            chunks.append(piece)
        start = end

    return chunks


def build_media_batches(media: list[SupportedMediaItem]) -> list[MediaBatch]:
    """
    Groups supported media into X-compliant batches preserving original order:
    - up to 4 photos per batch
    - 1 video per batch
    - 1 animation/GIF per batch
    """
    batches: list[MediaBatch] = []
    photo_buffer: list[SupportedMediaItem] = []

    def flush_photos() -> None:
        nonlocal photo_buffer
        if photo_buffer:
            batches.append(MediaBatch(kind="photos", items=photo_buffer))
            photo_buffer = []

    for item in media:
        if item.kind == "photo":
            photo_buffer.append(item)
            if len(photo_buffer) == X_MAX_PHOTOS_PER_TWEET:
                flush_photos()
        elif item.kind == "video":
            flush_photos()
            batches.append(MediaBatch(kind="video", items=[item]))
        else:
            flush_photos()
            batches.append(MediaBatch(kind="animation", items=[item]))

    flush_photos()
    return batches


def plan_x_thread(text: str, media: list[SupportedMediaItem]) -> ThreadPlan:
    """
    Plans one or more X posts for a standard (280 weighted chars) X account:
    - Single post: NO numbering suffix is added.
    - Multi-post thread (N >= 2): appends " (i/N)" to each post within the 280 budget.
    """
    cleaned_text = text.strip()
    media_batches = build_media_batches(media)
    warnings: list[WarningItem] = []

    if count_x_weighted_length(cleaned_text) <= X_MAX_WEIGHTED_CHARS and len(media_batches) <= 1:
        segment = TweetSegment(
            text=cleaned_text,
            media_batch=media_batches[0] if media_batches else None,
        )
        return ThreadPlan(segments=[segment], warnings=warnings)

    estimated_total = max(2, len(media_batches))
    text_chunks: list[str] = []

    for _ in range(6):
        max_suffix = f" ({estimated_total}/{estimated_total})"
        budget = X_MAX_WEIGHTED_CHARS - len(max_suffix)
        text_chunks = split_text_for_x(cleaned_text, budget) if cleaned_text else []
        actual_total = max(len(text_chunks), len(media_batches), 2)
        if actual_total == estimated_total:
            break
        estimated_total = actual_total

    total = max(len(text_chunks), len(media_batches), 2)
    segments: list[TweetSegment] = []

    for i in range(total):
        chunk_text = text_chunks[i] if i < len(text_chunks) else ""
        suffix = f"({i + 1}/{total})"
        final_text = f"{chunk_text} {suffix}" if chunk_text else suffix
        media_batch = media_batches[i] if i < len(media_batches) else None
        segments.append(TweetSegment(text=final_text, media_batch=media_batch))

    warnings.append(
        WarningItem(
            code="THREAD_SPLIT",
            message=f"内容超出单条上限，将自动拆分为 {total} 条 X 串推",
        )
    )

    return ThreadPlan(segments=segments, warnings=warnings)
