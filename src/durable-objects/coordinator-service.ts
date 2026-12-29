import { TelegramApiError, TelegramClient } from "../clients/telegram";
import { XClient } from "../clients/x";
import { evaluatePostGroup } from "../core/filter";
import {
  buildChannelFooterEdit,
  computeNormalizedContentHash,
} from "../core/footer";
import { formatConfirmationMessage } from "../core/transformer";
import type {
  ChannelItemRow,
  PendingOAuthState,
  PostGroupRow,
  StoredXAuth,
  SupportedMediaItem,
} from "../types/domain";
import type { TgCallbackQuery, TgMessage } from "../types/telegram";
import type { CoordinatorRuntime } from "./storage";

const SINGLE_POST_DEBOUNCE_MS = 600;
const MEDIA_GROUP_DEBOUNCE_MS = 1500;
const MAX_MEDIA_GROUP_WAIT_MS = 4500;
const ORPHAN_DISCUSSION_TIMEOUT_MS = 60_000;
const TOKEN_REFRESH_BUFFER_MS = 5 * 60 * 1000; // Refresh 5 min before expiry
const OAUTH_STATE_TTL_MS = 10 * 60 * 1000;

const FORWARD_BUTTON_LABEL = "转发到 X";
const RESYNC_BUTTON_LABEL = "同步更新到 X（删旧重发）";

export interface CoordinatorConfig {
  channelId: number;
  discussionGroupId: number;
  xClientId: string;
  xClientSecret: string;
}

export class CoordinatorService {
  private readonly runtime: CoordinatorRuntime;
  private readonly config: CoordinatorConfig;
  private readonly telegram: TelegramClient;
  private readonly xClient: XClient;
  private tokenRefreshPromise: Promise<StoredXAuth> | null = null;

  constructor(
    runtime: CoordinatorRuntime,
    config: CoordinatorConfig,
    telegram: TelegramClient,
    xClient: XClient,
  ) {
    this.runtime = runtime;
    this.config = config;
    this.telegram = telegram;
    this.xClient = xClient;
    this.initSchema();
  }

  private initSchema(): void {
    this.runtime.sql.exec(`
      CREATE TABLE IF NOT EXISTS kv_store (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at INTEGER NOT NULL
      );
    `);

    this.runtime.sql.exec(`
      CREATE TABLE IF NOT EXISTS post_groups (
        group_key TEXT PRIMARY KEY,
        primary_channel_msg_id INTEGER NOT NULL,
        caption_channel_msg_id INTEGER,
        primary_discussion_msg_id INTEGER,
        reply_to_channel_msg_id INTEGER,
        status TEXT NOT NULL,
        button_msg_id INTEGER,
        resync_button_msg_id INTEGER,
        x_post_ids_json TEXT,
        x_url TEXT,
        forwarded_content_hash TEXT,
        ready_at INTEGER,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
      );
    `);

    this.runtime.sql.exec(`
      CREATE TABLE IF NOT EXISTS channel_items (
        channel_msg_id INTEGER PRIMARY KEY,
        group_key TEXT NOT NULL,
        discussion_msg_id INTEGER,
        is_skipped INTEGER NOT NULL DEFAULT 0,
        skip_reason TEXT,
        message_json TEXT NOT NULL,
        updated_at INTEGER NOT NULL
      );
    `);

    this.runtime.sql.exec(`
      CREATE TABLE IF NOT EXISTS pending_discussion_links (
        channel_msg_id INTEGER PRIMARY KEY,
        discussion_msg_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL
      );
    `);

    this.runtime.sql.exec(`
      CREATE INDEX IF NOT EXISTS idx_channel_items_group
      ON channel_items(group_key);
    `);

    this.runtime.sql.exec(`
      CREATE INDEX IF NOT EXISTS idx_post_groups_status
      ON post_groups(status, ready_at);
    `);
  }

  private queryAll<T>(query: string, ...bindings: unknown[]): T[] {
    return this.runtime.sql.exec(query, ...bindings).toArray() as unknown as T[];
  }

  // ---------- KV & OAuth State ----------

  private getKv<T>(key: string): T | null {
    const rows = this.queryAll<{ value: string }>(
      "SELECT value FROM kv_store WHERE key = ?",
      key,
    );
    if (rows.length === 0) return null;
    try {
      return JSON.parse(rows[0]!.value) as T;
    } catch {
      return null;
    }
  }

