import { DurableObject } from "cloudflare:workers";
import { TelegramClient } from "../clients/telegram";
import { XClient } from "../clients/x";
import type { PendingOAuthState, StoredXAuth } from "../types/domain";
import type { Env } from "../types/env";
import type { TgCallbackQuery, TgMessage } from "../types/telegram";
import { CoordinatorService } from "./coordinator-service";

export class BotCoordinator extends DurableObject<Env> {
  private readonly service: CoordinatorService;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);

    const channelId = Number(env.TELEGRAM_CHANNEL_ID);
    const discussionGroupId = Number(env.TELEGRAM_DISCUSSION_GROUP_ID);

    this.service = new CoordinatorService(
      {
        sql: ctx.storage.sql,
        setAlarm: (ts: number) => ctx.storage.setAlarm(ts),
        waitUntil: (p: Promise<unknown>) => ctx.waitUntil(p),
        now: () => Date.now(),
      },
      {
        channelId,
        discussionGroupId,
        xClientId: env.X_CLIENT_ID,
        xClientSecret: env.X_CLIENT_SECRET,
      },
      new TelegramClient(env.TELEGRAM_BOT_TOKEN),
      new XClient(),
    );
  }

  async ingestChannelPost(msg: TgMessage): Promise<void> {
    await this.service.ingestChannelPost(msg);
  }

  async ingestDiscussionAutoForward(msg: TgMessage): Promise<void> {
    await this.service.ingestDiscussionAutoForward(msg);
  }

  async ingestEditedChannelPost(msg: TgMessage): Promise<void> {
    await this.service.ingestEditedChannelPost(msg);
  }

  async handleCallbackQuery(cb: TgCallbackQuery): Promise<void> {
    await this.service.handleCallbackQuery(cb);
  }

  async alarm(): Promise<void> {
    await this.service.processPendingAlarms();
  }

  async savePendingOAuthState(pending: PendingOAuthState): Promise<void> {
    this.service.savePendingOAuthState(pending);
  }

  async consumePendingOAuthState(
    state: string,
  ): Promise<PendingOAuthState | null> {
    return this.service.consumePendingOAuthState(state);
  }

  async saveXAuth(auth: StoredXAuth): Promise<void> {
    this.service.saveXAuth(auth);
  }

  async getXAuthStatus(): Promise<{ connected: boolean; username?: string }> {
    const auth = this.service.getStoredXAuth();
    if (!auth) return { connected: false };
    return { connected: true, username: auth.username };
  }
}
