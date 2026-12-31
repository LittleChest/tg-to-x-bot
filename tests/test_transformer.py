from tg_to_x.core.transformer import transform_telegram_text_for_x
from tg_to_x.core.utf16 import utf16_len


def test_mention_escaping_and_protects_email_and_url():
    text = "联系 @alice_dev 或发邮件 test@example.com，或访问 https://x.com/@bob/status/1"
    mention_offset = utf16_len("联系 ")
    res = transform_telegram_text_for_x(
        text,
        entities=[
            {"type": "mention", "offset": mention_offset, "length": utf16_len("@alice_dev")},
            {"type": "email", "offset": utf16_len("联系 @alice_dev 或发邮件 "), "length": utf16_len("test@example.com")},
            {"type": "url", "offset": utf16_len("联系 @alice_dev 或发邮件 test@example.com，或访问 "), "length": utf16_len("https://x.com/@bob/status/1")},
        ],
    )
    assert res.text == "联系 @ alice_dev 或发邮件 test@example.com，或访问 https://x.com/@bob/status/1"
    assert any(w.code == "MENTION_ESCAPED" for w in res.warnings)


def test_utf16_emoji_offsets_for_text_link_and_mention():
    # 🔥 takes 2 UTF-16 code units but 1 Python code point!
    text = "🔥重磅：查看官网并联系@channel_owner"
    link_offset = utf16_len("🔥重磅：")
    link_len = utf16_len("查看官网")
    mention_offset = utf16_len("🔥重磅：查看官网并联系")
    mention_len = utf16_len("@channel_owner")

    res = transform_telegram_text_for_x(
        text,
        entities=[
            {"type": "text_link", "offset": link_offset, "length": link_len, "url": "https://example.com"},
            {"type": "mention", "offset": mention_offset, "length": mention_len},
        ],
    )
    assert res.text == "🔥重磅：查看官网（https://example.com）并联系@ channel_owner"
    codes = {w.code for w in res.warnings}
    assert "TEXT_LINK_EXPANDED" in codes
    assert "MENTION_ESCAPED" in codes


def test_blockquote_blank_line_separation():
    text = "导语\n这是引用内容\n总结"
    bq_offset = utf16_len("导语\n")
    bq_len = utf16_len("这是引用内容")
    res = transform_telegram_text_for_x(
        text,
        entities=[{"type": "blockquote", "offset": bq_offset, "length": bq_len}],
    )
    assert res.text == "导语\n\n这是引用内容\n\n总结"
    assert any(w.code == "BLOCKQUOTE_FORMATTED" for w in res.warnings)


def test_spoiler_and_code_block_warnings():
    text = "秘密内容 code()"
    res = transform_telegram_text_for_x(
        text,
        entities=[
            {"type": "spoiler", "offset": 0, "length": 4},
            {"type": "pre", "offset": 5, "length": 6},
        ],
        has_media_spoiler=True,
    )
    codes = {w.code for w in res.warnings}
    assert {"SPOILER_TEXT", "CODE_BLOCK", "MEDIA_SPOILER"}.issubset(codes)
