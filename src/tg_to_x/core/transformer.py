from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from ..models import ThreadPlan, WarningCode, WarningItem
from .utf16 import build_utf16_index_maps, utf16_offset_to_py

_PLAIN_URL_RE = re.compile(
    r'https?://[^\s\u3000-\u303F\u4E00-\u9FFF\uFF00-\uFFEF<>"]+',
    re.IGNORECASE,
)
_PLAIN_MENTION_RE = re.compile(r"(^|[^A-Za-z0-9_.\-/])@([A-Za-z0-9_]{1,32})\b")


@dataclass(frozen=True)
class TransformTextResult:
    text: str
    warnings: list[WarningItem]


def _add_warning_unique(
    warnings: list[WarningItem],
    seen: set[WarningCode],
    code: WarningCode,
    message: str,
) -> None:
    if code not in seen:
        seen.add(code)
        warnings.append(WarningItem(code=code, message=message))


def _escape_mentions_in_label(
    label: str,
    warnings: list[WarningItem],
    seen: set[WarningCode],
) -> str:
    def _repl(match: re.Match[str]) -> str:
        _add_warning_unique(
            warnings,
            seen,
            "MENTION_ESCAPED",
            "包含 @提及，已自动转为「@ 用户名」以避免在 X 误提及他人",
        )
        return f"{match.group(1)}@ {match.group(2)}"

    return _PLAIN_MENTION_RE.sub(_repl, label)


def _overlaps_any(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start < r_end and end > r_start for r_start, r_end in ranges)


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    sorted_ranges = sorted(ranges, key=lambda r: (r[0], r[1]))
    merged: list[tuple[int, int]] = [sorted_ranges[0]]
    for curr_start, curr_end in sorted_ranges[1:]:
        last_start, last_end = merged[-1]
        if curr_start <= last_end:
            merged[-1] = (last_start, max(last_end, curr_end))
        else:
            merged.append((curr_start, curr_end))
    return merged


def _find_last_non_ws(s: str) -> int:
    for i in range(len(s) - 1, -1, -1):
        if not s[i].isspace():
            return i
    return -1


def _find_first_non_ws(s: str) -> int:
    for i, ch in enumerate(s):
        if not ch.isspace():
            return i
    return -1


def _is_inside_any(idx: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start <= idx < end for start, end in ranges)


