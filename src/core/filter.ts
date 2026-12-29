import type {
  EvaluatedPostGroup,
  SupportedMediaItem,
  WarningCode,
  WarningItem,
} from "../types/domain";
import type { TgMessage, TgPhotoSize } from "../types/telegram";
import { stripBotFooter } from "./footer";
import { transformTelegramTextForX } from "./transformer";
import { planXThread } from "./x-text";

export const TG_BOT_API_MAX_FILE_BYTES = 20 * 1024 * 1024; // 20 MB Telegram getFile limit
export const X_IMAGE_MAX_BYTES = 5 * 1024 * 1024; // 5 MB X image upload limit

export interface SkipDecision {
  skip: boolean;
  reason?: string;
}

/**
 * Determines if an incoming Telegram channel_post must be skipped outright.
 */
export function classifyChannelPost(msg: TgMessage): SkipDecision {
  if (msg.forward_origin) {
    return { skip: true, reason: "forwarded_message" };
  }
  if (msg.external_reply) {
    return { skip: true, reason: "external_reply" };
  }
  if (msg.poll) {
    return { skip: true, reason: "poll" };
  }
  if (msg.story) {
    return { skip: true, reason: "story" };
  }
  return { skip: false };
}

function pickBestPhoto(
  photos: TgPhotoSize[],
): { photo: TgPhotoSize; downscaled: boolean } | undefined {
  if (photos.length === 0) return undefined;
  // Telegram sorts PhotoSize ascending by resolution; pick largest <= 5MB if file_size is known.
  const largest = photos[photos.length - 1]!;
  if (largest.file_size === undefined || largest.file_size <= X_IMAGE_MAX_BYTES) {
    return { photo: largest, downscaled: false };
  }
  for (let i = photos.length - 2; i >= 0; i--) {
    const candidate = photos[i]!;
    if (
      candidate.file_size === undefined ||
      candidate.file_size <= X_IMAGE_MAX_BYTES
    ) {
      return { photo: candidate, downscaled: true };
    }
  }
  return undefined;
}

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

function detectIgnoredAttachmentLabel(msg: TgMessage): string | undefined {
  // CRITICAL: Check animation BEFORE document because Telegram sets `document` alongside `animation`.
  if (msg.animation || msg.photo || msg.video) {
    return undefined;
  }
  if (msg.document) return "文档";
  if (msg.audio) return "音频";
  if (msg.voice) return "语音";
  if (msg.sticker) return "贴纸";
  if (msg.video_note) return "圆形视频";
  if (msg.location || msg.venue) return "位置";
  if (msg.contact) return "名片";
  if (msg.checklist) return "清单";
  if (msg.paid_media) return "付费媒体";
  if (msg.dice) return "骰子/表情动画";
  if (msg.game) return "游戏";
  if (msg.widget) return "微件";
  if (msg.invoice) return "账单";
  return undefined;
}

/**
 * Evaluates a single channel message or aggregated media group into a complete X thread plan,
 * collecting all warnings and determining whether the group has any forwardable content.
 */
