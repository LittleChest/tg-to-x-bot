import type {
  TgLinkPreviewOptions,
  TgMessage,
  TgMessageEntity,
} from "../types/telegram";

export const FOOTER_LABEL = "在 X 上查看";
export const TG_MAX_TEXT_LENGTH = 4096;
export const TG_MAX_CAPTION_LENGTH = 1024;

const X_STATUS_URL_RE = /^https:\/\/(x|twitter)\.com\/[^/\s]+\/status\/\d+/i;

export interface StrippedTextResult {
  text: string;
  entities: TgMessageEntity[];
  hadFooter: boolean;
  foundXUrl?: string;
}

export type ChannelFooterEditPlan =
  | {
      ok: true;
      method: "editMessageText";
      chatId: number;
      messageId: number;
      text: string;
      entities: TgMessageEntity[];
      linkPreviewOptions: TgLinkPreviewOptions;
    }
  | {
      ok: true;
      method: "editMessageCaption";
      chatId: number;
      messageId: number;
      caption: string;
      captionEntities: TgMessageEntity[];
      showCaptionAboveMedia?: boolean;
    }
  | {
      ok: false;
      reason: "EXCEEDS_LIMIT" | "UNEDITABLE_MESSAGE";
      maxLength?: number;
      actualLength?: number;
    };

function cloneEntity(e: TgMessageEntity): TgMessageEntity {
  return { ...e };
}

/**
 * Strips the bot-appended "\n\n[**在 X 上查看**](https://x.com/...)" footer if present
 * at the end of a Telegram channel message text or caption.
 */
export function stripBotFooter(
  text: string,
  entities: TgMessageEntity[] = [],
  knownXUrl?: string,
): StrippedTextResult {
  if (!text) {
    return { text: "", entities: entities.map(cloneEntity), hadFooter: false };
  }

  const trimmedEnd = text.replace(/[\s\u200B]+$/g, "");
  if (!trimmedEnd.endsWith(FOOTER_LABEL)) {
    return { text, entities: entities.map(cloneEntity), hadFooter: false };
  }

  const labelStart = trimmedEnd.length - FOOTER_LABEL.length;
  const labelEnd = trimmedEnd.length;

  const matchingLink = entities.find((e) => {
    if (e.type !== "text_link" || !e.url) return false;
    if (e.offset !== labelStart || e.length !== FOOTER_LABEL.length) return false;
    if (knownXUrl && e.url === knownXUrl) return true;
    return X_STATUS_URL_RE.test(e.url);
  });

  if (!matchingLink) {
    return { text, entities: entities.map(cloneEntity), hadFooter: false };
  }

  let cutStart = labelStart;
  if (cutStart >= 2 && text.slice(cutStart - 2, cutStart) === "\n\n") {
    cutStart -= 2;
  } else if (cutStart >= 1 && text.slice(cutStart - 1, cutStart) === "\n") {
    cutStart -= 1;
  }

  const cleanedText = text.slice(0, cutStart);
  const cleanedEntities: TgMessageEntity[] = [];

  for (const entity of entities) {
    const entityEnd = entity.offset + entity.length;
    // Drop entities that belong exclusively to the footer label or start at/after cutStart.
    if (entity.offset >= cutStart) {
      continue;
    }
    if (entity.offset === labelStart && entityEnd === labelEnd) {
      continue;
    }
    if (entityEnd > cutStart) {
      const clampedLength = cutStart - entity.offset;
      if (clampedLength > 0) {
        cleanedEntities.push({ ...entity, length: clampedLength });
      }
    } else {
      cleanedEntities.push(cloneEntity(entity));
    }
  }

  return {
    text: cleanedText,
    entities: cleanedEntities,
    hadFooter: true,
    foundXUrl: matchingLink.url,
  };
}

function findFirstOriginalUrl(
  text: string,
  entities: TgMessageEntity[],
): string | undefined {
  const sorted = [...entities].sort((a, b) => a.offset - b.offset);
  for (const e of sorted) {
    if (e.type === "text_link" && e.url) {
      return e.url;
    }
    if (e.type === "url") {
      return text.slice(e.offset, e.offset + e.length);
    }
  }
  return undefined;
}

/**
 * Builds the lossless Telegram edit payload to append "\n\n[**在 X 上查看**](xUrl)"
 * to the original channel post, preserving all existing entities and link preview settings.
 */