  private setKv(key: string, value: unknown): void {
    this.runtime.sql.exec(
      `INSERT INTO kv_store (key, value, updated_at) VALUES (?, ?, ?)
       ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`,
      key,
      JSON.stringify(value),
      this.runtime.now(),
    );
  }

  private deleteKv(key: string): void {
    this.runtime.sql.exec("DELETE FROM kv_store WHERE key = ?", key);
  }

  savePendingOAuthState(pending: PendingOAuthState): void {
    this.setKv("pending_oauth_state", pending);
  }

  consumePendingOAuthState(state: string): PendingOAuthState | null {
    const stored = this.getKv<PendingOAuthState>("pending_oauth_state");
    if (!stored) return null;
    this.deleteKv("pending_oauth_state");
    if (stored.state !== state) return null;
    if (this.runtime.now() - stored.createdAt > OAUTH_STATE_TTL_MS) {
      return null;
    }
    return stored;
  }

  saveXAuth(auth: StoredXAuth): void {
    this.setKv("x_auth", auth);
  }

  getStoredXAuth(): StoredXAuth | null {
    return this.getKv<StoredXAuth>("x_auth");
  }

  /**
   * Serializes X OAuth 2.0 token refresh so single-use refresh tokens are never
   * rotated concurrently.
   */
  async getValidXAuth(): Promise<StoredXAuth> {
    const current = this.getStoredXAuth();
    if (!current) {
      throw new Error("X 账号尚未完成 OAuth 2.0 授权");
    }

    if (this.runtime.now() + TOKEN_REFRESH_BUFFER_MS < current.expiresAt) {
      return current;
    }

    if (!this.tokenRefreshPromise) {
      this.tokenRefreshPromise = (async () => {
        const latest = this.getStoredXAuth();
        if (!latest) {
          throw new Error("X 账号尚未完成 OAuth 2.0 授权");
        }
        if (this.runtime.now() + TOKEN_REFRESH_BUFFER_MS < latest.expiresAt) {
          return latest;
        }
        if (!latest.refreshToken) {
          throw new Error("缺少 X OAuth refresh_token，请重新授权");
        }

        const refreshed = await this.xClient.refreshAccessToken({
          clientId: this.config.xClientId,
          clientSecret: this.config.xClientSecret,
          refreshToken: latest.refreshToken,
        });

        const updated: StoredXAuth = {
          accessToken: refreshed.access_token,
          refreshToken: refreshed.refresh_token ?? latest.refreshToken,
          expiresAt: this.runtime.now() + refreshed.expires_in * 1000,
          username: latest.username,
          userId: latest.userId,
          scope: refreshed.scope ?? latest.scope,
        };
        this.saveXAuth(updated);
        return updated;
      })().finally(() => {
        this.tokenRefreshPromise = null;
      });
    }

    return this.tokenRefreshPromise;
  }

  // ---------- Group & Item Queries ----------

  private makeGroupKey(msg: TgMessage): string {
    return msg.media_group_id
      ? `mg:${msg.media_group_id}`
      : `msg:${msg.message_id}`;
  }

  private getPostGroup(groupKey: string): PostGroupRow | null {
    const rows = this.queryAll<PostGroupRow>(
      "SELECT * FROM post_groups WHERE group_key = ?",
      groupKey,
    );
    return rows[0] ?? null;
  }

  private getChannelItem(channelMsgId: number): ChannelItemRow | null {
    const rows = this.queryAll<ChannelItemRow>(
      "SELECT * FROM channel_items WHERE channel_msg_id = ?",
      channelMsgId,
    );
    return rows[0] ?? null;
  }

  private getGroupMessages(groupKey: string): TgMessage[] {
    const rows = this.queryAll<ChannelItemRow>(
      "SELECT * FROM channel_items WHERE group_key = ? ORDER BY channel_msg_id ASC",
      groupKey,
    );
    return rows.map((r) => JSON.parse(r.message_json) as TgMessage);
  }

  private async scheduleNextAlarm(): Promise<void> {
    const rows = this.queryAll<{ next_time: number | null }>(
      `SELECT MIN(ready_at) AS next_time
       FROM post_groups
       WHERE status = 'collecting' AND ready_at IS NOT NULL`,
    );

    const nextTime = rows[0]?.next_time;
    if (nextTime !== null && nextTime !== undefined) {
      await this.runtime.setAlarm(Math.max(nextTime, this.runtime.now() + 50));
    }
  }

  // ---------- Inbound Telegram Updates ----------

