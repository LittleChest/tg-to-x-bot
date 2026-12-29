import type { ThreadPlan, WarningCode, WarningItem } from "../types/domain";
import type { TgMessageEntity } from "../types/telegram";

export interface TransformTextResult {
  text: string;
  warnings: WarningItem[];
}

interface TextReplacement {
  start: number;
  end: number;
  replacement: string;
}

const PLAIN_URL_RE = /https?:\/\/[^\s\u3000-\u303F\u4E00-\u9FFF\uFF00-\uFFEF<>"]+/gi;
const PLAIN_MENTION_RE = /(^|[^A-Za-z0-9_.\-/])@([A-Za-z0-9_]{1,32})\b/g;

function addWarningUnique(
  warnings: WarningItem[],
  seen: Set<WarningCode>,
  code: WarningCode,
  message: string,
): void {
  if (!seen.has(code)) {
    seen.add(code);
    warnings.push({ code, message });
  }
}

function escapeMentionsInLabel(
  label: string,
  warnings: WarningItem[],
  seen: Set<WarningCode>,
): string {
  return label.replace(PLAIN_MENTION_RE, (_match, prefix: string, user: string) => {
    addWarningUnique(
      warnings,
      seen,
      "MENTION_ESCAPED",
      "包含 @提及，已自动转为「@ 用户名」以避免在 X 误提及他人",
    );
    return `${prefix}@ ${user}`;
  });
}

function overlapsAny(
  start: number,
  end: number,
  ranges: Array<{ start: number; end: number }>,
): boolean {
  return ranges.some((r) => start < r.end && end > r.start);
}

/**
 * Transforms Telegram UTF-16 text + entities into X-safe plain text:
 * - text_link -> 文本（链接）
 * - mention / plain @username -> @ 用户名
 * - blockquote / expandable_blockquote -> forwarded directly with blank-line separation
 *   whenever adjacent to non-blockquote text
 * - collects structured warnings for all transformed or degraded elements
 */
export function transformTelegramTextForX(
  rawText: string,
  entities: TgMessageEntity[] = [],
  hasMediaSpoiler = false,
): TransformTextResult {
  const warnings: WarningItem[] = [];
  const seen = new Set<WarningCode>();

  if (hasMediaSpoiler) {
    addWarningUnique(
      warnings,
      seen,
      "MEDIA_SPOILER",
      "包含媒体剧透遮罩（X 不支持剧透遮罩，媒体将直接可见）",
    );
  }

  if (!rawText) {
    return { text: "", warnings };
  }

  const protectedRanges: Array<{ start: number; end: number }> = [];
  const replacements: TextReplacement[] = [];
  const blockquoteRanges: Array<{ start: number; end: number }> = [];

  for (const entity of entities) {
    const start = Math.max(0, Math.min(rawText.length, entity.offset));
    const end = Math.max(start, Math.min(rawText.length, entity.offset + entity.length));
    if (end <= start) continue;

    switch (entity.type) {
      case "text_link": {
        if (!entity.url) break;
        const label = rawText.slice(start, end);
        const escapedLabel = escapeMentionsInLabel(label, warnings, seen);
        const replacement =
          escapedLabel.trim() === entity.url.trim()
            ? escapedLabel
            : `${escapedLabel}（${entity.url}）`;
        replacements.push({ start, end, replacement });
        protectedRanges.push({ start, end });
        addWarningUnique(
          warnings,
          seen,
          "TEXT_LINK_EXPANDED",
          "包含超链接，已转为「文本（链接）」格式",
        );
        break;
      }
      case "mention": {
        const rawMention = rawText.slice(start, end);
        if (rawMention.startsWith("@") && rawMention.length > 1) {
          replacements.push({
            start,
            end,
            replacement: `@ ${rawMention.slice(1)}`,
          });
          protectedRanges.push({ start, end });
          addWarningUnique(
            warnings,
            seen,
            "MENTION_ESCAPED",
            "包含 @提及，已自动转为「@ 用户名」以避免在 X 误提及他人",
          );
        }
        break;
      }
      case "url":
      case "email": {
        protectedRanges.push({ start, end });
        break;
      }
      case "blockquote":
      case "expandable_blockquote": {
        blockquoteRanges.push({ start, end });
        addWarningUnique(
          warnings,
          seen,
          "BLOCKQUOTE_FORMATTED",
          "包含引用块，将直接转发文本并在与非引用块文本之间换行分隔",
        );
        break;
      }
      case "spoiler": {
        addWarningUnique(
          warnings,
          seen,
          "SPOILER_TEXT",
          "包含剧透隐藏文本（X 不支持剧透折叠，将直接明文显示）",
        );
        break;
      }
      case "pre": {
        addWarningUnique(
          warnings,
          seen,
          "CODE_BLOCK",
          "包含代码块（X 不支持等宽代码块样式，将以纯文本显示）",
        );
        break;
      }
      default:
        break;
    }
  }

  // Also protect plain URLs not annotated by Telegram entities from mention scanning.
  for (const match of rawText.matchAll(PLAIN_URL_RE)) {
    if (match.index !== undefined) {
      protectedRanges.push({
        start: match.index,
        end: match.index + match[0].length,
      });
    }
  }

  // Fallback scan for any plain @username not covered by a Telegram mention entity.
  for (const match of rawText.matchAll(PLAIN_MENTION_RE)) {
    if (match.index === undefined) continue;
    const prefix = match[1] ?? "";
    const username = match[2] ?? "";
    const mentionStart = match.index + prefix.length;
    const mentionEnd = mentionStart + 1 + username.length;
    if (overlapsAny(mentionStart, mentionEnd, protectedRanges)) {
      continue;
    }
    replacements.push({
      start: mentionStart,
      end: mentionEnd,
      replacement: `@ ${username}`,
    });
    protectedRanges.push({ start: mentionStart, end: mentionEnd });
    addWarningUnique(
      warnings,
      seen,
      "MENTION_ESCAPED",
      "包含 @提及，已自动转为「@ 用户名」以避免在 X 误提及他人",
    );
  }

  // Ensure newline separation between blockquotes and adjacent non-blockquote text.
  const mergedBlockquotes = mergeRanges(blockquoteRanges);
  const boundaryInsertions: Array<{ pos: number; text: string }> = [];

  for (const bq of mergedBlockquotes) {
    // Check preceding text
    if (bq.start > 0) {
      const before = rawText.slice(0, bq.start);
      const prevNonWsIdx = findLastNonWhitespaceIndex(before);
      if (
        prevNonWsIdx !== -1 &&
        !isIndexInsideAnyRange(prevNonWsIdx, mergedBlockquotes)
      ) {
        const gap = rawText.slice(prevNonWsIdx + 1, bq.start);
        const newlineCount = countNewlines(gap);
        if (newlineCount === 0) {
          boundaryInsertions.push({ pos: bq.start, text: "\n\n" });
        } else if (newlineCount === 1) {
          boundaryInsertions.push({ pos: bq.start, text: "\n" });
        }
      }
    }

    // Check following text
    if (bq.end < rawText.length) {
      const after = rawText.slice(bq.end);
      const nextRelIdx = findFirstNonWhitespaceIndex(after);
      if (nextRelIdx !== -1) {
        const nextAbsIdx = bq.end + nextRelIdx;
        if (!isIndexInsideAnyRange(nextAbsIdx, mergedBlockquotes)) {
          const gap = rawText.slice(bq.end, nextAbsIdx);
          const newlineCount = countNewlines(gap);
          if (newlineCount === 0) {
            boundaryInsertions.push({ pos: bq.end, text: "\n\n" });
          } else if (newlineCount === 1) {
            boundaryInsertions.push({ pos: bq.end, text: "\n" });
          }
        }
      }
    }
  }

  // Combine replacements and zero-width insertions, applying in ascending offset order.
  type Op =
    | { kind: "replace"; start: number; end: number; text: string }
    | { kind: "insert"; pos: number; text: string };

  const ops: Op[] = [
    ...replacements.map((r) => ({
      kind: "replace" as const,
      start: r.start,
      end: r.end,
      text: r.replacement,
    })),
    ...boundaryInsertions.map((ins) => ({
      kind: "insert" as const,
      pos: ins.pos,
      text: ins.text,
    })),
  ];

  ops.sort((a, b) => {
    const posA = a.kind === "replace" ? a.start : a.pos;
    const posB = b.kind === "replace" ? b.start : b.pos;
    if (posA !== posB) return posA - posB;
    // Insertions at a boundary should appear before a replacement starting at that exact pos
    if (a.kind !== b.kind) return a.kind === "insert" ? -1 : 1;
    return 0;
  });

  let out = "";
  let cursor = 0;
  for (const op of ops) {
    if (op.kind === "insert") {
      if (op.pos < cursor) continue;
      out += rawText.slice(cursor, op.pos) + op.text;
      cursor = op.pos;
    } else {
      if (op.start < cursor) continue; // skip nested/overlapping duplicates safely
      out += rawText.slice(cursor, op.start) + op.text;
      cursor = op.end;
    }
  }
  out += rawText.slice(cursor);

  return { text: out, warnings };
}

function mergeRanges(
  ranges: Array<{ start: number; end: number }>,
): Array<{ start: number; end: number }> {
  if (ranges.length === 0) return [];
  const sorted = [...ranges].sort((a, b) => a.start - b.start || a.end - b.end);
  const merged: Array<{ start: number; end: number }> = [sorted[0]!];
  for (let i = 1; i < sorted.length; i++) {
    const curr = sorted[i]!;
    const last = merged[merged.length - 1]!;
    if (curr.start <= last.end) {
      last.end = Math.max(last.end, curr.end);
    } else {
      merged.push({ ...curr });
    }
  }
  return merged;
}

function findLastNonWhitespaceIndex(str: string): number {
  for (let i = str.length - 1; i >= 0; i--) {
    if (!/\s/.test(str[i]!)) return i;
  }
  return -1;
}

function findFirstNonWhitespaceIndex(str: string): number {
  for (let i = 0; i < str.length; i++) {
    if (!/\s/.test(str[i]!)) return i;
  }
  return -1;
}

function isIndexInsideAnyRange(
  idx: number,
  ranges: Array<{ start: number; end: number }>,
): boolean {
  return ranges.some((r) => idx >= r.start && idx < r.end);
}

function countNewlines(str: string): number {
  let count = 0;
  for (let i = 0; i < str.length; i++) {
    if (str[i] === "\n") count++;
  }
  return count;
}

/**
 * Formats the discussion-group reply text accompanying the single confirmation button.
 * Warnings are placed ONLY in this message text (button text stays fixed).
 */
export function formatConfirmationMessage(
  warnings: WarningItem[],
  plan: ThreadPlan,
  mode: "forward" | "resync",
): string {
  const lines: string[] = [];
  if (mode === "resync") {
    lines.push("检测到原频道消息已编辑，点击下方按钮同步更新到 X（将删除旧推文并重发）。");
  } else {
    lines.push("点击下方按钮将此频道消息转发至 X。");
  }

  if (plan.segments.length > 1) {
    lines.push(`预计发布：${plan.segments.length} 条 X 串推（含编号）。`);
  }

  if (warnings.length > 0) {
    lines.push("");
    lines.push("⚠️ 注意事项：");
    for (const w of warnings) {
      lines.push(`• ${w.message}`);
    }
  }

  return lines.join("\n");
}
