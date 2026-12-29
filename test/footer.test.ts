import { describe, expect, it } from "vitest";
import {
  buildChannelFooterEdit,
  computeNormalizedContentHash,
  FOOTER_LABEL,
  stripBotFooter,
  TG_MAX_CAPTION_LENGTH,
} from "../src/core/footer";
import type { TgMessage } from "../src/types/telegram";

const CHANNEL_ID = -1001234567890;

describe("footer editing, stripping, and self-edit hash guard", () => {
  it("appends bold text_link with exact UTF-16 offset after emoji and disables unwanted X link preview", () => {
    const msg: TgMessage = {
      message_id: 10,
      date: 1700000000,
      chat: { id: CHANNEL_ID, type: "channel" },
      text: "🚀 新版本发布",
      entities: [{ type: "bold", offset: 3, length: 5 }],
    };

    const xUrl = "https://x.com/mybot/status/123456789";
    const plan = buildChannelFooterEdit(msg, xUrl);
    expect(plan.ok).toBe(true);
    if (!plan.ok || plan.method !== "editMessageText") throw new Error("unexpected");

    expect(plan.text).toBe(`🚀 新版本发布\n\n${FOOTER_LABEL}`);
    // UTF-16 length of "🚀 新版本发布\n\n" = 2 + 1 + 5 + 2 = 10
    const expectedOffset = "🚀 新版本发布\n\n".length;
    expect(plan.entities).toEqual([
      { type: "bold", offset: 3, length: 5 },
      { type: "bold", offset: expectedOffset, length: FOOTER_LABEL.length },
      {
        type: "text_link",
        offset: expectedOffset,
        length: FOOTER_LABEL.length,
        url: xUrl,
      },
    ]);
    expect(plan.linkPreviewOptions).toEqual({ is_disabled: true });
  });

  it("preserves original URL preview when message already contains a link", () => {
    const msg: TgMessage = {
      message_id: 11,
      date: 1700000000,
      chat: { id: CHANNEL_ID, type: "channel" },
      text: "查看文档 https://cloudflare.com",
      entities: [{ type: "url", offset: 5, length: 22 }],
    };

    const plan = buildChannelFooterEdit(msg, "https://x.com/mybot/status/999");
    expect(plan.ok).toBe(true);
    if (!plan.ok || plan.method !== "editMessageText") throw new Error("unexpected");
    expect(plan.linkPreviewOptions).toEqual({ url: "https://cloudflare.com" });
  });

  it("supports captionless photos and preserves show_caption_above_media", () => {
    const msg: TgMessage = {
      message_id: 12,
      date: 1700000000,
      chat: { id: CHANNEL_ID, type: "channel" },
      photo: [{ file_id: "p1", file_unique_id: "up1", width: 800, height: 600 }],
      show_caption_above_media: true,
    };

    const xUrl = "https://x.com/mybot/status/777";
    const plan = buildChannelFooterEdit(msg, xUrl);
    expect(plan.ok).toBe(true);
    if (!plan.ok || plan.method !== "editMessageCaption") throw new Error("unexpected");
    expect(plan.caption).toBe(FOOTER_LABEL);
    expect(plan.showCaptionAboveMedia).toBe(true);
    expect(plan.captionEntities).toEqual([
      { type: "bold", offset: 0, length: FOOTER_LABEL.length },
      { type: "text_link", offset: 0, length: FOOTER_LABEL.length, url: xUrl },
    ]);
  });

  it("returns EXCEEDS_LIMIT when caption + footer exceeds 1024 chars", () => {
    const msg: TgMessage = {
      message_id: 13,
      date: 1700000000,
      chat: { id: CHANNEL_ID, type: "channel" },
      photo: [{ file_id: "p1", file_unique_id: "up1", width: 800, height: 600 }],
      caption: "a".repeat(TG_MAX_CAPTION_LENGTH - 2),
    };

    const plan = buildChannelFooterEdit(msg, "https://x.com/mybot/status/888");
    expect(plan.ok).toBe(false);
    if (!plan.ok) {
      expect(plan.reason).toBe("EXCEEDS_LIMIT");
    }
  });

  it("strips previous bot footer cleanly and produces identical normalized hash for self-edit guard", async () => {
    const original: TgMessage = {
      message_id: 14,
      date: 1700000000,
      chat: { id: CHANNEL_ID, type: "channel" },
      text: "原始频道公告内容",
      entities: [{ type: "italic", offset: 0, length: 4 }],
    };

    const xUrl = "https://x.com/mybot/status/111";
    const editPlan = buildChannelFooterEdit(original, xUrl);
    if (!editPlan.ok || editPlan.method !== "editMessageText") {
      throw new Error("unexpected");
    }

    const afterBotEdit: TgMessage = {
      ...original,
      text: editPlan.text,
      entities: editPlan.entities,
      edit_date: 1700000010,
    };

    const stripped = stripBotFooter(afterBotEdit.text!, afterBotEdit.entities, xUrl);
    expect(stripped.hadFooter).toBe(true);
    expect(stripped.text).toBe(original.text);
    expect(stripped.entities).toEqual(original.entities);

    const hashBefore = await computeNormalizedContentHash([original]);
    const hashAfterBotEdit = await computeNormalizedContentHash([afterBotEdit], xUrl);
    expect(hashAfterBotEdit).toBe(hashBefore);

    // Real user edit changes the hash
    const afterUserEdit: TgMessage = {
      ...afterBotEdit,
      text: afterBotEdit.text!.replace("公告", "重要公告"),
      entities: [
        { type: "italic", offset: 0, length: 4 },
        {
          type: "bold",
          offset: "原始频道重要公告内容\n\n".length,
          length: FOOTER_LABEL.length,
        },
        {
          type: "text_link",
          offset: "原始频道重要公告内容\n\n".length,
          length: FOOTER_LABEL.length,
          url: xUrl,
        },
      ],
    };
    const hashAfterUserEdit = await computeNormalizedContentHash([afterUserEdit], xUrl);
    expect(hashAfterUserEdit).not.toBe(hashBefore);

    // Re-appending a new URL replaces the old footer instead of stacking two
    const replacedPlan = buildChannelFooterEdit(
      afterUserEdit,
      "https://x.com/mybot/status/222",
      xUrl,
    );
    expect(replacedPlan.ok).toBe(true);
    if (replacedPlan.ok && replacedPlan.method === "editMessageText") {
      expect(replacedPlan.text).toBe(`原始频道重要公告内容\n\n${FOOTER_LABEL}`);
    }
  });
});