  async ingestChannelPost(msg: TgMessage): Promise<void> {
    if (msg.chat.id !== this.config.channelId) return;

    const now = this.runtime.now();
    const groupKey = this.makeGroupKey(msg);
    const isAlbum = Boolean(msg.media_group_id);

    // Check if discussion group auto-forward already arrived earlier
    const pendingRows = this.queryAll<{ discussion_msg_id: number }>(
      "SELECT discussion_msg_id FROM pending_discussion_links WHERE channel_msg_id = ?",
      msg.message_id,
    );
    const pendingDiscussionId = pendingRows[0]?.discussion_msg_id ?? null;
    if (pendingDiscussionId !== null) {
      this.runtime.sql.exec(
        "DELETE FROM pending_discussion_links WHERE channel_msg_id = ?",
        msg.message_id,
      );
    }

    const existingGroup = this.getPostGroup(groupKey);
    if (!existingGroup) {
      const readyAt =
        now + (isAlbum ? MEDIA_GROUP_DEBOUNCE_MS : SINGLE_POST_DEBOUNCE_MS);
      this.runtime.sql.exec(
        `INSERT INTO post_groups (
          group_key, primary_channel_msg_id, caption_channel_msg_id,
          primary_discussion_msg_id, reply_to_channel_msg_id,
          status, button_msg_id, resync_button_msg_id,
          x_post_ids_json, x_url, forwarded_content_hash,
          ready_at, created_at, updated_at
        ) VALUES (?, ?, NULL, ?, NULL, 'collecting', NULL, NULL, NULL, NULL, NULL, ?, ?, ?)`,
        groupKey,
        msg.message_id,
        pendingDiscussionId,
        readyAt,
        now,
        now,
      );
    } else {
      const primaryChannelMsgId = Math.min(
        existingGroup.primary_channel_msg_id,
        msg.message_id,
      );
      const primaryDiscussionMsgId =
        pendingDiscussionId === null
          ? existingGroup.primary_discussion_msg_id
          : existingGroup.primary_discussion_msg_id === null
            ? pendingDiscussionId
            : Math.min(existingGroup.primary_discussion_msg_id, pendingDiscussionId);

      // Slide debounce window for albums up to MAX_MEDIA_GROUP_WAIT_MS from group creation
      const nextReadyAt =
        existingGroup.status === "collecting"
          ? Math.min(
              now + (isAlbum ? MEDIA_GROUP_DEBOUNCE_MS : SINGLE_POST_DEBOUNCE_MS),
              existingGroup.created_at + MAX_MEDIA_GROUP_WAIT_MS,
            )
          : existingGroup.ready_at;

      this.runtime.sql.exec(
        `UPDATE post_groups
         SET primary_channel_msg_id = ?,
             primary_discussion_msg_id = ?,
             ready_at = ?,
             updated_at = ?
         WHERE group_key = ?`,
        primaryChannelMsgId,
        primaryDiscussionMsgId,
        nextReadyAt,
        now,
        groupKey,
      );
    }

    this.runtime.sql.exec(
      `INSERT INTO channel_items (
        channel_msg_id, group_key, discussion_msg_id,
        is_skipped, skip_reason, message_json, updated_at
      ) VALUES (?, ?, ?, 0, NULL, ?, ?)
      ON CONFLICT(channel_msg_id) DO UPDATE SET
        discussion_msg_id = COALESCE(channel_items.discussion_msg_id, excluded.discussion_msg_id),
        message_json = excluded.message_json,
        updated_at = excluded.updated_at`,
      msg.message_id,
      groupKey,
      pendingDiscussionId,
      JSON.stringify(msg),
      now,
    );

    await this.scheduleNextAlarm();
  }

