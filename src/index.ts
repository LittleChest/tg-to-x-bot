import { TelegramClient } from "./clients/telegram";
import {
  buildXAuthorizeUrl,
  generatePkcePair,
  XClient,
} from "./clients/x";
import { BotCoordinator } from "./durable-objects/bot-coordinator";
import type { Env } from "./types/env";
import type { TgUpdate } from "./types/telegram";

export { BotCoordinator };

function constantTimeEqual(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const bufA = enc.encode(a);
  const bufB = enc.encode(b);
  if (bufA.length !== bufB.length) {
    // Still iterate to keep timing roughly uniform
    let diff = 1;
    const len = Math.max(bufA.length, bufB.length);
    for (let i = 0; i < len; i++) {
      diff |= (bufA[i % Math.max(1, bufA.length)] ?? 0) ^ (bufB[i % Math.max(1, bufB.length)] ?? 0);
    }
    return diff === 0 && false;
  }
  let diff = 0;
  for (let i = 0; i < bufA.length; i++) {
    diff |= bufA[i]! ^ bufB[i]!;
  }
  return diff === 0;
}

function isAuthorizedAdmin(request: Request, url: URL, env: Env): boolean {
  if (!env.ADMIN_SETUP_SECRET) return false;
  const authHeader = request.headers.get("Authorization");
  if (authHeader?.startsWith("Bearer ")) {
    const token = authHeader.slice("Bearer ".length).trim();
    if (constantTimeEqual(token, env.ADMIN_SETUP_SECRET.trim())) {
      return true;
    }
  }
  const querySecret = url.searchParams.get("secret");
  if (querySecret && constantTimeEqual(querySecret.trim(), env.ADMIN_SETUP_SECRET.trim())) {
    return true;
  }
  return false;
}

function getCoordinatorStub(env: Env): DurableObjectStub<BotCoordinator> {
  const id = env.BOT_COORDINATOR.idFromName("default");
  return env.BOT_COORDINATOR.get(id);
}