def transform_telegram_text_for_x(
    raw_text: str,
    entities: list[dict[str, Any]] | None = None,
    has_media_spoiler: bool = False,
) -> TransformTextResult:
    """
    Transforms Telegram text + UTF-16 entities into X-safe plain text:
    - text_link -> 文本（链接）
    - mention / plain @username -> @ 用户名
    - blockquote / expandable_blockquote -> forwarded directly with blank-line separation
      whenever adjacent to non-blockquote text
    - collects structured warnings for all transformed or degraded elements
    """
    warnings: list[WarningItem] = []
    seen: set[WarningCode] = set()

    if has_media_spoiler:
        _add_warning_unique(
            warnings,
            seen,
            "MEDIA_SPOILER",
            "包含媒体剧透遮罩（X 不支持剧透遮罩，媒体将直接可见）",
        )

    if not raw_text:
        return TransformTextResult(text="", warnings=warnings)

    _, u16_to_py = build_utf16_index_maps(raw_text)
    protected_ranges: list[tuple[int, int]] = []
    replacements: list[tuple[int, int, str]] = []
    blockquote_ranges: list[tuple[int, int]] = []

    for entity in entities or []:
        offset_u16 = int(entity.get("offset", 0))
        length_u16 = int(entity.get("length", 0))
        start = utf16_offset_to_py(raw_text, offset_u16, u16_to_py)
        end = utf16_offset_to_py(raw_text, offset_u16 + length_u16, u16_to_py)
        if end <= start:
            continue

        etype = entity.get("type")
        if etype == "text_link":
            url = entity.get("url")
            if not url:
                continue
            url_str = str(url)
            label = raw_text[start:end]
            escaped_label = _escape_mentions_in_label(label, warnings, seen)
            replacement = (
                escaped_label
                if escaped_label.strip() == url_str.strip()
                else f"{escaped_label}（{url_str}）"
            )
            replacements.append((start, end, replacement))
            protected_ranges.append((start, end))
            _add_warning_unique(
                warnings,
                seen,
                "TEXT_LINK_EXPANDED",
                "包含超链接，已转为「文本（链接）」格式",
            )
        elif etype == "mention":
            raw_mention = raw_text[start:end]
            if raw_mention.startswith("@") and len(raw_mention) > 1:
                replacements.append((start, end, f"@ {raw_mention[1:]}"))
                protected_ranges.append((start, end))
                _add_warning_unique(
                    warnings,
                    seen,
                    "MENTION_ESCAPED",
                    "包含 @提及，已自动转为「@ 用户名」以避免在 X 误提及他人",
                )
        elif etype in ("url", "email"):
            protected_ranges.append((start, end))
        elif etype in ("blockquote", "expandable_blockquote"):
            blockquote_ranges.append((start, end))
            _add_warning_unique(
                warnings,
                seen,
                "BLOCKQUOTE_FORMATTED",
                "包含引用块，将直接转发文本并在与非引用块文本之间换行分隔",
            )
        elif etype == "spoiler":
            _add_warning_unique(
                warnings,
                seen,
                "SPOILER_TEXT",
                "包含剧透隐藏文本（X 不支持剧透折叠，将直接明文显示）",
            )
        elif etype == "pre":
            _add_warning_unique(
                warnings,
                seen,
                "CODE_BLOCK",
                "包含代码块（X 不支持等宽代码块样式，将以纯文本显示）",
            )

    # Protect plain URLs from mention scanning
    for match in _PLAIN_URL_RE.finditer(raw_text):
        protected_ranges.append((match.start(), match.end()))

    # Fallback scan for plain @username outside protected ranges
    for match in _PLAIN_MENTION_RE.finditer(raw_text):
        prefix = match.group(1)
        username = match.group(2)
        mention_start = match.start() + len(prefix)
        mention_end = mention_start + 1 + len(username)
        if _overlaps_any(mention_start, mention_end, protected_ranges):
            continue
        replacements.append((mention_start, mention_end, f"@ {username}"))
        protected_ranges.append((mention_start, mention_end))
        _add_warning_unique(
            warnings,
            seen,
            "MENTION_ESCAPED",
            "包含 @提及，已自动转为「@ 用户名」以避免在 X 误提及他人",
        )

    # Ensure blank-line separation between blockquotes and adjacent non-blockquote text
    merged_blockquotes = _merge_ranges(blockquote_ranges)
    boundary_insertions: list[tuple[int, str]] = []

    for bq_start, bq_end in merged_blockquotes:
        if bq_start > 0:
            before = raw_text[:bq_start]
            prev_non_ws = _find_last_non_ws(before)
            if prev_non_ws != -1 and not _is_inside_any(prev_non_ws, merged_blockquotes):
                gap = raw_text[prev_non_ws + 1 : bq_start]
                nl_count = gap.count("\n")
                if nl_count == 0:
                    boundary_insertions.append((bq_start, "\n\n"))
                elif nl_count == 1:
                    boundary_insertions.append((bq_start, "\n"))

        if bq_end < len(raw_text):
            after = raw_text[bq_end:]
            next_rel = _find_first_non_ws(after)
            if next_rel != -1:
                next_abs = bq_end + next_rel
                if not _is_inside_any(next_abs, merged_blockquotes):
                    gap = raw_text[bq_end:next_abs]
                    nl_count = gap.count("\n")
                    if nl_count == 0:
                        boundary_insertions.append((bq_end, "\n\n"))
                    elif nl_count == 1:
                        boundary_insertions.append((bq_end, "\n"))

    # Combine operations: (pos, order_priority, kind, start, end, text)
    # Insertions (priority 0) appear before replacements (priority 1) at the same offset
    ops: list[tuple[int, int, str, int, int, str]] = []
    for start, end, repl_text in replacements:
        ops.append((start, 1, "replace", start, end, repl_text))
    for pos, ins_text in boundary_insertions:
        ops.append((pos, 0, "insert", pos, pos, ins_text))

    ops.sort(key=lambda op: (op[0], op[1]))

    parts: list[str] = []
    cursor = 0
    for _, _, kind, start, end, text_chunk in ops:
        if kind == "insert":
            if start < cursor:
                continue
            parts.append(raw_text[cursor:start])
            parts.append(text_chunk)
            cursor = start
        else:
            if start < cursor:
                continue
            parts.append(raw_text[cursor:start])
            parts.append(text_chunk)
            cursor = end

    parts.append(raw_text[cursor:])
    return TransformTextResult(text="".join(parts), warnings=warnings)


def format_confirmation_message(
    warnings: list[WarningItem],
    plan: ThreadPlan,
    mode: Literal["forward", "resync"],
) -> str:
    """
    Formats the discussion-group reply text accompanying the single confirmation button.
    Warnings appear ONLY in this message text (button label stays fixed).
    """
    lines: list[str] = []
    if mode == "resync":
        lines.append("检测到原频道消息已编辑，点击下方按钮同步更新到 X（将删除旧推文并重发）。")
    else:
        lines.append("点击下方按钮将此频道消息转发至 X。")

    if len(plan.segments) > 1:
        lines.append(f"预计发布：{len(plan.segments)} 条 X 串推（含编号）。")

    if warnings:
        lines.append("")
        lines.append("⚠️ 注意事项：")
        for w in warnings:
            lines.append(f"• {w.message}")

    return "\n".join(lines)
