import type {
  TgApiResponse,
  TgChatMember,
  TgFile,
  TgInlineKeyboardMarkup,
  TgLinkPreviewOptions,
  TgMessage,
  TgMessageEntity,
  TgReplyParameters,
} from "../types/telegram";
import { TG_BOT_API_MAX_FILE_BYTES } from "../core/filter";

export class TelegramApiError extends Error {
  readonly method: string;
  readonly errorCode: number;
  readonly description: string;
  readonly retryAfter?: number;

  constructor(
    method: string,
    errorCode: number,
    description: string,
    retryAfter?: number,
  ) {
    super(`Telegram API ${method} failed (${errorCode}): ${description}`);
    this.name = "TelegramApiError";
    this.method = method;
    this.errorCode = errorCode;
    this.description = description;
    this.retryAfter = retryAfter;
  }

  get isMessageNotModified(): boolean {
    return this.description.toLowerCase().includes("message is not modified");
  }

  get isMessageTooLong(): boolean {
    const d = this.description.toLowerCase();
    return (
      d.includes("message is too long") ||
      d.includes("message_caption_too_long") ||
      d.includes("caption is too long")
    );
  }

  get isMessageToDeleteNotFound(): boolean {
    const d = this.description.toLowerCase();
    return (
      d.includes("message to delete not found") ||
      d.includes("message_id_invalid")
    );
  }
}

export interface DownloadedTelegramFile {
  bytes: Uint8Array;
  mimeType: string;
  filePath: string;
}

function inferMimeTypeFromPath(filePath: string, fallback: string): string {
  const lower = filePath.toLowerCase();
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".webp")) return "image/webp";
  if (lower.endsWith(".gif")) return "image/gif";
  if (lower.endsWith(".mp4") || lower.endsWith(".m4v")) return "video/mp4";
  if (lower.endsWith(".mov")) return "video/quicktime";
  return fallback;
}

export class TelegramClient {
  private readonly botToken: string;
  private readonly fetchImpl: typeof fetch;
  private readonly apiBase: string;
  private readonly fileBase: string;

  constructor(botToken: string, fetchImpl: typeof fetch = (input, init) => fetch(input, init)) {
    this.botToken = botToken;
    this.fetchImpl = fetchImpl;
    this.apiBase = `https://api.telegram.org/bot${this.botToken}`;
    this.fileBase = `https://api.telegram.org/file/bot${this.botToken}`;
  }

