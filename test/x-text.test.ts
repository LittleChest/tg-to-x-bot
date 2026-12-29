import { describe, expect, it } from "vitest";
import {
  buildMediaBatches,
  countXWeightedLength,
  planXThread,
  X_MAX_WEIGHTED_CHARS,
} from "../src/core/x-text";
import type { SupportedMediaItem } from "../src/types/domain";

function makeMedia(
  kind: SupportedMediaItem["kind"],
  idx: number,
): SupportedMediaItem {
  return {
    kind,
    fileId: `${kind}_${idx}`,
    fileUniqueId: `u_${kind}_${idx}`,
    mimeType: kind === "photo" ? "image/jpeg" : "video/mp4",
    sourceChannelMessageId: 100 + idx,
  };
}

describe("x-text weighted length and thread planning", () => {
  it("counts ASCII=1, CJK/full-width/emoji=2, and URLs=23 even inside Chinese parentheses", () => {
    expect(countXWeightedLength("hello")).toBe(5);
    expect(countXWeightedLength("你好世界")).toBe(8);
    expect(countXWeightedLength("🚀")).toBe(2);

    const withLink =
      "文档（https://developers.cloudflare.com/durable-objects/best-practices/access-durable-objects-storage/）";
    // "文档" (4) + "（" (2) + URL (23) + "）" (2) = 31
    expect(countXWeightedLength(withLink)).toBe(31);
  });

  it("keeps single-tweet posts clean with NO (1/1) numbering suffix", () => {
    const plan = planXThread("这是一条简短的测试消息", [makeMedia("photo", 1)]);
    expect(plan.segments).toHaveLength(1);
    expect(plan.segments[0]?.text).toBe("这是一条简短的测试消息");
    expect(plan.warnings).toHaveLength(0);
  });

  it("splits long Chinese text into (i/N) thread segments all within 280 weighted chars without breaking URLs", () => {
    const longUrl =
      "https://developers.cloudflare.com/workers/runtime-apis/durable-objects/storage/sqlite-storage-api/";
    const paragraphs = [
      "第一段：这是一段用来测试中文自动拆分为 X 串推的长文本内容，每个汉字权重为二，因此普通账号单条推文最多容纳一百四十个汉字。",
      `第二段：同时测试长链接（${longUrl}）永远不会被从中间截断，并准确按照二十三个加权字符参与长度预算计算。`,
      "第三段：在按段落、换行和句末标点切分之后，每一条推文末尾都会加上清晰的序号标记，并且总权重严格不超过二百八十。",
    ].join("\n\n");

    const plan = planXThread(paragraphs, []);
    expect(plan.segments.length).toBeGreaterThanOrEqual(2);
    expect(plan.warnings.map((w) => w.code)).toContain("THREAD_SPLIT");

    const total = plan.segments.length;
    plan.segments.forEach((seg, idx) => {
      expect(countXWeightedLength(seg.text)).toBeLessThanOrEqual(
        X_MAX_WEIGHTED_CHARS,
      );
      expect(seg.text.endsWith(`(${idx + 1}/${total})`)).toBe(true);
    });

    // Verify URL stayed completely intact in one of the segments
    expect(plan.segments.some((s) => s.text.includes(longUrl))).toBe(true);
  });

  it("groups media into X-compliant batches without mixing photos and videos", () => {
    const media = [
      makeMedia("photo", 1),
      makeMedia("photo", 2),
      makeMedia("photo", 3),
      makeMedia("photo", 4),
      makeMedia("photo", 5),
      makeMedia("video", 6),
      makeMedia("photo", 7),
    ];

    const batches = buildMediaBatches(media);
    expect(batches).toHaveLength(4);
    expect(batches[0]?.kind).toBe("photos");
    expect(batches[0]?.items).toHaveLength(4);
    expect(batches[1]?.kind).toBe("photos");
    expect(batches[1]?.items).toHaveLength(1);
    expect(batches[2]?.kind).toBe("video");
    expect(batches[3]?.kind).toBe("photos");

    const plan = planXThread("六图一视频测试", media);
    expect(plan.segments).toHaveLength(4);
    expect(plan.segments[0]?.text).toBe("六图一视频测试 (1/4)");
    expect(plan.segments[1]?.text).toBe("(2/4)");
    expect(plan.segments[3]?.text).toBe("(4/4)");
  });
});