  async ingestDiscussionAutoForward(msg: TgMessage): Promise<void> {
    if (msg.chat.id !== this.config.discussionGroupId) return;
    if (!msg.is_automatic_forward) return;
    if (
      !msg.forward_origin ||
      msg.forward_origin.type !== "channel" ||
      msg.forward_origin.chat.id !== this.config.channelId
    ) {
      return;
    }

    const now = this.runtime.now();
    const channelMsgId = msg.forward_origin.message_id;
    const discussionMsgId = msg.message_id;

    const existingItem = this.getChannelItem(channelMsgId);
    if (!existingItem) {
      // Discussion message arrived before channel_post; save pending link
      this.runtime.sql.exec(
        `INSERT INTO pending_discussion_links (channel_msg_id, discussion_msg_id, created_at)
         VALUES (?, ?, ?)
         ON CONFLICT(channel_msg_id) DO UPDATE SET
           discussion_msg_id = MIN(pending_discussion_links.discussion_msg_id, excluded.discussion_msg_id)`,
        channelMsgId,
        discussionMsgId,
        now,
      );
      return;
    }

    this.runtime.sql.exec(
      `UPDATE channel_items SET discussion_msg_id = ?, updated_at = ? WHERE channel_msg_id = ?`,
      discussionMsgId,
      now,
      channelMsgId,
    );

    const group = this.getPostGroup(existingItem.group_key);
    if (!group) return;

    const nextPrimaryDiscussionId =
      group.primary_discussion_msg_id === null
        ? discussionMsgId
        : Math.min(group.primary_discussion_msg_id, discussionMsgId);

    // If ready_at already passed while waiting for the discussion link, trigger promptly
    const nextReadyAt =
      group.status === "collecting" &&
      group.ready_at !== null &&
      group.ready_at <= now
        ? now + 100
        : group.ready_at;

    this.runtime.sql.exec(
      `UPDATE post_groups
       SET primary_discussion_msg_id = ?, ready_at = ?, updated_at = ?
       WHERE group_key = ?`,
      nextPrimaryDiscussionId,
      nextReadyAt,
      now,
      group.group_key,
    );

    if (group.status === "collecting") {
      await this.scheduleNextAlarm();
    }
  }

  async processPendingAlarms(): Promise<void> {
    const now = this.runtime.now();

    // Clean stale pending discussion links older than 5 minutes
    this.runtime.sql.exec(
      "DELETE FROM pending_discussion_links WHERE created_at < ?",
      now - 5 * 60 * 1000,
    );

    const collectingGroups = this.queryAll<PostGroupRow>(
      `SELECT * FROM post_groups
       WHERE status = 'collecting' AND ready_at IS NOT NULL AND ready_at <= ?
       ORDER BY ready_at ASC`,
      now,
    );

    for (const group of collectingGroups) {
      if (group.primary_discussion_msg_id === null) {
        if (now - group.created_at >= ORPHAN_DISCUSSION_TIMEOUT_MS) {
          this.runtime.sql.exec(
            `UPDATE post_groups SET status = 'skipped', ready_at = NULL, updated_at = ? WHERE group_key = ?`,
            now,
            group.group_key,
          );
        } else {
          // Retry after 3 seconds in case discussion auto-forward was slightly delayed
          this.runtime.sql.exec(
            `UPDATE post_groups SET ready_at = ?, updated_at = ? WHERE group_key = ?`,
            now + 3000,
            now,
            group.group_key,
          );
        }
        continue;
      }

      const messages = this.getGroupMessages(group.group_key);
      if (messages.length === 0) {
        this.runtime.sql.exec(
          `UPDATE post_groups SET status = 'skipped', ready_at = NULL, updated_at = ? WHERE group_key = ?`,
          now,
          group.group_key,
        );
        continue;
      }

      const evaluated = evaluatePostGroup(messages, this.config.channelId);
      if (evaluated.skip) {
        this.runtime.sql.exec(
          `UPDATE post_groups SET status = 'skipped', ready_at = NULL, updated_at = ? WHERE group_key = ?`,
          now,
          group.group_key,
        );
        continue;
      }

      const text = formatConfirmationMessage(
        evaluated.warnings,
        evaluated.plan,
        "forward",
      );

      const sent = await this.telegram.sendMessage({
        chatId: this.config.discussionGroupId,
        text,
        replyParameters: {
          message_id: group.primary_discussion_msg_id,
          allow_sending_without_reply: false,
        },
        replyMarkup: {
          inline_keyboard: [
            [
              {
                text: FORWARD_BUTTON_LABEL,
                callback_data: `fwd:${group.group_key}`,
              },
            ],
          ],
        },
        linkPreviewOptions: { is_disabled: true },
      });

      this.runtime.sql.exec(
        `UPDATE post_groups
         SET status = 'pending_confirm',
             button_msg_id = ?,
             caption_channel_msg_id = ?,
             reply_to_channel_msg_id = ?,
             ready_at = NULL,
             updated_at = ?
         WHERE group_key = ?`,
        sent.message_id,
        evaluated.captionMessageId,
        evaluated.replyToChannelMessageId ?? null,
        now,
        group.group_key,
      );
    }

    await this.scheduleNextAlarm();
  }