export function evaluatePostGroup(
  items: TgMessage[],
  channelId: number,
  knownXUrl?: string,
): EvaluatedPostGroup {
  const sorted = [...items].sort((a, b) => a.message_id - b.message_id);
  const primary = sorted[0]!;

  // If any item in the group is forwarded / external_reply / poll / story, skip the entire group.
  for (const item of sorted) {
    const decision = classifyChannelPost(item);
    if (decision.skip) {
      return {
        skip: true,
        skipReason: decision.reason,
        captionMessageId: primary.message_id,
        rawText: "",
        rawEntities: [],
        transformedText: "",
        media: [],
        plan: { segments: [], warnings: [] },
        warnings: [],
      };
    }
  }

  const warnings: WarningItem[] = [];
  const seen = new Set<WarningCode>();
  const media: SupportedMediaItem[] = [];
  let hasMediaSpoiler = false;

  // Locate text/caption (in an album, usually one item carries the caption; join if multiple ever exist)
  let captionMessageId = primary.message_id;
  const textParts: Array<{ text: string; entities: TgMessage["entities"] }> = [];

  for (const item of sorted) {
    if (item.has_media_spoiler) {
      hasMediaSpoiler = true;
    }

    const rawItemText = item.text ?? item.caption ?? "";
    const rawItemEntities = item.entities ?? item.caption_entities ?? [];
    if (rawItemText.length > 0) {
      if (textParts.length === 0) {
        captionMessageId = item.message_id;
      }
      const stripped = stripBotFooter(rawItemText, rawItemEntities, knownXUrl);
      if (stripped.text.length > 0) {
        textParts.push({ text: stripped.text, entities: stripped.entities });
      }
    }

    // Supported media extraction (animation MUST precede document!)
    if (item.animation) {
      const size = item.animation.file_size;
      if (size !== undefined && size > TG_BOT_API_MAX_FILE_BYTES) {
        addWarningUnique(
          warnings,
          seen,
          "OVERSIZED_MEDIA_SKIPPED",
          "包含超过 20MB 的 GIF/动画（受 Telegram Bot API 下载上限限制将跳过该媒体）",
        );
      } else {
        media.push({
          kind: "animation",
          fileId: item.animation.file_id,
          fileUniqueId: item.animation.file_unique_id,
          mimeType: item.animation.mime_type ?? "video/mp4",
          fileSize: size,
          fileName: item.animation.file_name,
          sourceChannelMessageId: item.message_id,
          hasMediaSpoiler: Boolean(item.has_media_spoiler),
        });
      }
    } else if (item.video) {
      const size = item.video.file_size;
      if (size !== undefined && size > TG_BOT_API_MAX_FILE_BYTES) {
        addWarningUnique(
          warnings,
          seen,
          "OVERSIZED_MEDIA_SKIPPED",
          "包含超过 20MB 的视频（受 Telegram Bot API 下载上限限制将跳过该视频）",
        );
      } else {
        media.push({
          kind: "video",
          fileId: item.video.file_id,
          fileUniqueId: item.video.file_unique_id,
          mimeType: item.video.mime_type ?? "video/mp4",
          fileSize: size,
          fileName: item.video.file_name,
          sourceChannelMessageId: item.message_id,
          hasMediaSpoiler: Boolean(item.has_media_spoiler),
        });
      }
    } else if (item.photo && item.photo.length > 0) {
      const picked = pickBestPhoto(item.photo);
      if (!picked) {
        addWarningUnique(
          warnings,
          seen,
          "OVERSIZED_MEDIA_SKIPPED",
          "包含超过 X 5MB 上限的图片，已跳过该图片",
        );
      } else {
        if (picked.downscaled) {
          addWarningUnique(
            warnings,
            seen,
            "PHOTO_DOWNSCALED",
            "部分原图超过 X 5MB 上限，已自动选用清晰度次高且 <=5MB 的版本",
          );
        }
        media.push({
          kind: "photo",
          fileId: picked.photo.file_id,
          fileUniqueId: picked.photo.file_unique_id,
          mimeType: "image/jpeg",
          fileSize: picked.photo.file_size,
          sourceChannelMessageId: item.message_id,
          hasMediaSpoiler: Boolean(item.has_media_spoiler),
        });
      }
    } else {
      const ignoredLabel = detectIgnoredAttachmentLabel(item);
      if (ignoredLabel) {
        addWarningUnique(
          warnings,
          seen,
          "UNSUPPORTED_ATTACHMENT_IGNORED",
          `包含未支持的附件类型（${ignoredLabel}），转发时将忽略附件仅转发支持的文本/媒体`,
        );
      }
    }
  }

  // Merge text parts (normally 0 or 1; if an album has multiple captions, join with blank line)
  let combinedRawText = "";
  const combinedRawEntities = [];
  for (let i = 0; i < textParts.length; i++) {
    const part = textParts[i]!;
    if (i > 0) {
      combinedRawText += "\n\n";
    }
    const baseOffset = combinedRawText.length;
    combinedRawText += part.text;
    for (const e of part.entities ?? []) {
      combinedRawEntities.push({ ...e, offset: e.offset + baseOffset });
    }
  }

  const transformed = transformTelegramTextForX(
    combinedRawText,
    combinedRawEntities,
    hasMediaSpoiler,
  );
  for (const w of transformed.warnings) {
    addWarningUnique(warnings, seen, w.code, w.message);
  }

  // If nothing forwardable remains (no text and no uploadable media), silently skip!
  if (transformed.text.trim().length === 0 && media.length === 0) {
    return {
      skip: true,
      skipReason: "no_supported_content",
      captionMessageId,
      rawText: combinedRawText,
      rawEntities: combinedRawEntities,
      transformedText: "",
      media: [],
      plan: { segments: [], warnings: [] },
      warnings: [],
    };
  }

  const plan = planXThread(transformed.text, media);
  for (const w of plan.warnings) {
    addWarningUnique(warnings, seen, w.code, w.message);
  }

  // Detect same-channel reply for X thread linking
  let replyToChannelMessageId: number | undefined;
  for (const item of sorted) {
    if (
      item.reply_to_message &&
      item.reply_to_message.chat.id === channelId
    ) {
      replyToChannelMessageId = item.reply_to_message.message_id;
      break;
    }
  }

  return {
    skip: false,
    captionMessageId,
    rawText: combinedRawText,
    rawEntities: combinedRawEntities,
    transformedText: transformed.text,
    media,
    plan,
    warnings,
    replyToChannelMessageId,
  };
}
