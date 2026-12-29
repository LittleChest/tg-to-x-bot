import type {
  MediaBatch,
  SupportedMediaItem,
  ThreadPlan,
  TweetSegment,
  WarningItem,
} from "../types/domain";

export const X_MAX_WEIGHTED_CHARS = 280;
export const X_URL_WEIGHT = 23;
export const X_MAX_PHOTOS_PER_TWEET = 4;

interface UrlSpan {
  start: number;
  end: number;
  raw: string;
}

type Token =
  | { kind: "url"; text: string; weight: number }
  | { kind: "char"; text: string; weight: number };

const URL_CANDIDATE_RE =
  /https?:\/\/[^\s\u3000-\u303F\u4E00-\u9FFF\uFF00-\uFFEF<>"]+/gi;

const TRAILING_PUNCT_RE = /[.,;:!?]+$/;

/**
 * Extracts X-recognized URL spans, stopping before CJK / full-width punctuation
 * (such as Chinese parentheses `（` `）`) and trimming unbalanced trailing parens/punctuation.
 */
export function extractUrlSpans(text: string): UrlSpan[] {
  const spans: UrlSpan[] = [];
  for (const match of text.matchAll(URL_CANDIDATE_RE)) {
    if (match.index === undefined) continue;
    let candidate = match[0];
    candidate = candidate.replace(TRAILING_PUNCT_RE, "");

    // Balance parentheses/brackets at the end of a URL
    while (candidate.endsWith(")")) {
      const openCount = (candidate.match(/\(/g) ?? []).length;
      const closeCount = (candidate.match(/\)/g) ?? []).length;
      if (closeCount > openCount) {
        candidate = candidate.slice(0, -1).replace(TRAILING_PUNCT_RE, "");
      } else {
        break;
      }
    }
    while (candidate.endsWith("]")) {
      const openCount = (candidate.match(/\[/g) ?? []).length;
      const closeCount = (candidate.match(/\]/g) ?? []).length;
      if (closeCount > openCount) {
        candidate = candidate.slice(0, -1).replace(TRAILING_PUNCT_RE, "");
      } else {
        break;
      }
    }

    if (candidate.length > "https://".length) {
      spans.push({
        start: match.index,
        end: match.index + candidate.length,
        raw: candidate,
      });
    }
  }
  return spans;
}

/**
 * Returns X weighted character weight for a single Unicode code point
 * following the twitter-text v3 specification.
 */
export function codePointWeight(cp: number): number {
  if (
    (cp >= 0x0000 && cp <= 0x10ff) ||
    (cp >= 0x2000 && cp <= 0x200d) ||
    (cp >= 0x2010 && cp <= 0x201f) ||
    (cp >= 0x2032 && cp <= 0x2037)
  ) {
    return 1;
  }
  return 2;
}

function tokenizeForX(text: string): Token[] {
  const tokens: Token[] = [];
  const urlSpans = extractUrlSpans(text);
  let cursor = 0;

  const pushPlainSegment = (segment: string): void => {
    for (const ch of segment) {
      const cp = ch.codePointAt(0) ?? 0;
      tokens.push({ kind: "char", text: ch, weight: codePointWeight(cp) });
    }
  };

  for (const span of urlSpans) {
    if (span.start > cursor) {
      pushPlainSegment(text.slice(cursor, span.start));
    }
    tokens.push({ kind: "url", text: span.raw, weight: X_URL_WEIGHT });
    cursor = span.end;
  }

  if (cursor < text.length) {
    pushPlainSegment(text.slice(cursor));
  }

  return tokens;
}

export function countXWeightedLength(text: string): number {
  let total = 0;
  for (const token of tokenizeForX(text)) {
    total += token.weight;
  }
  return total;
}

/**
 * Splits text into X-compliant chunks where each chunk's weighted length <= maxWeight.
 * Never splits inside a URL or surrogate pair; prefers paragraph, line, sentence, then space boundaries.
 */
export function splitTextForX(text: string, maxWeight: number): string[] {
  const trimmed = text.trim();
  if (!trimmed) return [];
  if (countXWeightedLength(trimmed) <= maxWeight) return [trimmed];

  const tokens = tokenizeForX(trimmed);
  const chunks: string[] = [];
  let start = 0;

  while (start < tokens.length) {
    // Skip leading whitespace tokens for subsequent chunks
    while (
      start < tokens.length &&
      tokens[start]!.kind === "char" &&
      /^\s$/.test(tokens[start]!.text)
    ) {
      start++;
    }
    if (start >= tokens.length) break;

    let weight = 0;
    let end = start;
    while (end < tokens.length && weight + tokens[end]!.weight <= maxWeight) {
      weight += tokens[end]!.weight;
      end++;
    }

    // If a single token somehow exceeds maxWeight (defensive), force advance by 1
    if (end === start) {
      end = start + 1;
    }

    if (end < tokens.length) {
      const splitAt = findBestSplitIndex(tokens, start, end);
      if (splitAt > start) {
        end = splitAt;
      }
    }

    const piece = tokens
      .slice(start, end)
      .map((t) => t.text)
      .join("")
      .trim();
    if (piece.length > 0) {
      chunks.push(piece);
    }
    start = end;
  }

  return chunks;
}

function findBestSplitIndex(
  tokens: Token[],
  start: number,
  maxEnd: number,
): number {
  const minPreferred = start + Math.floor((maxEnd - start) * 0.35);

  // Priority 1: Paragraph break (\n\n)
  for (let i = maxEnd - 1; i >= minPreferred; i--) {
    if (
      tokens[i]!.kind === "char" &&
      tokens[i]!.text === "\n" &&
      i > start &&
      tokens[i - 1]!.kind === "char" &&
      tokens[i - 1]!.text === "\n"
    ) {
      return i + 1;
    }
  }

  // Priority 2: Single newline (\n)
  for (let i = maxEnd - 1; i >= minPreferred; i--) {
    if (tokens[i]!.kind === "char" && tokens[i]!.text === "\n") {
      return i + 1;
    }
  }

  // Priority 3: Sentence-ending punctuation
  const sentenceEndRe = /^[。！？.!?；;]$/;
  for (let i = maxEnd - 1; i >= minPreferred; i--) {
    if (tokens[i]!.kind === "char" && sentenceEndRe.test(tokens[i]!.text)) {
      return i + 1;
    }
  }

  // Priority 4: Clause punctuation or space
  const softBreakRe = /^[，,、 \t]$/;
  for (let i = maxEnd - 1; i >= minPreferred; i--) {
    if (tokens[i]!.kind === "char" && softBreakRe.test(tokens[i]!.text)) {
      return i + 1;
    }
  }

  return maxEnd;
}

/**
 * Groups supported media into X-compliant batches preserving original order:
 * - up to 4 photos per batch
 * - 1 video per batch
 * - 1 animation/GIF per batch
 */
export function buildMediaBatches(media: SupportedMediaItem[]): MediaBatch[] {
  const batches: MediaBatch[] = [];
  let photoBuffer: SupportedMediaItem[] = [];

  const flushPhotos = (): void => {
    if (photoBuffer.length > 0) {
      batches.push({ kind: "photos", items: photoBuffer });
      photoBuffer = [];
    }
  };

  for (const item of media) {
    if (item.kind === "photo") {
      photoBuffer.push(item);
      if (photoBuffer.length === X_MAX_PHOTOS_PER_TWEET) {
        flushPhotos();
      }
    } else if (item.kind === "video") {
      flushPhotos();
      batches.push({ kind: "video", items: [item] });
    } else {
      flushPhotos();
      batches.push({ kind: "animation", items: [item] });
    }
  }

  flushPhotos();
  return batches;
}

/**
 * Plans one or more X posts for a standard (280 weighted chars) X account:
 * - Single post: NO numbering suffix is added.
 * - Multi-post thread (N >= 2): appends " (i/N)" to each post within the 280 budget.
 */
export function planXThread(
  text: string,
  media: SupportedMediaItem[],
): ThreadPlan {
  const cleanedText = text.trim();
  const mediaBatches = buildMediaBatches(media);
  const warnings: WarningItem[] = [];

  // Single tweet fast path: fits 280 chars and at most 1 media batch
  if (
    countXWeightedLength(cleanedText) <= X_MAX_WEIGHTED_CHARS &&
    mediaBatches.length <= 1
  ) {
    const segment: TweetSegment = {
      text: cleanedText,
      ...(mediaBatches[0] ? { mediaBatch: mediaBatches[0] } : {}),
    };
    return { segments: [segment], warnings };
  }

  // Multi-tweet thread path: iteratively converge numbering suffix budget " (N/N)"
  let estimatedTotal = Math.max(2, mediaBatches.length);
  let textChunks: string[] = [];

  for (let pass = 0; pass < 6; pass++) {
    const maxSuffix = ` (${estimatedTotal}/${estimatedTotal})`;
    const budget = X_MAX_WEIGHTED_CHARS - maxSuffix.length;
    textChunks = cleanedText ? splitTextForX(cleanedText, budget) : [];
    const actualTotal = Math.max(textChunks.length, mediaBatches.length, 2);
    if (actualTotal === estimatedTotal) {
      break;
    }
    estimatedTotal = actualTotal;
  }

  const total = Math.max(textChunks.length, mediaBatches.length, 2);
  const segments: TweetSegment[] = [];

  for (let i = 0; i < total; i++) {
    const chunkText = textChunks[i] ?? "";
    const suffix = `(${i + 1}/${total})`;
    const finalText = chunkText ? `${chunkText} ${suffix}` : suffix;
    const mediaBatch = mediaBatches[i];

    segments.push({
      text: finalText,
      ...(mediaBatch ? { mediaBatch } : {}),
    });
  }

  warnings.push({
    code: "THREAD_SPLIT",
    message: `内容超出单条上限，将自动拆分为 ${total} 条 X 串推`,
  });

  return { segments, warnings };
}
