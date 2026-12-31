from tg_to_x.core.x_text import (
    X_MAX_WEIGHTED_CHARS,
    count_x_weighted_length,
    plan_x_thread,
)
from tg_to_x.models import SupportedMediaItem


def _photo(idx: int) -> SupportedMediaItem:
    return SupportedMediaItem(
        kind="photo",
        file_id=f"p{idx}",
        file_unique_id=f"up{idx}",
        mime_type="image/jpeg",
        source_channel_message_id=idx,
    )


def _video(idx: int) -> SupportedMediaItem:
    return SupportedMediaItem(
        kind="video",
        file_id=f"v{idx}",
        file_unique_id=f"uv{idx}",
        mime_type="video/mp4",
        source_channel_message_id=idx,
    )


def test_weighted_length_cjk_ascii_and_url():
    assert count_x_weighted_length("abc") == 3
    assert count_x_weighted_length("你好") == 4
    # URL counts as 23 regardless of actual length, Chinese parens count as 2 each
    text = "官网（https://example.com/very/long/path/that/exceeds/twenty/three/chars）"
    assert count_x_weighted_length(text) == 4 + 2 + 23 + 2


def test_single_tweet_has_no_numbering_suffix():
    plan = plan_x_thread("这是一条短消息。", [_photo(1), _photo(2)])
    assert len(plan.segments) == 1
    assert plan.segments[0].text == "这是一条短消息。"
    assert not plan.warnings


def test_long_text_splits_into_numbered_thread_without_breaking_url():
    url = "https://example.com/articles/2026/12/telegram-to-x-bot-deep-dive"
    text = ("这是一段很长的中文测试内容，用来验证自动串推切分是否准确遵守加权字符上限。" * 6) + f" {url}"
    plan = plan_x_thread(text, [])
    assert len(plan.segments) >= 2
    assert any(w.code == "THREAD_SPLIT" for w in plan.warnings)
    for idx, seg in enumerate(plan.segments, start=1):
        assert seg.text.endswith(f"({idx}/{len(plan.segments)})")
        assert count_x_weighted_length(seg.text) <= X_MAX_WEIGHTED_CHARS
    assert any(url in seg.text for seg in plan.segments)


def test_media_batching_for_five_photos_and_mixed_video():
    plan = plan_x_thread("相册测试", [_photo(1), _photo(2), _photo(3), _photo(4), _photo(5)])
    assert len(plan.segments) == 2
    assert len(plan.segments[0].media_batch.items) == 4
    assert len(plan.segments[1].media_batch.items) == 1
    assert plan.segments[0].text == "相册测试 (1/2)"
    assert plan.segments[1].text == "(2/2)"

    mixed = plan_x_thread("图文视频混排", [_photo(1), _video(2), _photo(3)])
    assert len(mixed.segments) == 3
    assert [s.media_batch.kind for s in mixed.segments] == ["photos", "video", "photos"]
