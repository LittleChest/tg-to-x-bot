import { DatabaseSync } from "node:sqlite";
import { describe, expect, it } from "vitest";
import { TelegramClient } from "../src/clients/telegram";
import { XClient } from "../src/clients/x";
import { CoordinatorService } from "../src/durable-objects/coordinator-service";
import type { CoordinatorRuntime, SqlRow } from "../src/durable-objects/storage";
import type { TgCallbackQuery, TgMessage } from "../src/types/telegram";

const CHANNEL_ID = -1001111111111;
const DISCUSSION_ID = -1002222222222;
const ADMIN_USER_ID = 9001;
const NORMAL_USER_ID = 9002;

interface RecordedCall {
  url: string;
  method: string;
  body?: unknown;
  headers: Record<string, string>;
}

function createTestHarness() {
  const db = new DatabaseSync(":memory:");
  let currentTime = 1_700_000_000_000;
  let scheduledAlarm: number | null = null;
  const pendingTasks: Promise<unknown>[] = [];
  const calls: RecordedCall[] = [];
  let nextTgMsgId = 8000;
  let nextTweetId = 100001;
  let nextMediaId = 500001;
  let statusPollCount = 0;
  let failOnTweetIndex: number | null = null;
  let tweetCallCount = 0;

  const runtime: CoordinatorRuntime = {
    sql: {
      exec(query: string, ...bindings: unknown[]) {
        const trimmed = query.trim().toUpperCase();
        const stmt = db.prepare(query);
        const sqlBindings = bindings.map((b) =>
          b === undefined ? null : (b as string | number | null | Uint8Array),
        );
        if (trimmed.startsWith("SELECT")) {
          const rows = stmt.all(...sqlBindings) as SqlRow[];
          return { toArray: () => rows };
        }
        stmt.run(...sqlBindings);
        return { toArray: () => [] };
      },
    },
    async setAlarm(ts: number) {
      scheduledAlarm = ts;
    },
    waitUntil(p: Promise<unknown>) {
      pendingTasks.push(p);
    },
    now: () => currentTime,
  };

  const mockFetch: typeof fetch = async (input, init) => {
    const url =
      typeof input === "string"
        ? input
        : "url" in input
          ? input.url
          : String(input);
    const method = init?.method ?? "GET";
    const headers: Record<string, string> = {};
    if (init?.headers) {
      const h = new Headers(init.headers);
      h.forEach((v, k) => {
        headers[k.toLowerCase()] = v;
      });
    }

    let parsedBody: unknown = undefined;
    if (typeof init?.body === "string") {
      try {
        parsedBody = JSON.parse(init.body);
      } catch {
        parsedBody = init.body;
      }
    } else if (init?.body instanceof FormData) {
      const obj: Record<string, unknown> = {};
      init.body.forEach((v, k) => {
        const val: unknown = v;
        if (typeof val === "string") {
          obj[k] = val;
        } else if (val && typeof val === "object" && "size" in val && "type" in val) {
          obj[k] = `<Blob size=${String((val as { size: number }).size)} type=${String((val as { type: string }).type)}>`;
        } else {
          obj[k] = String(val);
        }
      });
      parsedBody = obj;
    }

    calls.push({ url, method, body: parsedBody, headers });

    // --- Telegram API mocks ---
    if (url.startsWith("https://api.telegram.org/botTEST_TOKEN/")) {
      const tgMethod = url.split("/").pop()!;
      const body = (parsedBody ?? {}) as Record<string, unknown>;

      if (tgMethod === "sendMessage") {
        const msgId = nextTgMsgId++;
        return Response.json({
          ok: true,
          result: {
            message_id: msgId,
            date: Math.floor(currentTime / 1000),
            chat: { id: body.chat_id, type: "supergroup" },
            text: body.text,
          },
        });
      }
      if (tgMethod === "editMessageText" || tgMethod === "editMessageCaption") {
        return Response.json({
          ok: true,
          result: {
            message_id: body.message_id,
            date: Math.floor(currentTime / 1000),
            chat: { id: body.chat_id, type: "channel" },
            text: body.text,
            caption: body.caption,
          },
        });
      }
      if (tgMethod === "deleteMessage" || tgMethod === "answerCallbackQuery") {
        return Response.json({ ok: true, result: true });
      }
      if (tgMethod === "getChatMember") {
        const uid = body.user_id as number;
        return Response.json({
          ok: true,
          result: {
            status: uid === ADMIN_USER_ID ? "administrator" : "member",
            user: { id: uid, is_bot: false, first_name: "Test" },
          },
        });
      }
      if (tgMethod === "getFile") {
        const fileId = String(body.file_id);
        const ext = fileId.startsWith("vid") ? "mp4" : "jpg";
        return Response.json({
          ok: true,
          result: {
            file_id: fileId,
            file_unique_id: `u_${fileId}`,
            file_size: 1024,
            file_path: `files/${fileId}.${ext}`,
          },
        });
      }
    }

    if (url.startsWith("https://api.telegram.org/file/botTEST_TOKEN/")) {
      return new Response(new Uint8Array(1024).fill(7), {
        status: 200,
        headers: { "content-length": "1024" },
      });
    }

    // --- X API v2 mocks ---
    if (url === "https://api.x.com/2/oauth2/token") {
      return Response.json({
        token_type: "bearer",
        expires_in: 7200,
        access_token: "refreshed_access_token",
        refresh_token: "rotated_refresh_token",
        scope: "tweet.read tweet.write users.read media offline.access",
      });
    }
    if (url === "https://api.x.com/2/media/upload") {
      return Response.json({ data: { id: String(nextMediaId++) } });
    }
    if (url === "https://api.x.com/2/media/upload/initialize") {
      return Response.json({ data: { id: String(nextMediaId++) } });
    }
    if (/^https:\/\/api\.x\.com\/2\/media\/upload\/\d+\/append$/.test(url)) {
      return new Response(null, { status: 204 });
    }
    if (/^https:\/\/api\.x\.com\/2\/media\/upload\/\d+\/finalize$/.test(url)) {
      statusPollCount = 0;
      return Response.json({
        data: {
          id: url.split("/")[5],
          processing_info: { state: "pending", check_after_secs: 1 },
        },
      });
    }
    if (url.startsWith("https://api.x.com/2/media/upload?command=STATUS")) {
      statusPollCount++;
      return Response.json({
        data: {
          id: "500001",
          processing_info:
            statusPollCount >= 2
              ? { state: "succeeded" }
              : { state: "in_progress", check_after_secs: 1 },
        },
      });
    }
    if (url === "https://api.x.com/2/tweets" && method === "POST") {
      const idx = tweetCallCount++;
      if (failOnTweetIndex !== null && idx === failOnTweetIndex) {
        return new Response('{"title":"Too Many Requests","status":429}', {
          status: 429,
        });
      }
      const id = String(nextTweetId++);
      const body = (parsedBody ?? {}) as { text?: string };
      return Response.json({ data: { id, text: body.text ?? "" } }, { status: 201 });
    }
    if (url.startsWith("https://api.x.com/2/tweets/") && method === "DELETE") {
      return Response.json({ data: { deleted: true } });
    }

    throw new Error(`Unhandled mock fetch: ${method} ${url}`);
  };

  const telegram = new TelegramClient("TEST_TOKEN", mockFetch);
  const xClient = new XClient(mockFetch, async () => {});

  const service = new CoordinatorService(
    runtime,
    {
      channelId: CHANNEL_ID,
      discussionGroupId: DISCUSSION_ID,
      xClientId: "test_client_id",
      xClientSecret: "test_client_secret",
    },
    telegram,
    xClient,
  );

  // Seed connected X OAuth token
  service.saveXAuth({
    accessToken: "initial_access_token",
    refreshToken: "initial_refresh_token",
    expiresAt: currentTime + 3600_000,
    username: "mychannelx",
    userId: "42",
  });

  const advanceAndFlushAlarm = async (ms: number) => {
    currentTime += ms;
    await service.processPendingAlarms();
  };

  const flushTasks = async () => {
    while (pendingTasks.length > 0) {
      const batch = pendingTasks.splice(0);
      await Promise.all(batch);
    }
  };

  return {
    service,
    calls,
    getScheduledAlarm: () => scheduledAlarm,
    setTime: (t: number) => {
      currentTime = t;
    },
    setFailOnTweetIndex: (idx: number | null) => {
      failOnTweetIndex = idx;
      tweetCallCount = 0;
    },
    advanceAndFlushAlarm,
    flushTasks,
  };
}