  async ingestEditedChannelPost(msg: TgMessage): Promise<void> {
    if (msg.chat.id !== this.config.channelId) return;

    const item = this.getChannelItem(msg.message_id);
    if (!item) return;

    const now = this.runtime.now();
    this.runtime.sql.exec(
      `UPDATE channel_items SET message_json = ?, updated_at = ? WHERE channel_msg_id = ?`,
      JSON.stringify(msg),
      now,
      msg.message_id,
    );

    const group = this.getPostGroup(item.group_key);
    if (!group) return;

    const messages = this.getGroupMessages(group.group_key);

    if (group.status === "collecting") {
      // Snapshot updated; alarm will read latest content automatically
      return;
    }

    if (group.status === "pending_confirm") {
      const evaluated = evaluatePostGroup(messages, this.config.channelId);
      if (evaluated.skip) {
        if (group.button_msg_id !== null) {
          await this.safeDeleteMessage(
            this.config.discussionGroupId,
            group.button_msg_id,
          );
        }
        this.runtime.sql.exec(
          `UPDATE post_groups SET status = 'skipped', button_msg_id = NULL, updated_at = ? WHERE group_key = ?`,
          now,
          group.group_key,
        );
        return;
      }

      this.runtime.sql.exec(
        `UPDATE post_groups
         SET caption_channel_msg_id = ?, reply_to_channel_msg_id = ?, updated_at = ?
         WHERE group_key = ?`,
        evaluated.captionMessageId,
        evaluated.replyToChannelMessageId ?? null,
        now,
        group.group_key,
      );

      if (group.button_msg_id !== null) {
        const updatedPrompt = formatConfirmationMessage(
          evaluated.warnings,
          evaluated.plan,
          "forward",
        );
        try {
          await this.telegram.editMessageText({
            chatId: this.config.discussionGroupId,
            messageId: group.button_msg_id,
            text: updatedPrompt,
            replyMarkup: {
              inline_keyboard: [
                [
                  {
                    text: FORWARD_BUTTON_LABEL,
                    callback_data: `fwd:${group.group_key}`,
                  },
                ],
              ],
            },
            linkPreviewOptions: { is_disabled: true },
          });
        } catch (err) {
          if (!(err instanceof TelegramApiError && err.isMessageNotModified)) {
            throw err;
          }
        }
      }
      return;
    }

    if (group.status === "forwarded") {
      const newHash = await computeNormalizedContentHash(
        messages,
        group.x_url ?? undefined,
      );

      // Self-edit guard: ignore bot's own footer insertion or no-op metadata edits
      if (group.forwarded_content_hash && newHash === group.forwarded_content_hash) {
        return;
      }

      const evaluated = evaluatePostGroup(
        messages,
        this.config.channelId,
        group.x_url ?? undefined,
      );
      if (evaluated.skip) {
        return;
      }

      this.runtime.sql.exec(
        `UPDATE post_groups
         SET caption_channel_msg_id = ?, reply_to_channel_msg_id = ?, updated_at = ?
         WHERE group_key = ?`,
        evaluated.captionMessageId,
        evaluated.replyToChannelMessageId ?? null,
        now,
        group.group_key,
      );

      const promptText = formatConfirmationMessage(
        evaluated.warnings,
        evaluated.plan,
        "resync",
      );
      const replyMarkup = {
        inline_keyboard: [
          [
            {
              text: RESYNC_BUTTON_LABEL,
              callback_data: `resync:${group.group_key}`,
            },
          ],
        ],
      };

      if (group.resync_button_msg_id !== null) {
        try {
          await this.telegram.editMessageText({
            chatId: this.config.discussionGroupId,
            messageId: group.resync_button_msg_id,
            text: promptText,
            replyMarkup,
            linkPreviewOptions: { is_disabled: true },
          });
          return;
        } catch (err) {
          if (err instanceof TelegramApiError && err.isMessageNotModified) {
            return;
          }
          // Fall through and send a fresh button message if previous one was deleted
        }
      }

      if (group.primary_discussion_msg_id !== null) {
        const sent = await this.telegram.sendMessage({
          chatId: this.config.discussionGroupId,
          text: promptText,
          replyParameters: {
            message_id: group.primary_discussion_msg_id,
            allow_sending_without_reply: true,
          },
          replyMarkup,
          linkPreviewOptions: { is_disabled: true },
        });

        this.runtime.sql.exec(
          `UPDATE post_groups SET resync_button_msg_id = ?, updated_at = ? WHERE group_key = ?`,
          sent.message_id,
          now,
          group.group_key,
        );
      }
    }
  }

  // ---------- Callback Query & Publish Pipeline ----------