function escapeHtml(str: string): string {
  return str
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function htmlPage(title: string, heading: string, body: string, status = 200): Response {
  const html = `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>${escapeHtml(title)}</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; max-width: 600px; margin: 4rem auto; padding: 0 1.25rem; line-height: 1.6; color: #111827; }
    .card { border: 1px solid #e5e7eb; border-radius: 12px; padding: 1.5rem; background: #f9fafb; }
    code { background: #e5e7eb; padding: 0.15rem 0.35rem; border-radius: 4px; }
  </style>
</head>
<body>
  <div class="card">
    <h1>${escapeHtml(heading)}</h1>
    <p>${body}</p>
  </div>
</body>
</html>`;
  return new Response(html, {
    status,
    headers: { "Content-Type": "text/html; charset=utf-8" },
  });
}

export default {
  async fetch(
    request: Request,
    env: Env,
    _ctx: ExecutionContext,
  ): Promise<Response> {
    const url = new URL(request.url);

    // 1. Health check (never leaks secrets)
    if (request.method === "GET" && url.pathname === "/health") {
      const stub = getCoordinatorStub(env);
      const xStatus = await stub.getXAuthStatus();
      return Response.json({
        ok: true,
        xConnected: xStatus.connected,
        ...(xStatus.username ? { xUsername: xStatus.username } : {}),
      });
    }

    // 2. Telegram Webhook endpoint
    if (request.method === "POST" && url.pathname === "/webhook/telegram") {
      const incomingSecret = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
      if (
        !env.TELEGRAM_WEBHOOK_SECRET ||
        !incomingSecret ||
        !constantTimeEqual(incomingSecret, env.TELEGRAM_WEBHOOK_SECRET)
      ) {
        return new Response("Unauthorized", { status: 401 });
      }

      let update: TgUpdate;
      try {
        update = (await request.json()) as TgUpdate;
      } catch {
        return new Response("Bad Request", { status: 400 });
      }

      const channelId = Number(env.TELEGRAM_CHANNEL_ID);
      const discussionGroupId = Number(env.TELEGRAM_DISCUSSION_GROUP_ID);
      const stub = getCoordinatorStub(env);

      if (update.channel_post && update.channel_post.chat.id === channelId) {
        await stub.ingestChannelPost(update.channel_post);
      } else if (
        update.edited_channel_post &&
        update.edited_channel_post.chat.id === channelId
      ) {
        await stub.ingestEditedChannelPost(update.edited_channel_post);
      } else if (
        update.message &&
        update.message.chat.id === discussionGroupId &&
        update.message.is_automatic_forward
      ) {
        await stub.ingestDiscussionAutoForward(update.message);
      } else if (update.callback_query) {
        await stub.handleCallbackQuery(update.callback_query);
      }

      return Response.json({ ok: true });
    }

    // 3. X OAuth 2.0 PKCE start (admin protected)
    if (request.method === "GET" && url.pathname === "/oauth/x/start") {
      if (!isAuthorizedAdmin(request, url, env)) {
        return new Response("Unauthorized", { status: 401 });
      }

      const redirectUri = env.X_REDIRECT_URI || `${url.origin}/oauth/x/callback`;
      const pkce = await generatePkcePair();
      const stub = getCoordinatorStub(env);
      await stub.savePendingOAuthState({
        state: pkce.state,
        codeVerifier: pkce.codeVerifier,
        createdAt: Date.now(),
      });

      const authorizeUrl = buildXAuthorizeUrl({
        clientId: env.X_CLIENT_ID,
        redirectUri,
        state: pkce.state,
        codeChallenge: pkce.codeChallenge,
      });

      return Response.redirect(authorizeUrl, 302);
    }

    // 4. X OAuth 2.0 PKCE callback
    if (request.method === "GET" && url.pathname === "/oauth/x/callback") {
      const error = url.searchParams.get("error");
      if (error) {
        const desc = url.searchParams.get("error_description") ?? error;
        return htmlPage(
          "X 授权失败",
          "X OAuth 授权失败",
          `错误信息：<code>${escapeHtml(desc)}</code>`,
          400,
        );
      }

      const code = url.searchParams.get("code");
      const state = url.searchParams.get("state");
      if (!code || !state) {
        return htmlPage(
          "参数缺失",
          "缺少 code 或 state 参数",
          "请重新从 <code>/oauth/x/start</code> 发起授权流程。",
          400,
        );
      }

      const stub = getCoordinatorStub(env);
      const pending = await stub.consumePendingOAuthState(state);
      if (!pending) {
        return htmlPage(
          "状态无效",
          "OAuth state 无效或已过期",
          "请重新从 <code>/oauth/x/start</code> 发起授权流程。",
          400,
        );
      }

      const redirectUri = env.X_REDIRECT_URI || `${url.origin}/oauth/x/callback`;
      const xClient = new XClient();
      const tokenResp = await xClient.exchangeCodeForToken({
        clientId: env.X_CLIENT_ID,
        clientSecret: env.X_CLIENT_SECRET,
        code,
        redirectUri,
        codeVerifier: pending.codeVerifier,
      });

      if (!tokenResp.refresh_token) {
        return htmlPage(
          "缺少离线权限",
          "未获得 refresh_token",
          "请确保 X Developer Console 允许 <code>offline.access</code> 权限并重新授权。",
          400,
        );
      }

      const me = await xClient.getMe(tokenResp.access_token);
      await stub.saveXAuth({
        accessToken: tokenResp.access_token,
        refreshToken: tokenResp.refresh_token,
        expiresAt: Date.now() + tokenResp.expires_in * 1000,
        username: me.username,
        userId: me.id,
        scope: tokenResp.scope,
      });

      return htmlPage(
        "X 授权成功",
        "X OAuth 2.0 授权成功",
        `已绑定 X 账号 <strong>@${escapeHtml(me.username)}</strong>，Token 已安全存入 Durable Object SQLite 并会自动续期。现在可以关闭此页面。`,
      );
    }

    // 5. One-click Telegram webhook registration (admin protected)
    if (request.method === "POST" && url.pathname === "/admin/setup-webhook") {
      if (!isAuthorizedAdmin(request, url, env)) {
        return new Response("Unauthorized", { status: 401 });
      }

      let customUrl: string | undefined;
      let dropPendingUpdates = false;
      try {
        const body = (await request.json()) as {
          url?: string;
          drop_pending_updates?: boolean;
        };
        customUrl = body.url;
        dropPendingUpdates = Boolean(body.drop_pending_updates);
      } catch {
        // Empty JSON body is fine
      }

      const webhookUrl = customUrl || `${url.origin}/webhook/telegram`;
      const telegram = new TelegramClient(env.TELEGRAM_BOT_TOKEN);
      await telegram.setWebhook({
        url: webhookUrl,
        secretToken: env.TELEGRAM_WEBHOOK_SECRET,
        allowedUpdates: [
          "channel_post",
          "edited_channel_post",
          "message",
          "callback_query",
        ],
        dropPendingUpdates,
      });

      return Response.json({
        ok: true,
        webhookUrl,
        allowedUpdates: [
          "channel_post",
          "edited_channel_post",
          "message",
          "callback_query",
        ],
      });
    }

    return new Response("Not Found", { status: 404 });
  },
} satisfies ExportedHandler<Env>;
