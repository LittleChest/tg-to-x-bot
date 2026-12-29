import { describe, expect, it } from "vitest";
import {
  formatConfirmationMessage,
  transformTelegramTextForX,
} from "../src/core/transformer";
import type { TgMessageEntity } from "../src/types/telegram";

describe("transformTelegramTextForX", () => {
  it("converts @mentions to '@ username' without corrupting emails or URLs", () => {
    const raw =
      "Hello @alice, contact dev@example.com or visit https://example.com/@bob and @charlie_99";
    const entities: TgMessageEntity[] = [
      { type: "mention", offset: 6, length: 6 }, // @alice
      { type: "email", offset: 22, length: 15 }, // dev@example.com
      { type: "url", offset: 47, length: 24 }, // https://example.com/@bob
    ];

    const res = transformTelegramTextForX(raw, entities);
    expect(res.text).toBe(
      "Hello @ alice, contact dev@example.com or visit https://example.com/@bob and @ charlie_99",
    );
    expect(res.warnings.map((w) => w.code)).toContain("MENTION_ESCAPED");
  });

  it("converts text_link entities to 文本（链接） and escapes mentions inside link labels", () => {
    const raw = "阅读官方文档或联系@support了解详情";
    const entities: TgMessageEntity[] = [
      {
        type: "text_link",
        offset: 2,
        length: 4,
        url: "https://developers.cloudflare.com/workers/",
      },
      {
        type: "text_link",
        offset: 9,
        length: 8,
        url: "https://t.me/support",
      },
    ];

    const res = transformTelegramTextForX(raw, entities);
    expect(res.text).toBe(
      "阅读官方文档（https://developers.cloudflare.com/workers/）或联系@ support（https://t.me/support）了解详情",
    );
    expect(res.warnings.map((w) => w.code)).toContain("TEXT_LINK_EXPANDED");
    expect(res.warnings.map((w) => w.code)).toContain("MENTION_ESCAPED");
  });

  it("forwards blockquotes directly and inserts blank-line separation from non-blockquote text above and below", () => {
    const raw = "上面一段话\n这是引用内容\n下面一段话";
    const entities: TgMessageEntity[] = [
      { type: "blockquote", offset: 6, length: 6 },
    ];

    const res = transformTelegramTextForX(raw, entities);
    expect(res.text).toBe("上面一段话\n\n这是引用内容\n\n下面一段话");
    expect(res.warnings.map((w) => w.code)).toContain("BLOCKQUOTE_FORMATTED");
  });

  it("does not add extra newlines when blockquote is already blank-line separated or standalone", () => {
    const standalone = "只有引用块内容";
    const resStandalone = transformTelegramTextForX(standalone, [
      { type: "expandable_blockquote", offset: 0, length: standalone.length },
    ]);
    expect(resStandalone.text).toBe("只有引用块内容");

    const alreadySpaced = "前文\n\n引用内容\n\n后文";
    const resSpaced = transformTelegramTextForX(alreadySpaced, [
      { type: "blockquote", offset: 4, length: 4 },
    ]);
    expect(resSpaced.text).toBe("前文\n\n引用内容\n\n后文");
  });

  it("collects warnings for spoiler, code block, and media spoiler and formats confirmation message", () => {
    const raw = "秘密内容 和 code";
    const res = transformTelegramTextForX(
      raw,
      [
        { type: "spoiler", offset: 0, length: 4 },
        { type: "pre", offset: 7, length: 4 },
      ],
      true,
    );
    expect(res.warnings.map((w) => w.code)).toEqual(
      expect.arrayContaining(["SPOILER_TEXT", "CODE_BLOCK", "MEDIA_SPOILER"]),
    );

    const msg = formatConfirmationMessage(
      res.warnings,
      { segments: [{ text: res.text }], warnings: [] },
      "forward",
    );
    expect(msg).toContain("⚠️ 注意事项：");
    expect(msg).toContain("剧透隐藏文本");
    expect(msg).toContain("媒体剧透遮罩");
  });
});