  async handleCallbackQuery(cb: TgCallbackQuery): Promise<void> {
    const data = cb.data ?? "";
    let mode: "fwd" | "resync";
    let groupKey: string;

    if (data.startsWith("fwd:")) {
      mode = "fwd";
      groupKey = data.slice(4);
    } else if (data.startsWith("resync:")) {
      mode = "resync";
      groupKey = data.slice(7);
    } else {
      await this.telegram.answerCallbackQuery({
        callbackQueryId: cb.id,
        text: "未知操作",
      });
      return;
    }

    const isAdmin = await this.telegram.isAdminInChannelOrGroup(
      this.config.channelId,
      this.config.discussionGroupId,
      cb.from.id,
    );
    if (!isAdmin) {
      await this.telegram.answerCallbackQuery({
        callbackQueryId: cb.id,
        text: "仅频道或讨论组管理员可以执行转发操作",
        showAlert: true,
      });
      return;
    }

    if (!this.getStoredXAuth()) {
      await this.telegram.answerCallbackQuery({
        callbackQueryId: cb.id,
        text: "尚未完成 X 账号 OAuth 授权，请先访问 Worker /oauth/x/start",
        showAlert: true,
      });
      return;
    }

    const group = this.getPostGroup(groupKey);
    if (!group) {
      await this.telegram.answerCallbackQuery({
        callbackQueryId: cb.id,
        text: "找不到对应的频道消息记录",
        showAlert: true,
      });
      return;
    }

    const now = this.runtime.now();
    if (mode === "fwd") {
      if (group.status === "forwarding") {
        await this.telegram.answerCallbackQuery({
          callbackQueryId: cb.id,
          text: "正在转发中，请勿重复点击",
        });
        return;
      }
      if (group.status === "forwarded") {
        await this.telegram.answerCallbackQuery({
          callbackQueryId: cb.id,
          text: "该消息已经转发到 X",
        });
        return;
      }
      if (group.status !== "pending_confirm") {
        await this.telegram.answerCallbackQuery({
          callbackQueryId: cb.id,
          text: "该消息当前状态不支持转发",
          showAlert: true,
        });
        return;
      }

      this.runtime.sql.exec(
        `UPDATE post_groups SET status = 'forwarding', updated_at = ? WHERE group_key = ?`,
        now,
        groupKey,
      );
      await this.telegram.answerCallbackQuery({
        callbackQueryId: cb.id,
        text: "正在转发至 X，请稍候…",
      });
    } else {
      if (group.status === "resyncing") {
        await this.telegram.answerCallbackQuery({
          callbackQueryId: cb.id,
          text: "正在同步更新到 X，请勿重复点击",
        });
        return;
      }
      if (group.status !== "forwarded") {
        await this.telegram.answerCallbackQuery({
          callbackQueryId: cb.id,
          text: "该消息尚未转发或状态不可同步",
          showAlert: true,
        });
        return;
      }

      this.runtime.sql.exec(
        `UPDATE post_groups SET status = 'resyncing', updated_at = ? WHERE group_key = ?`,
        now,
        groupKey,
      );
      await this.telegram.answerCallbackQuery({
        callbackQueryId: cb.id,
        text: "正在删旧重发至 X，请稍候…",
      });
    }

    // Run media upload & X publishing asynchronously so Telegram Webhook responds fast
    this.runtime.waitUntil(this.executePublishPipeline(groupKey, mode));
  }

  private async uploadMediaItemToX(
    accessToken: string,
    item: SupportedMediaItem,
  ): Promise<string> {
    const downloaded = await this.telegram.downloadFileBytes(
      item.fileId,
      item.mimeType,
    );

    if (item.kind === "photo") {
      return this.xClient.uploadImage(
        accessToken,
        downloaded.bytes,
        downloaded.mimeType,
        item.fileName ?? "photo.jpg",
      );
    }

    const mediaCategory =
      item.kind === "animation" && downloaded.mimeType === "image/gif"
        ? "tweet_gif"
        : "tweet_video";

    return this.xClient.uploadChunkedMedia(
      accessToken,
      downloaded.bytes,
      downloaded.mimeType,
      mediaCategory,
      item.fileName ?? (mediaCategory === "tweet_gif" ? "anim.gif" : "video.mp4"),
    );
  }

  private resolveParentTweetId(replyToChannelMsgId?: number): string | undefined {
    if (!replyToChannelMsgId) return undefined;
    const parentItem = this.getChannelItem(replyToChannelMsgId);
    if (!parentItem) return undefined;
    const parentGroup = this.getPostGroup(parentItem.group_key);
    if (!parentGroup?.x_post_ids_json) return undefined;
    try {
      const ids = JSON.parse(parentGroup.x_post_ids_json) as string[];
      return ids.length > 0 ? ids[ids.length - 1] : undefined;
    } catch {
      return undefined;
    }
  }