export function buildChannelFooterEdit(
  msg: TgMessage,
  xUrl: string,
  knownOldXUrl?: string,
): ChannelFooterEditPlan {
  if (msg.is_paid_post) {
    return { ok: false, reason: "UNEDITABLE_MESSAGE" };
  }

  const isTextMessage = msg.text !== undefined;
  const isCaptionableMedia =
    msg.photo !== undefined ||
    msg.video !== undefined ||
    msg.animation !== undefined ||
    msg.document !== undefined ||
    msg.audio !== undefined ||
    msg.voice !== undefined ||
    msg.live_photo !== undefined;

  if (!isTextMessage && !isCaptionableMedia) {
    return { ok: false, reason: "UNEDITABLE_MESSAGE" };
  }

  const rawText = isTextMessage ? (msg.text ?? "") : (msg.caption ?? "");
  const rawEntities = isTextMessage
    ? (msg.entities ?? [])
    : (msg.caption_entities ?? []);

  const stripped = stripBotFooter(rawText, rawEntities, knownOldXUrl);
  const separator = stripped.text.length > 0 ? "\n\n" : "";
  const newText = `${stripped.text}${separator}${FOOTER_LABEL}`;
  const maxLength = isTextMessage ? TG_MAX_TEXT_LENGTH : TG_MAX_CAPTION_LENGTH;

  if (newText.length > maxLength) {
    return {
      ok: false,
      reason: "EXCEEDS_LIMIT",
      maxLength,
      actualLength: newText.length,
    };
  }

  const footerOffset = stripped.text.length + separator.length;
  const footerEntities: TgMessageEntity[] = [
    ...stripped.entities,
    {
      type: "bold",
      offset: footerOffset,
      length: FOOTER_LABEL.length,
    },
    {
      type: "text_link",
      offset: footerOffset,
      length: FOOTER_LABEL.length,
      url: xUrl,
    },
  ];

  if (isTextMessage) {
    let linkPreviewOptions: TgLinkPreviewOptions;
    if (msg.link_preview_options) {
      linkPreviewOptions = { ...msg.link_preview_options };
    } else {
      const originalUrl = findFirstOriginalUrl(stripped.text, stripped.entities);
      linkPreviewOptions = originalUrl
        ? { url: originalUrl }
        : { is_disabled: true };
    }

    return {
      ok: true,
      method: "editMessageText",
      chatId: msg.chat.id,
      messageId: msg.message_id,
      text: newText,
      entities: footerEntities,
      linkPreviewOptions,
    };
  }

  return {
    ok: true,
    method: "editMessageCaption",
    chatId: msg.chat.id,
    messageId: msg.message_id,
    caption: newText,
    captionEntities: footerEntities,
    ...(msg.show_caption_above_media ? { showCaptionAboveMedia: true } : {}),
  };
}

/**
 * Computes a deterministic SHA-256 hash of a channel post / album's substantive content
 * AFTER stripping the bot's own footer. Used both as a self-edit guard and to detect
 * real edits after forwarding.
 */
export async function computeNormalizedContentHash(
  items: TgMessage[],
  knownXUrl?: string,
): Promise<string> {
  const sorted = [...items].sort((a, b) => a.message_id - b.message_id);
  const canonical = sorted.map((msg) => {
    const rawText = msg.text ?? msg.caption ?? "";
    const rawEntities = msg.entities ?? msg.caption_entities ?? [];
    const stripped = stripBotFooter(rawText, rawEntities, knownXUrl);

    const normalizedEntities = [...stripped.entities]
      .map((e) => ({
        type: e.type,
        offset: e.offset,
        length: e.length,
        url: e.url ?? null,
        language: e.language ?? null,
        custom_emoji_id: e.custom_emoji_id ?? null,
      }))
      .sort(
        (a, b) =>
          a.offset - b.offset ||
          a.length - b.length ||
          a.type.localeCompare(b.type),
      );

    return {
      message_id: msg.message_id,
      text: stripped.text,
      entities: normalizedEntities,
      has_media_spoiler: Boolean(msg.has_media_spoiler),
      photo_unique_id:
        msg.photo && msg.photo.length > 0
          ? msg.photo[msg.photo.length - 1]?.file_unique_id ?? null
          : null,
      video_unique_id: msg.video?.file_unique_id ?? null,
      animation_unique_id: msg.animation?.file_unique_id ?? null,
      document_unique_id:
        !msg.animation && msg.document ? msg.document.file_unique_id : null,
    };
  });

  const payload = new TextEncoder().encode(JSON.stringify(canonical));
  const digest = await crypto.subtle.digest("SHA-256", payload);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}