  private async callApi<T>(
    method: string,
    payload: Record<string, unknown>,
  ): Promise<T> {
    const res = await this.fetchImpl(`${this.apiBase}/${method}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });

    let data: TgApiResponse<T>;
    try {
      data = (await res.json()) as TgApiResponse<T>;
    } catch {
      throw new TelegramApiError(
        method,
        res.status,
        `Invalid JSON response (HTTP ${res.status})`,
      );
    }

    if (!res.ok || !data.ok || data.result === undefined) {
      throw new TelegramApiError(
        method,
        data.error_code ?? res.status,
        data.description ?? res.statusText,
        data.parameters?.retry_after,
      );
    }

    return data.result;
  }

  async sendMessage(params: {
    chatId: number | string;
    text: string;
    entities?: TgMessageEntity[];
    replyParameters?: TgReplyParameters;
    replyMarkup?: TgInlineKeyboardMarkup;
    linkPreviewOptions?: TgLinkPreviewOptions;
  }): Promise<TgMessage> {
    const body: Record<string, unknown> = {
      chat_id: params.chatId,
      text: params.text,
    };
    if (params.entities && params.entities.length > 0) {
      body.entities = params.entities;
    }
    if (params.replyParameters) {
      body.reply_parameters = params.replyParameters;
    }
    if (params.replyMarkup) {
      body.reply_markup = params.replyMarkup;
    }
    if (params.linkPreviewOptions) {
      body.link_preview_options = params.linkPreviewOptions;
    }
    return this.callApi<TgMessage>("sendMessage", body);
  }

  async editMessageText(params: {
    chatId: number | string;
    messageId: number;
    text: string;
    entities?: TgMessageEntity[];
    linkPreviewOptions?: TgLinkPreviewOptions;
    replyMarkup?: TgInlineKeyboardMarkup;
  }): Promise<TgMessage | true> {
    const body: Record<string, unknown> = {
      chat_id: params.chatId,
      message_id: params.messageId,
      text: params.text,
    };
    if (params.entities) {
      body.entities = params.entities;
    }
    if (params.linkPreviewOptions) {
      body.link_preview_options = params.linkPreviewOptions;
    }
    if (params.replyMarkup) {
      body.reply_markup = params.replyMarkup;
    }
    return this.callApi<TgMessage | true>("editMessageText", body);
  }

  async editMessageCaption(params: {
    chatId: number | string;
    messageId: number;
    caption: string;
    captionEntities?: TgMessageEntity[];
    showCaptionAboveMedia?: boolean;
    replyMarkup?: TgInlineKeyboardMarkup;
  }): Promise<TgMessage | true> {
    const body: Record<string, unknown> = {
      chat_id: params.chatId,
      message_id: params.messageId,
      caption: params.caption,
    };
    if (params.captionEntities) {
      body.caption_entities = params.captionEntities;
    }
    if (params.showCaptionAboveMedia !== undefined) {
      body.show_caption_above_media = params.showCaptionAboveMedia;
    }
    if (params.replyMarkup) {
      body.reply_markup = params.replyMarkup;
    }
    return this.callApi<TgMessage | true>("editMessageCaption", body);
  }

  async deleteMessage(
    chatId: number | string,
    messageId: number,
  ): Promise<true> {
    return this.callApi<true>("deleteMessage", {
      chat_id: chatId,
      message_id: messageId,
    });
  }

  async answerCallbackQuery(params: {
    callbackQueryId: string;
    text?: string;
    showAlert?: boolean;
  }): Promise<true> {
    const body: Record<string, unknown> = {
      callback_query_id: params.callbackQueryId,
    };
    if (params.text !== undefined) {
      body.text = params.text;
    }
    if (params.showAlert !== undefined) {
      body.show_alert = params.showAlert;
    }
    return this.callApi<true>("answerCallbackQuery", body);
  }

  async getChatMember(
    chatId: number | string,
    userId: number,
  ): Promise<TgChatMember> {
    return this.callApi<TgChatMember>("getChatMember", {
      chat_id: chatId,
      user_id: userId,
    });
  }

  async isAdminInChannelOrGroup(
    channelId: number,
    discussionGroupId: number,
    userId: number,
  ): Promise<boolean> {
    const isAdminStatus = (status: TgChatMember["status"]): boolean =>
      status === "creator" || status === "administrator";

    try {
      const channelMember = await this.getChatMember(channelId, userId);
      if (isAdminStatus(channelMember.status)) {
        return true;
      }
    } catch {
      // Fall through to discussion group admin check
    }

    try {
      const groupMember = await this.getChatMember(discussionGroupId, userId);
      if (isAdminStatus(groupMember.status)) {
        return true;
      }
    } catch {
      // User is not an admin or inaccessible
    }

    return false;
  }

  async getFile(fileId: string): Promise<TgFile> {
    return this.callApi<TgFile>("getFile", { file_id: fileId });
  }

  async downloadFileBytes(
    fileId: string,
    fallbackMimeType: string,
    maxBytes = TG_BOT_API_MAX_FILE_BYTES,
  ): Promise<DownloadedTelegramFile> {
    const fileInfo = await this.getFile(fileId);
    if (!fileInfo.file_path) {
      throw new TelegramApiError("getFile", 400, "Missing file_path in getFile result");
    }
    if (fileInfo.file_size !== undefined && fileInfo.file_size > maxBytes) {
      throw new TelegramApiError(
        "getFile",
        413,
        `File exceeds ${Math.floor(maxBytes / (1024 * 1024))}MB limit`,
      );
    }

    const res = await this.fetchImpl(`${this.fileBase}/${fileInfo.file_path}`);
    if (!res.ok) {
      throw new TelegramApiError(
        "downloadFile",
        res.status,
        `Failed to download Telegram file (HTTP ${res.status})`,
      );
    }

    const contentLengthHeader = res.headers.get("content-length");
    if (contentLengthHeader) {
      const len = Number(contentLengthHeader);
      if (Number.isFinite(len) && len > maxBytes) {
        throw new TelegramApiError(
          "downloadFile",
          413,
          `File exceeds ${Math.floor(maxBytes / (1024 * 1024))}MB limit`,
        );
      }
    }

    const buf = await res.arrayBuffer();
    if (buf.byteLength > maxBytes) {
      throw new TelegramApiError(
        "downloadFile",
        413,
        `File exceeds ${Math.floor(maxBytes / (1024 * 1024))}MB limit`,
      );
    }

    const bytes = new Uint8Array(buf);
    const mimeType = inferMimeTypeFromPath(fileInfo.file_path, fallbackMimeType);
    return { bytes, mimeType, filePath: fileInfo.file_path };
  }

  async setWebhook(params: {
    url: string;
    secretToken: string;
    allowedUpdates: string[];
    dropPendingUpdates?: boolean;
  }): Promise<true> {
    return this.callApi<true>("setWebhook", {
      url: params.url,
      secret_token: params.secretToken,
      allowed_updates: params.allowedUpdates,
      drop_pending_updates: params.dropPendingUpdates ?? false,
    });
  }
}