  async executePublishPipeline(
    groupKey: string,
    mode: "fwd" | "resync",
  ): Promise<void> {
    const group = this.getPostGroup(groupKey);
    if (!group) return;

    const isResync = mode === "resync";
    const revertStatus = isResync ? "forwarded" : "pending_confirm";
    const activeButtonMsgId = isResync
      ? group.resync_button_msg_id
      : group.button_msg_id;
    const oldXUrl = group.x_url ?? undefined;

    const createdTweetIds: string[] = [];
    let activeAccessToken: string | null = null;

    try {
      const messages = this.getGroupMessages(groupKey);
      const evaluated = evaluatePostGroup(
        messages,
        this.config.channelId,
        oldXUrl,
      );
      if (evaluated.skip || evaluated.plan.segments.length === 0) {
        throw new Error("消息不包含可转发到 X 的内容");
      }

      const contentHash = await computeNormalizedContentHash(messages, oldXUrl);
      const xAuth = await this.getValidXAuth();
      activeAccessToken = xAuth.accessToken;

      // Step 1: Download & upload ALL media before touching old tweets (safe resync!)
      const uploadedMediaIdsPerSegment: Array<string[] | undefined> = [];
      for (const segment of evaluated.plan.segments) {
        if (segment.mediaBatch && segment.mediaBatch.items.length > 0) {
          const ids: string[] = [];
          for (const mediaItem of segment.mediaBatch.items) {
            const mediaId = await this.uploadMediaItemToX(
              xAuth.accessToken,
              mediaItem,
            );
            ids.push(mediaId);
          }
          uploadedMediaIdsPerSegment.push(ids);
        } else {
          uploadedMediaIdsPerSegment.push(undefined);
        }
      }

      // Step 2: If resyncing, delete old X tweet chain now that new media are ready
      if (isResync && group.x_post_ids_json) {
        const oldIds = JSON.parse(group.x_post_ids_json) as string[];
        for (const oldId of oldIds) {
          await this.xClient.deletePost(xAuth.accessToken, oldId, true);
        }
      }

      // Step 3: Publish thread segments sequentially
      const runNonce = this.runtime.now().toString(36);
      let replyToTweetId = this.resolveParentTweetId(
        evaluated.replyToChannelMessageId,
      );

      for (let i = 0; i < evaluated.plan.segments.length; i++) {
        const segment = evaluated.plan.segments[i]!;
        const mediaIds = uploadedMediaIdsPerSegment[i];
        const created = await this.xClient.createPost(
          xAuth.accessToken,
          {
            ...(segment.text.length > 0 ? { text: segment.text } : {}),
            ...(mediaIds && mediaIds.length > 0
              ? { media: { media_ids: mediaIds } }
              : {}),
            ...(replyToTweetId
              ? { reply: { in_reply_to_tweet_id: replyToTweetId } }
              : {}),
          },
          `${groupKey}:${mode}:${runNonce}:${i}`,
        );
        createdTweetIds.push(created.id);
        replyToTweetId = created.id;
      }

      const firstTweetId = createdTweetIds[0]!;
      const xUrl = xAuth.username
        ? `https://x.com/${xAuth.username}/status/${firstTweetId}`
        : `https://x.com/i/status/${firstTweetId}`;

      // Step 4: Persist forwarded state & hash BEFORE editing Telegram channel post
      // so the resulting edited_channel_post webhook immediately hits the self-edit guard!
      const now = this.runtime.now();
      this.runtime.sql.exec(
        `UPDATE post_groups
         SET status = 'forwarded',
             button_msg_id = CASE WHEN ? = 0 THEN NULL ELSE button_msg_id END,
             resync_button_msg_id = CASE WHEN ? = 1 THEN NULL ELSE resync_button_msg_id END,
             x_post_ids_json = ?,
             x_url = ?,
             forwarded_content_hash = ?,
             updated_at = ?
         WHERE group_key = ?`,
        isResync ? 1 : 0,
        isResync ? 1 : 0,
        JSON.stringify(createdTweetIds),
        xUrl,
        contentHash,
        now,
        groupKey,
      );

      // Step 5: Delete confirmation button message in discussion group
      if (activeButtonMsgId !== null) {
        await this.safeDeleteMessage(
          this.config.discussionGroupId,
          activeButtonMsgId,
        );
      }

      // Step 6: Append "\n\n[**在 X 上查看**](xUrl)" to original channel message
      const targetChannelMsg =
        messages.find((m) => m.message_id === evaluated.captionMessageId) ??
        messages[0]!;
      await this.appendFooterToChannelPost(
        targetChannelMsg,
        xUrl,
        oldXUrl,
        group.primary_discussion_msg_id,
      );
    } catch (err) {
      // Best-effort rollback of partial tweets created in this failed attempt
      if (activeAccessToken && createdTweetIds.length > 0) {
        for (const id of createdTweetIds) {
          try {
            await this.xClient.deletePost(activeAccessToken, id, true);
          } catch {
            // Ignore rollback errors
          }
        }
      }

      // Revert status so admin can retry
      this.runtime.sql.exec(
        `UPDATE post_groups SET status = ?, updated_at = ? WHERE group_key = ?`,
        revertStatus,
        this.runtime.now(),
        groupKey,
      );

      const errMsg = err instanceof Error ? err.message : String(err);
      const truncatedErr =
        errMsg.length > 350 ? `${errMsg.slice(0, 350)}…` : errMsg;

      if (activeButtonMsgId !== null) {
        try {
          await this.telegram.editMessageText({
            chatId: this.config.discussionGroupId,
            messageId: activeButtonMsgId,
            text: `❌ ${isResync ? "同步更新" : "转发"}到 X 失败，请稍后重试。\n错误详情：${truncatedErr}`,
            replyMarkup: {
              inline_keyboard: [
                [
                  {
                    text: isResync ? RESYNC_BUTTON_LABEL : FORWARD_BUTTON_LABEL,
                    callback_data: `${mode}:${groupKey}`,
                  },
                ],
              ],
            },
            linkPreviewOptions: { is_disabled: true },
          });
        } catch {
          // Ignore failure to edit error feedback
        }
      }
    }
  }

