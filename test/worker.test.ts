import { describe, expect, it, vi } from "vitest";

vi.mock("cloudflare:workers", () => ({
  DurableObject: class {},
}));

import worker from "../src/index";
import type { Env } from "../src/types/env";

function createMockEnv(overrides: Partial<Env> = {}) {
  const stubCalls: Array<{ method: string; args: unknown[] }> = [];
  const fakeStub = {
    getXAuthStatus: vi.fn(async () => ({ connected: true, username: "mybotx" })),
    ingestChannelPost: vi.fn(async (msg: unknown) => {
      stubCalls.push({ method: "ingestChannelPost", args: [msg] });
    }),
    ingestEditedChannelPost: vi.fn(async (msg: unknown) => {
      stubCalls.push({ method: "ingestEditedChannelPost", args: [msg] });
    }),
    ingestDiscussionAutoForward: vi.fn(async (msg: unknown) => {
      stubCalls.push({ method: "ingestDiscussionAutoForward", args: [msg] });
    }),
    handleCallbackQuery: vi.fn(async (cb: unknown) => {
      stubCalls.push({ method: "handleCallbackQuery", args: [cb] });
    }),
    savePendingOAuthState: vi.fn(async (pending: unknown) => {
      stubCalls.push({ method: "savePendingOAuthState", args: [pending] });
    }),
    consumePendingOAuthState: vi.fn(async () => null),
    saveXAuth: vi.fn(async () => {}),
  };

  const env = {
    BOT_COORDINATOR: {
      idFromName: vi.fn(() => "default-id"),
      get: vi.fn(() => fakeStub),
    },
    TELEGRAM_CHANNEL_ID: "-1001111111111",
    TELEGRAM_DISCUSSION_GROUP_ID: "-1002222222222",
    TELEGRAM_BOT_TOKEN: "TEST_TOKEN",
    TELEGRAM_WEBHOOK_SECRET: "tg_secret_123",
    X_CLIENT_ID: "x_client_id_abc",
    X_CLIENT_SECRET: "x_client_secret_xyz",
    X_REDIRECT_URI: "https://bot.example.workers.dev/oauth/x/callback",
    ADMIN_SETUP_SECRET: "admin_secret_999",
    ...overrides,
  } as unknown as Env;

  return { env, fakeStub, stubCalls };
}

const dummyCtx = {} as ExecutionContext;

describe("Worker HTTP routes (src/index.ts)", () => {
  it("serves /health without leaking secrets", async () => {
    const { env } = createMockEnv();
    const res = await worker.fetch(
      new Request("https://bot.example.workers.dev/health"),
      env,
      dummyCtx,
    );
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({
      ok: true,
      xConnected: true,
      xUsername: "mybotx",
    });
  });

  it("rejects Telegram webhooks with missing or invalid secret token and routes valid channel_post", async () => {
    const { env, fakeStub } = createMockEnv();

    const badRes = await worker.fetch(
      new Request("https://bot.example.workers.dev/webhook/telegram", {
        method: "POST",
        headers: { "X-Telegram-Bot-Api-Secret-Token": "wrong" },
        body: JSON.stringify({ update_id: 1 }),
      }),
      env,
      dummyCtx,
    );
    expect(badRes.status).toBe(401);

    const goodRes = await worker.fetch(
      new Request("https://bot.example.workers.dev/webhook/telegram", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Bot-Api-Secret-Token": "tg_secret_123",
        },
        body: JSON.stringify({
          update_id: 2,
          channel_post: {
            message_id: 77,
            date: 1700000000,
            chat: { id: -1001111111111, type: "channel" },
            text: "Hello",
          },
        }),
      }),
      env,
      dummyCtx,
    );
    expect(goodRes.status).toBe(200);
    expect(fakeStub.ingestChannelPost).toHaveBeenCalledTimes(1);
  });

  it("protects /oauth/x/start with ADMIN_SETUP_SECRET and redirects to X OAuth 2.0 PKCE authorize URL", async () => {
    const { env, fakeStub } = createMockEnv();

    const unauth = await worker.fetch(
      new Request("https://bot.example.workers.dev/oauth/x/start"),
      env,
      dummyCtx,
    );
    expect(unauth.status).toBe(401);

    const authed = await worker.fetch(
      new Request(
        "https://bot.example.workers.dev/oauth/x/start?secret=admin_secret_999",
      ),
      env,
      dummyCtx,
    );
    expect(authed.status).toBe(302);
    const location = authed.headers.get("Location") ?? "";
    expect(location).toContain("https://x.com/i/oauth2/authorize?");
    expect(location).toContain("client_id=x_client_id_abc");
    expect(location).toContain("code_challenge_method=S256");
    expect(location).toContain("offline.access");
    expect(location).toContain("media");
    expect(fakeStub.savePendingOAuthState).toHaveBeenCalledTimes(1);
  });
});
