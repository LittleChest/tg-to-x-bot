import { describe, expect, it } from "vitest";
import {
  classifyChannelPost,
  evaluatePostGroup,
  TG_BOT_API_MAX_FILE_BYTES,
  X_IMAGE_MAX_BYTES,
} from "../src/core/filter";
import type { TgMessage } from "../src/types/telegram";

const CHANNEL_ID = -1001234567890;

function baseMsg(overrides: Partial<TgMessage> = {}): TgMessage {
  return {
    message_id: 100,
    date: 1700000000,
    chat: { id: CHANNEL_ID, type: "channel", title: "Test Channel" },
    ...overrides,
  };
}

describe("filter & evaluatePostGroup", () => {
  it("skips forwarded messages, external_reply, polls, and stories", () => {
    expect(
      classifyChannelPost(
        baseMsg({
          text: "forwarded",
          forward_origin: {
            type: "channel",
            date: 1700000000,
            chat: { id: -100999, type: "channel" },
            message_id: 1,
          },
        }),
      ),
    ).toEqual({ skip: true, reason: "forwarded_message" });

    expect(
      classifyChannelPost(
        baseMsg({
          text: "replying to external",
          external_reply: {
            origin: { type: "user", date: 1700000000 },
          },
        }),
      ),
    ).toEqual({ skip: true, reason: "external_reply" });

    expect(
      classifyChannelPost(
        baseMsg({
          poll: { id: "p1", question: "Yes or No?" },
        }),
      ),
    ).toEqual({ skip: true, reason: "poll" });

    expect(
      classifyChannelPost(
        baseMsg({
          story: { id: 1 },
        }),
      ),
    ).toEqual({ skip: true, reason: "story" });
  });

  it("checks animation BEFORE document so Telegram GIFs are forwarded as animation", () => {
    const msg = baseMsg({
      caption: "Fun GIF",
      animation: {
        file_id: "anim_1",
        file_unique_id: "u_anim_1",
        width: 320,
        height: 240,
        duration: 3,
        mime_type: "video/mp4",
        file_size: 500_000,
      },
      // Telegram sets document alongside animation for backward compatibility
      document: {
        file_id: "anim_1",
        file_unique_id: "u_anim_1",
        mime_type: "video/mp4",
        file_size: 500_000,
      },
    });

    const evaluated = evaluatePostGroup([msg], CHANNEL_ID);
    expect(evaluated.skip).toBe(false);
    expect(evaluated.media).toHaveLength(1);
    expect(evaluated.media[0]?.kind).toBe("animation");
    expect(
      evaluated.warnings.some((w) => w.code === "UNSUPPORTED_ATTACHMENT_IGNORED"),
    ).toBe(false);
  });

  it("silently skips standalone unsupported types with no caption", () => {
    const sticker = baseMsg({ sticker: { file_id: "s1" } });
    expect(evaluatePostGroup([sticker], CHANNEL_ID).skip).toBe(true);

    const docOnly = baseMsg({
      document: { file_id: "d1", file_unique_id: "ud1", file_name: "spec.pdf" },
    });
    expect(evaluatePostGroup([docOnly], CHANNEL_ID).skip).toBe(true);

    const oversizedVideoOnly = baseMsg({
      video: {
        file_id: "v_big",
        file_unique_id: "uv_big",
        width: 1920,
        height: 1080,
        duration: 60,
        file_size: TG_BOT_API_MAX_FILE_BYTES + 1,
      },
    });
    expect(evaluatePostGroup([oversizedVideoOnly], CHANNEL_ID).skip).toBe(true);
  });

  it("keeps text and emits warning when PDF or >20MB video has a caption", () => {
    const docWithCaption = baseMsg({
      caption: "Here is the report summary",
      document: { file_id: "d1", file_unique_id: "ud1", file_name: "report.pdf" },
    });
    const res1 = evaluatePostGroup([docWithCaption], CHANNEL_ID);
    expect(res1.skip).toBe(false);
    expect(res1.media).toHaveLength(0);
    expect(res1.transformedText).toBe("Here is the report summary");
    expect(res1.warnings.map((w) => w.code)).toContain(
      "UNSUPPORTED_ATTACHMENT_IGNORED",
    );

    const bigVideoWithCaption = baseMsg({
      caption: "Full keynote video",
      video: {
        file_id: "v_big",
        file_unique_id: "uv_big",
        width: 1920,
        height: 1080,
        duration: 120,
        file_size: TG_BOT_API_MAX_FILE_BYTES + 1024,
      },
    });
    const res2 = evaluatePostGroup([bigVideoWithCaption], CHANNEL_ID);
    expect(res2.skip).toBe(false);
    expect(res2.media).toHaveLength(0);
    expect(res2.warnings.map((w) => w.code)).toContain("OVERSIZED_MEDIA_SKIPPED");
  });

  it("picks largest PhotoSize <= 5MB and emits PHOTO_DOWNSCALED warning", () => {
    const msg = baseMsg({
      photo: [
        { file_id: "p_small", file_unique_id: "u1", width: 320, height: 240, file_size: 20_000 },
        { file_id: "p_med", file_unique_id: "u2", width: 1280, height: 960, file_size: 2_000_000 },
        { file_id: "p_huge", file_unique_id: "u3", width: 4000, height: 3000, file_size: X_IMAGE_MAX_BYTES + 500 },
      ],
    });
    const res = evaluatePostGroup([msg], CHANNEL_ID);
    expect(res.skip).toBe(false);
    expect(res.media[0]?.fileId).toBe("p_med");
    expect(res.warnings.map((w) => w.code)).toContain("PHOTO_DOWNSCALED");
  });

  it("aggregates media_group albums in ascending message_id order and detects same-channel reply", () => {
    const items: TgMessage[] = [
      baseMsg({
        message_id: 202,
        media_group_id: "mg_42",
        photo: [{ file_id: "p2", file_unique_id: "up2", width: 800, height: 600, file_size: 1000 }],
      }),
      baseMsg({
        message_id: 201,
        media_group_id: "mg_42",
        caption: "Album caption",
        reply_to_message: baseMsg({ message_id: 150, text: "Parent post" }),
        photo: [{ file_id: "p1", file_unique_id: "up1", width: 800, height: 600, file_size: 1000 }],
      }),
    ];

    const res = evaluatePostGroup(items, CHANNEL_ID);
    expect(res.skip).toBe(false);
    expect(res.captionMessageId).toBe(201);
    expect(res.media.map((m) => m.fileId)).toEqual(["p1", "p2"]);
    expect(res.replyToChannelMessageId).toBe(150);
  });
});