  private async appendFooterToChannelPost(
    targetMsg: TgMessage,
    xUrl: string,
    oldXUrl: string | undefined,
    discussionMsgId: number | null,
  ): Promise<void> {
    const plan = buildChannelFooterEdit(targetMsg, xUrl, oldXUrl);
    if (!plan.ok) {
      await this.sendFooterFallbackNotice(
        discussionMsgId,
        xUrl,
        plan.reason === "EXCEEDS_LIMIT"
          ? `原频道消息追加链接后超出 Telegram ${plan.maxLength} 字符上限`
          : "原频道消息类型不支持编辑",
      );
      return;
    }

    try {
      if (plan.method === "editMessageText") {
        await this.telegram.editMessageText({
          chatId: plan.chatId,
          messageId: plan.messageId,
          text: plan.text,
          entities: plan.entities,
          linkPreviewOptions: plan.linkPreviewOptions,
        });
      } else {
        await this.telegram.editMessageCaption({
          chatId: plan.chatId,
          messageId: plan.messageId,
          caption: plan.caption,
          captionEntities: plan.captionEntities,
          showCaptionAboveMedia: plan.showCaptionAboveMedia,
        });
      }
    } catch (err) {
      if (err instanceof TelegramApiError && err.isMessageNotModified) {
        return;
      }
      const reason =
        err instanceof TelegramApiError && err.isMessageTooLong
          ? "原频道消息追加链接后超出 Telegram 字数上限"
          : `编辑原频道消息失败（${err instanceof Error ? err.message : String(err)}）`;
      await this.sendFooterFallbackNotice(discussionMsgId, xUrl, reason);
    }
  }

  private async sendFooterFallbackNotice(
    discussionMsgId: number | null,
    xUrl: string,
    reason: string,
  ): Promise<void> {
    if (discussionMsgId === null) return;
    try {
      await this.telegram.sendMessage({
        chatId: this.config.discussionGroupId,
        text: `已转发至 X：${xUrl}\n（未自动回写原频道链接：${reason}）`,
        replyParameters: {
          message_id: discussionMsgId,
          allow_sending_without_reply: true,
        },
        linkPreviewOptions: { is_disabled: true },
      });
    } catch {
      // Non-fatal
    }
  }

  private async safeDeleteMessage(
    chatId: number,
    messageId: number,
  ): Promise<void> {
    try {
      await this.telegram.deleteMessage(chatId, messageId);
    } catch (err) {
      if (err instanceof TelegramApiError && err.isMessageToDeleteNotFound) {
        return;
      }
      // Log and continue rather than aborting post-forward channel edit
      console.error("Failed to delete confirmation button message:", err);
    }
  }
}
