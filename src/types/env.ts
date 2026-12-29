import type { BotCoordinator } from "../durable-objects/bot-coordinator";

export interface Env {
  BOT_COORDINATOR: DurableObjectNamespace<BotCoordinator>;
  TELEGRAM_CHANNEL_ID: string;
  TELEGRAM_DISCUSSION_GROUP_ID: string;
  TELEGRAM_BOT_TOKEN: string;
  TELEGRAM_WEBHOOK_SECRET: string;
  X_CLIENT_ID: string;
  X_CLIENT_SECRET: string;
  X_REDIRECT_URI: string;
  ADMIN_SETUP_SECRET: string;
}
