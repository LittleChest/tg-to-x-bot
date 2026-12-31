from tg_to_x.core.filter import (
    TG_BOT_API_MAX_FILE_BYTES,
    X_IMAGE_MAX_BYTES,
    classify_channel_post,
    evaluate_post_group,
)

CHANNEL_ID = -1001234567890


def _base_msg(message_id: int = 1, **extra):
    return {
        "message_id": message_id,
        "date": 1700000000,
        "chat": {"id": CHANNEL_ID, "type": "channel"},
        **extra,
    }


def test_skip_forwarded_external_poll_story():
    assert classify_channel_post(_base_msg(forward_origin={"type": "user"})).skip is True
    assert classify_channel_post(_base_msg(external_reply={"origin": {"type": "user"}})).skip is True
    assert classify_channel_post(_base_msg(poll={"id": "p1", "question": "Q?"})).skip is True
    assert classify_channel_post(_base_msg(story={"id": 1})).skip is True
    assert classify_channel_post(_base_msg(text="普通频道原创消息")).skip is False


def test_animation_precedes_document():
    msg = _base_msg(
        animation={
            "file_id": "anim_1",
            "file_unique_id": "u_anim_1",
            "mime_type": "video/mp4",
            "file_size": 1024 * 500,
        },
        document={
            "file_id": "doc_1",
            "file_unique_id": "u_doc_1",
            "mime_type": "video/mp4",
        },
    )
    res = evaluate_post_group([msg], CHANNEL_ID)
    assert res.skip is False
    assert len(res.media) == 1
    assert res.media[0].kind == "animation"
    assert not any(w.code == "UNSUPPORTED_ATTACHMENT_IGNORED" for w in res.warnings)


def test_photo_downscale_and_oversized_video():
    photo_msg = _base_msg(
        1,
        caption="大图测试",
        photo=[
            {"file_id": "p_small", "file_unique_id": "u1", "width": 800, "height": 600, "file_size": 2_000_000},
            {"file_id": "p_huge", "file_unique_id": "u2", "width": 4000, "height": 3000, "file_size": X_IMAGE_MAX_BYTES + 100},
        ],
    )
    res = evaluate_post_group([photo_msg], CHANNEL_ID)
    assert res.skip is False
    assert res.media[0].file_id == "p_small"
    assert any(w.code == "PHOTO_DOWNSCALED" for w in res.warnings)

    big_video_no_caption = _base_msg(
        2,
        video={
            "file_id": "v_big",
            "file_unique_id": "uv1",
            "file_size": TG_BOT_API_MAX_FILE_BYTES + 1,
        },
    )
    res2 = evaluate_post_group([big_video_no_caption], CHANNEL_ID)
    assert res2.skip is True
    assert res2.skip_reason == "no_supported_content"


def test_unsupported_document_with_and_without_caption():
    doc_only = _base_msg(1, document={"file_id": "d1", "file_unique_id": "ud1"})
    assert evaluate_post_group([doc_only], CHANNEL_ID).skip is True

    doc_with_caption = _base_msg(
        2,
        caption="这是 PDF 说明文案",
        document={"file_id": "d2", "file_unique_id": "ud2"},
    )
    res = evaluate_post_group([doc_with_caption], CHANNEL_ID)
    assert res.skip is False
    assert res.transformed_text == "这是 PDF 说明文案"
    assert any(w.code == "UNSUPPORTED_ATTACHMENT_IGNORED" for w in res.warnings)
