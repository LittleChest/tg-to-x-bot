from tg_to_x.core.footer import (
    FOOTER_LABEL,
    TG_MAX_CAPTION_LENGTH,
    build_channel_footer_edit,
    compute_normalized_content_hash,
    strip_bot_footer,
)
from tg_to_x.core.utf16 import utf16_len

CHANNEL_ID = -1001234567890
X_URL = "https://x.com/demo_user/status/123456789"


def test_footer_edit_with_emoji_utf16_offsets_and_self_edit_hash():
    original_msg = {
        "message_id": 10,
        "date": 1700000000,
        "chat": {"id": CHANNEL_ID, "type": "channel"},
        "text": "🎉发布新版本！",
        "entities": [{"type": "bold", "offset": 2, "length": 5}],
    }
    plan = build_channel_footer_edit(original_msg, X_URL)
    assert plan.ok is True
    assert plan.method == "editMessageText"
    assert plan.text == f"🎉发布新版本！\n\n{FOOTER_LABEL}"
    assert plan.link_preview_options == {"is_disabled": True}

    expected_offset = utf16_len("🎉发布新版本！\n\n")
    expected_len = utf16_len(FOOTER_LABEL)
    assert plan.entities == [
        {"type": "bold", "offset": 2, "length": 5},
        {"type": "bold", "offset": expected_offset, "length": expected_len},
        {"type": "text_link", "offset": expected_offset, "length": expected_len, "url": X_URL},
    ]

    # Stripping the footer yields identical text, entities, and content hash
    stripped = strip_bot_footer(plan.text, plan.entities, X_URL)
    assert stripped.had_footer is True
    assert stripped.text == "🎉发布新版本！"
    assert stripped.entities == [{"type": "bold", "offset": 2, "length": 5}]

    edited_msg = {
        **original_msg,
        "text": plan.text,
        "entities": plan.entities,
    }
    assert compute_normalized_content_hash([original_msg], X_URL) == compute_normalized_content_hash(
        [edited_msg], X_URL
    )


def test_footer_overflow_caption_returns_exceeds_limit():
    long_caption = "A" * (TG_MAX_CAPTION_LENGTH - 2)
    msg = {
        "message_id": 11,
        "date": 1700000000,
        "chat": {"id": CHANNEL_ID, "type": "channel"},
        "photo": [{"file_id": "p1", "file_unique_id": "u1", "width": 100, "height": 100}],
        "caption": long_caption,
    }
    plan = build_channel_footer_edit(msg, X_URL)
    assert plan.ok is False
    assert plan.reason == "EXCEEDS_LIMIT"
    assert plan.max_length == TG_MAX_CAPTION_LENGTH