function channelPost(overrides: Partial<TgMessage>): TgMessage {
  return {
    message_id: 100,
    date: 1700000000,
    chat: { id: CHANNEL_ID, type: "channel" },
    ...overrides,
  };
}

function discussionAutoForward(
  discussionMsgId: number,
  channelMsgId: number,
): TgMessage {
  return {
    message_id: discussionMsgId,
    date: 1700000001,
    chat: { id: DISCUSSION_ID, type: "supergroup" },
    is_automatic_forward: true,
    sender_chat: { id: CHANNEL_ID, type: "channel" },
    forward_origin: {
      type: "channel",
      date: 1700000000,
      chat: { id: CHANNEL_ID, type: "channel" },
      message_id: channelMsgId,
    },
  };
}

function callbackFrom(userId: number, data: string): TgCallbackQuery {
  return {
    id: `cb_${userId}_${data}`,
    from: { id: userId, is_bot: false, first_name: "User" },
    chat_instance: "inst",
    data,
  };
}

describe("CoordinatorService end-to-end workflows", () => {
  it("handles out-of-order discussion forward -> single button -> admin click -> X post -> delete button -> channel footer -> ignores self-edit", async () => {
    const h = createTestHarness();

    // Discussion auto-forward arrives BEFORE channel_post
    await h.service.ingestDiscussionAutoForward(discussionAutoForward(5001, 101));
    await h.service.ingestChannelPost(
      channelPost({
        message_id: 101,
        text: "你好 @someone 请看官网",
        entities: [
          { type: "mention", offset: 3, length: 8 },
          { type: "text_link", offset: 14, length: 2, url: "https://example.com" },
        ],
      }),
    );

    await h.advanceAndFlushAlarm(1000);

    const sendCalls = h.calls.filter((c) => c.url.endsWith("/sendMessage"));
    expect(sendCalls).toHaveLength(1);
    const sendBody = sendCalls[0]!.body as Record<string, unknown>;
    expect(sendBody.chat_id).toBe(DISCUSSION_ID);
    expect(sendBody.text).toContain("⚠️ 注意事项：");
    expect(sendBody.reply_markup).toEqual({
      inline_keyboard: [[{ text: "转发到 X", callback_data: "fwd:msg:101" }]],
    });

    // Non-admin click must be rejected
    await h.service.handleCallbackQuery(callbackFrom(NORMAL_USER_ID, "fwd:msg:101"));
    await h.flushTasks();
    expect(h.calls.filter((c) => c.url === "https://api.x.com/2/tweets")).toHaveLength(0);

    // Admin clicks twice concurrently -> only ONE tweet created
    await h.service.handleCallbackQuery(callbackFrom(ADMIN_USER_ID, "fwd:msg:101"));
    await h.service.handleCallbackQuery(callbackFrom(ADMIN_USER_ID, "fwd:msg:101"));
    await h.flushTasks();

    const tweetCalls = h.calls.filter((c) => c.url === "https://api.x.com/2/tweets");
    expect(tweetCalls).toHaveLength(1);
    expect((tweetCalls[0]!.body as { text: string }).text).toBe(
      "你好 @ someone 请看官网（https://example.com）",
    );

    // Button deleted
    const deleteCalls = h.calls.filter((c) => c.url.endsWith("/deleteMessage"));
    expect(deleteCalls).toHaveLength(1);
    expect(deleteCalls[0]!.body).toEqual({ chat_id: DISCUSSION_ID, message_id: 8000 });

    // Channel post edited with bold link footer & link_preview_options pointing to original URL
    const editCalls = h.calls.filter((c) => c.url.endsWith("/editMessageText"));
    expect(editCalls).toHaveLength(1);
    const editBody = editCalls[0]!.body as Record<string, unknown>;
    expect(editBody.chat_id).toBe(CHANNEL_ID);
    expect(editBody.message_id).toBe(101);
    expect(editBody.text).toBe("你好 @someone 请看官网\n\n在 X 上查看");

    // Bot's own edit triggers edited_channel_post webhook -> MUST be ignored by self-edit guard!
    await h.service.ingestEditedChannelPost(
      channelPost({
        message_id: 101,
        text: editBody.text as string,
        entities: editBody.entities as TgMessage["entities"],
        edit_date: 1700000010,
      }),
    );
    expect(h.calls.filter((c) => c.url.endsWith("/sendMessage"))).toHaveLength(1);
  });

  it("aggregates a 5-photo media group into one button and publishes a 2-tweet thread with (1/2) and (2/2)", async () => {
    const h = createTestHarness();

    for (let i = 1; i <= 5; i++) {
      await h.service.ingestChannelPost(
        channelPost({
          message_id: 200 + i,
          media_group_id: "album_99",
          ...(i === 1 ? { caption: "五张照片相册" } : {}),
          photo: [
            {
              file_id: `photo_${i}`,
              file_unique_id: `uphoto_${i}`,
              width: 1000,
              height: 800,
              file_size: 100_000,
            },
          ],
        }),
      );
      await h.service.ingestDiscussionAutoForward(
        discussionAutoForward(6000 + i, 200 + i),
      );
    }

    await h.advanceAndFlushAlarm(2000);

    // Only ONE button sent in discussion group
    const sendCalls = h.calls.filter((c) => c.url.endsWith("/sendMessage"));
    expect(sendCalls).toHaveLength(1);
    expect(sendCalls[0]!.body).toMatchObject({
      reply_parameters: { message_id: 6001 },
      reply_markup: {
        inline_keyboard: [
          [{ text: "转发到 X", callback_data: "fwd:mg:album_99" }],
        ],
      },
    });

    await h.service.handleCallbackQuery(
      callbackFrom(ADMIN_USER_ID, "fwd:mg:album_99"),
    );
    await h.flushTasks();

    const uploadCalls = h.calls.filter(
      (c) => c.url === "https://api.x.com/2/media/upload",
    );
    expect(uploadCalls).toHaveLength(5);

    const tweetCalls = h.calls.filter((c) => c.url === "https://api.x.com/2/tweets");
    expect(tweetCalls).toHaveLength(2);
    expect(tweetCalls[0]!.body).toMatchObject({
      text: "五张照片相册 (1/2)",
      media: { media_ids: ["500001", "500002", "500003", "500004"] },
    });
    expect(tweetCalls[1]!.body).toMatchObject({
      text: "(2/2)",
      media: { media_ids: ["500005"] },
      reply: { in_reply_to_tweet_id: "100001" },
    });

    // Channel album caption edited on item 201 pointing to first tweet
    const captionEdits = h.calls.filter((c) =>
      c.url.endsWith("/editMessageCaption"),
    );
    expect(captionEdits).toHaveLength(1);
    expect(captionEdits[0]!.body).toMatchObject({
      chat_id: CHANNEL_ID,
      message_id: 201,
      caption: "五张照片相册\n\n在 X 上查看",
    });
  });

  it("handles pre-forward edits, post-forward edit resync (delete & repost), and same-channel reply linking", async () => {
    const h = createTestHarness();

    await h.service.ingestChannelPost(
      channelPost({ message_id: 301, text: "初稿内容" }),
    );
    await h.service.ingestDiscussionAutoForward(discussionAutoForward(7001, 301));
    await h.advanceAndFlushAlarm(1000);

    // Edit BEFORE forwarding -> should update button message & forward latest text
    await h.service.ingestEditedChannelPost(
      channelPost({ message_id: 301, text: "转发前已修改的内容", edit_date: 1700000020 }),
    );

    await h.service.handleCallbackQuery(callbackFrom(ADMIN_USER_ID, "fwd:msg:301"));
    await h.flushTasks();

    let tweetCalls = h.calls.filter((c) => c.url === "https://api.x.com/2/tweets");
    expect(tweetCalls).toHaveLength(1);
    expect((tweetCalls[0]!.body as { text: string }).text).toBe("转发前已修改的内容");

    // Edit AFTER forwarding (keeping the footer link as Telegram users typically do)
    await h.service.ingestEditedChannelPost(
      channelPost({
        message_id: 301,
        text: "转发后再次订正的内容\n\n在 X 上查看",
        entities: [
          { type: "bold", offset: 12, length: 7 },
          {
            type: "text_link",
            offset: 12,
            length: 7,
            url: "https://x.com/mychannelx/status/100001",
          },
        ],
        edit_date: 1700000050,
      }),
    );

    const resyncSends = h.calls.filter(
      (c) =>
        c.url.endsWith("/sendMessage") &&
        JSON.stringify(c.body).includes("resync:msg:301"),
    );
    expect(resyncSends).toHaveLength(1);

    // Admin clicks resync -> deletes old tweet 100001, posts clean text without footer -> tweet 100002
    await h.service.handleCallbackQuery(callbackFrom(ADMIN_USER_ID, "resync:msg:301"));
    await h.flushTasks();

    const xDeletes = h.calls.filter(
      (c) =>
        c.method === "DELETE" && c.url === "https://api.x.com/2/tweets/100001",
    );
    expect(xDeletes).toHaveLength(1);

    tweetCalls = h.calls.filter((c) => c.url === "https://api.x.com/2/tweets");
    expect(tweetCalls).toHaveLength(2);
    expect((tweetCalls[1]!.body as { text: string }).text).toBe(
      "转发后再次订正的内容",
    );

    // Now post a follow-up in the same channel replying to 301 -> should reply to tweet 100002
    await h.service.ingestChannelPost(
      channelPost({
        message_id: 302,
        text: "补充说明",
        reply_to_message: channelPost({ message_id: 301, text: "转发后再次订正的内容" }),
      }),
    );
    await h.service.ingestDiscussionAutoForward(discussionAutoForward(7002, 302));
    await h.advanceAndFlushAlarm(1000);
    await h.service.handleCallbackQuery(callbackFrom(ADMIN_USER_ID, "fwd:msg:302"));
    await h.flushTasks();

    tweetCalls = h.calls.filter((c) => c.url === "https://api.x.com/2/tweets");
    expect(tweetCalls[2]!.body).toMatchObject({
      text: "补充说明",
      reply: { in_reply_to_tweet_id: "100002" },
    });
  });

  it("uploads video via v2 chunked endpoints + STATUS polling and refreshes expired OAuth2 token atomically", async () => {
    const h = createTestHarness();

    // Expire current access token so refresh is triggered
    h.service.saveXAuth({
      accessToken: "expired_token",
      refreshToken: "old_refresh_token",
      expiresAt: 1_700_000_000_000 + 60_000, // within 5-min refresh buffer
      username: "mychannelx",
      userId: "42",
    });

    await h.service.ingestChannelPost(
      channelPost({
        message_id: 401,
        caption: "视频演示",
        video: {
          file_id: "vid_1",
          file_unique_id: "uvid_1",
          width: 1280,
          height: 720,
          duration: 10,
          mime_type: "video/mp4",
          file_size: 1024,
        },
      }),
    );
    await h.service.ingestDiscussionAutoForward(discussionAutoForward(8101, 401));
    await h.advanceAndFlushAlarm(1000);

    await h.service.handleCallbackQuery(callbackFrom(ADMIN_USER_ID, "fwd:msg:401"));
    await h.flushTasks();

    // Token was refreshed and rotated in SQLite
    expect(h.service.getStoredXAuth()?.accessToken).toBe("refreshed_access_token");
    expect(h.service.getStoredXAuth()?.refreshToken).toBe("rotated_refresh_token");

    // Chunked v2 paths invoked in order
    const xUrls = h.calls
      .filter((c) => c.url.startsWith("https://api.x.com/"))
      .map((c) => `${c.method} ${c.url.replace("https://api.x.com", "")}`);
    expect(xUrls).toContain("POST /2/oauth2/token");
    expect(xUrls).toContain("POST /2/media/upload/initialize");
    expect(xUrls).toContain("POST /2/media/upload/500001/append");
    expect(xUrls).toContain("POST /2/media/upload/500001/finalize");
    expect(xUrls).toContain("GET /2/media/upload?command=STATUS&media_id=500001");
    expect(xUrls).toContain("POST /2/tweets");
  });

  it("silently skips polls, forwarded messages, and external replies without sending any discussion button", async () => {
    const h = createTestHarness();

    await h.service.ingestChannelPost(
      channelPost({ message_id: 501, poll: { id: "p1" } }),
    );
    await h.service.ingestDiscussionAutoForward(discussionAutoForward(9101, 501));

    await h.service.ingestChannelPost(
      channelPost({
        message_id: 502,
        text: "fwd",
        forward_origin: { type: "user", date: 1700000000 },
      }),
    );
    await h.service.ingestDiscussionAutoForward(discussionAutoForward(9102, 502));

    await h.service.ingestChannelPost(
      channelPost({
        message_id: 503,
        text: "ext",
        external_reply: { origin: { type: "user", date: 1700000000 } },
      }),
    );
    await h.service.ingestDiscussionAutoForward(discussionAutoForward(9103, 503));

    await h.advanceAndFlushAlarm(2000);
    expect(h.calls.filter((c) => c.url.endsWith("/sendMessage"))).toHaveLength(0);
  });

  it("rolls back partially created tweets on mid-thread failure and keeps button retryable", async () => {
    const h = createTestHarness();
    h.setFailOnTweetIndex(1); // fail on second tweet of a 2-tweet thread

    await h.service.ingestChannelPost(
      channelPost({
        message_id: 601,
        text: "测".repeat(200), // > 280 weighted chars -> 2 tweets
      }),
    );
    await h.service.ingestDiscussionAutoForward(discussionAutoForward(9201, 601));
    await h.advanceAndFlushAlarm(1000);

    await h.service.handleCallbackQuery(callbackFrom(ADMIN_USER_ID, "fwd:msg:601"));
    await h.flushTasks();

    // First tweet (100001) should have been rolled back via DELETE
    const rollbacks = h.calls.filter(
      (c) =>
        c.method === "DELETE" && c.url === "https://api.x.com/2/tweets/100001",
    );
    expect(rollbacks).toHaveLength(1);

    // Button message edited with error details and retryable button preserved
    const errEdits = h.calls.filter(
      (c) =>
        c.url.endsWith("/editMessageText") &&
        JSON.stringify(c.body).includes("失败"),
    );
    expect(errEdits).toHaveLength(1);

    // Clear failure and retry -> succeeds!
    h.setFailOnTweetIndex(null);
    await h.service.handleCallbackQuery(callbackFrom(ADMIN_USER_ID, "fwd:msg:601"));
    await h.flushTasks();
    expect(h.calls.filter((c) => c.url.endsWith("/deleteMessage"))).toHaveLength(1);
  });
});
