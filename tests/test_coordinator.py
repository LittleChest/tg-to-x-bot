from __future__ import annotations

import asyncio
from typing import Any

from d1_mock import FakeD1Server
from tg_to_x.clients.telegram import DownloadedTelegramFile
from tg_to_x.clients.x_twifork import CreatedTweet
from tg_to_x.coordinator import BotCoordinator
from tg_to_x.core.footer import FOOTER_LABEL

CHANNEL_ID = -1001111111111
DISCUSSION_ID = -1002222222222


class _Clock:
    def __init__(self, start_ms: int = 1_700_000_000_000) -> None:
        self.now_ms = start_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


class _FakeTelegram:
    def __init__(self) -> None:
        self.next_msg_id = 5000
        self.admin_ids = {1001}
        self.sent_messages: list[dict[str, Any]] = []
        self.edited_texts: list[dict[str, Any]] = []
        self.edited_captions: list[dict[str, Any]] = []
        self.deleted_messages: list[tuple[int, int]] = []
        self.answered_callbacks: list[dict[str, Any]] = []

    async def send_message(self, **kwargs) -> dict[str, Any]:
        msg_id = self.next_msg_id
        self.next_msg_id += 1
        record = {"message_id": msg_id, **kwargs}
        self.sent_messages.append(record)
        return record

    async def edit_message_text(self, **kwargs):
        self.edited_texts.append(kwargs)
        return True

    async def edit_message_caption(self, **kwargs):
        self.edited_captions.append(kwargs)
        return True

    async def delete_message(self, chat_id: int | str, message_id: int) -> bool:
        self.deleted_messages.append((int(chat_id), int(message_id)))
        return True

    async def answer_callback_query(self, **kwargs) -> bool:
        self.answered_callbacks.append(kwargs)
        return True

    async def is_admin_in_channel_or_group(
        self, channel_id: int, discussion_group_id: int, user_id: int
    ) -> bool:
        return user_id in self.admin_ids

    async def download_file_bytes(
        self, file_id: str, fallback_mime_type: str, max_bytes: int = 20 * 1024 * 1024
    ) -> DownloadedTelegramFile:
        return DownloadedTelegramFile(
            data=f"bytes:{file_id}".encode("utf-8"),
            mime_type=fallback_mime_type,
            file_path=f"media/{file_id}.jpg",
        )


class _FakeX:
    def __init__(self) -> None:
        self.username = "demo_x"
        self.next_media_id = 1
        self.next_tweet_id = 100
        self.uploaded_media: list[tuple[bytes, str, str]] = []
        self.created_tweets: list[dict[str, Any]] = []
        self.deleted_tweets: list[str] = []
        self.fail_on_tweet_index: int | None = None

    async def verify_session(self) -> str | None:
        return self.username

    async def upload_media(self, data: bytes, mime_type: str, kind: str) -> str:
        self.uploaded_media.append((data, mime_type, kind))
        mid = str(self.next_media_id)
        self.next_media_id += 1
        return mid

    async def create_tweet(
        self, *, text: str = "", media_ids: list[str] | None = None, reply_to: str | None = None
    ) -> CreatedTweet:
        if (
            self.fail_on_tweet_index is not None
            and len(self.created_tweets) == self.fail_on_tweet_index
        ):
            raise RuntimeError("simulated X error")
        tid = str(self.next_tweet_id)
        self.next_tweet_id += 1
        self.created_tweets.append(
            {"id": tid, "text": text, "media_ids": media_ids, "reply_to": reply_to}
        )
        return CreatedTweet(id=tid, username=self.username)

    async def delete_tweet(self, tweet_id: str, ignore_not_found: bool = True) -> None:
        self.deleted_tweets.append(tweet_id)


def _channel_post(msg_id: int, **extra) -> dict[str, Any]:
    return {
        "message_id": msg_id,
        "date": 1700000000,
        "chat": {"id": CHANNEL_ID, "type": "channel"},
        **extra,
    }


def _disc_auto_fwd(disc_msg_id: int, channel_msg_id: int) -> dict[str, Any]:
    return {
        "message_id": disc_msg_id,
        "date": 1700000001,
        "chat": {"id": DISCUSSION_ID, "type": "supergroup"},
        "is_automatic_forward": True,
        "forward_origin": {
            "type": "channel",
            "chat": {"id": CHANNEL_ID, "type": "channel"},
            "message_id": channel_msg_id,
            "date": 1700000000,
        },
    }


def _callback(cb_id: str, user_id: int, data: str) -> dict[str, Any]:
    return {
        "id": cb_id,
        "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
        "message": {
            "message_id": 5000,
            "date": 1700000002,
            "chat": {"id": DISCUSSION_ID, "type": "supergroup"},
        },
        "data": data,
    }


async def test_full_forward_self_edit_guard_and_resync_flow():
    clock = _Clock()
    d1_server = FakeD1Server()
    storage, http = d1_server.make_storage()
    try:
        await storage.init_schema()
        tg = _FakeTelegram()
        x = _FakeX()
        coord = BotCoordinator(
            storage=storage,
            channel_id=CHANNEL_ID,
            discussion_group_id=DISCUSSION_ID,
            telegram=tg,  # type: ignore[arg-type]
            x_client=x,
            now_ms_fn=clock,
        )

        # 1. Discussion auto-forward arrives BEFORE channel_post (out-of-order test)
        await coord.handle_update({"message": _disc_auto_fwd(900, 10)})
        await coord.handle_update({"channel_post": _channel_post(10, text="🔥测试消息，联系 @someone")})

        clock.advance(1000)
        await coord.process_pending_timers()

        assert len(tg.sent_messages) == 1
        btn_msg = tg.sent_messages[0]
        assert btn_msg["reply_parameters"]["message_id"] == 900
        assert btn_msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "fwd:msg:10"
        assert "⚠️" in btn_msg["text"]

        # 2. Non-admin click rejected
        await coord.handle_update({"callback_query": _callback("cb_non_admin", 9999, "fwd:msg:10")})
        assert tg.answered_callbacks[-1]["show_alert"] is True
        assert len(x.created_tweets) == 0

        # 3. Concurrent double-click by admin only publishes once (atomic CAS in D1)
        await asyncio.gather(
            coord.handle_update({"callback_query": _callback("cb_admin_1", 1001, "fwd:msg:10")}),
            coord.handle_update({"callback_query": _callback("cb_admin_2", 1001, "fwd:msg:10")}),
        )
        await coord.wait_for_background_tasks()

        assert len(x.created_tweets) == 1
        assert x.created_tweets[0]["text"] == "🔥测试消息，联系 @ someone"
        assert (DISCUSSION_ID, btn_msg["message_id"]) in tg.deleted_messages

        # Channel message edited with bold link footer
        assert len(tg.edited_texts) == 1
        ch_edit = tg.edited_texts[0]
        assert ch_edit["chat_id"] == CHANNEL_ID
        assert ch_edit["message_id"] == 10
        assert ch_edit["text"] == f"🔥测试消息，联系 @someone\n\n{FOOTER_LABEL}"

        # 4. Telegram sends edited_channel_post triggered by bot's own footer edit -> MUST BE IGNORED
        await coord.handle_update(
            {
                "edited_channel_post": _channel_post(
                    10, text=ch_edit["text"], entities=ch_edit["entities"]
                )
            }
        )
        assert len(tg.sent_messages) == 1

        # 5. Human edits channel message -> sends resync button
        await coord.handle_update(
            {
                "edited_channel_post": _channel_post(
                    10,
                    text=f"🔥修改后的正文\n\n{FOOTER_LABEL}",
                    entities=[
                        {"type": "bold", "offset": 10, "length": 7},
                        {
                            "type": "text_link",
                            "offset": 10,
                            "length": 7,
                            "url": "https://x.com/demo_x/status/100",
                        },
                    ],
                )
            }
        )
        assert len(tg.sent_messages) == 2
        resync_btn = tg.sent_messages[1]
        assert resync_btn["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "resync:msg:10"

        # 6. Admin clicks resync -> deletes old tweet 100, posts new tweet 101, updates channel footer
        await coord.handle_update({"callback_query": _callback("cb_resync", 1001, "resync:msg:10")})
        await coord.wait_for_background_tasks()

        assert x.deleted_tweets == ["100"]
        assert x.created_tweets[-1]["text"] == "🔥修改后的正文"
        assert (DISCUSSION_ID, resync_btn["message_id"]) in tg.deleted_messages
        assert tg.edited_texts[-1]["entities"][-1]["url"] == "https://x.com/demo_x/status/101"
    finally:
        await http.aclose()
        d1_server.close()


async def test_album_aggregation_and_same_channel_reply_linking():
    clock = _Clock()
    d1_server = FakeD1Server()
    storage, http = d1_server.make_storage()
    try:
        await storage.init_schema()
        tg = _FakeTelegram()
        x = _FakeX()
        coord = BotCoordinator(
            storage=storage,
            channel_id=CHANNEL_ID,
            discussion_group_id=DISCUSSION_ID,
            telegram=tg,  # type: ignore[arg-type]
            x_client=x,
            now_ms_fn=clock,
        )

        await coord.handle_update(
            {
                "channel_post": _channel_post(
                    20,
                    media_group_id="alb1",
                    caption="两张图",
                    photo=[{"file_id": "f1", "file_unique_id": "u1", "width": 100, "height": 100}],
                )
            }
        )
        await coord.handle_update(
            {
                "channel_post": _channel_post(
                    21,
                    media_group_id="alb1",
                    photo=[{"file_id": "f2", "file_unique_id": "u2", "width": 100, "height": 100}],
                )
            }
        )
        await coord.handle_update({"message": _disc_auto_fwd(920, 20)})
        clock.advance(2000)
        await coord.process_pending_timers()

        assert len(tg.sent_messages) == 1
        await coord.handle_update({"callback_query": _callback("cb1", 1001, "fwd:mg:alb1")})
        await coord.wait_for_background_tasks()

        assert len(x.uploaded_media) == 2
        assert x.created_tweets[0]["media_ids"] == ["1", "2"]
        assert len(tg.edited_captions) == 1

        # Second post replies to channel msg 20 -> X tweet replies to tweet 100
        await coord.handle_update(
            {
                "channel_post": _channel_post(
                    22,
                    text="补充说明",
                    reply_to_message=_channel_post(20),
                )
            }
        )
        await coord.handle_update({"message": _disc_auto_fwd(922, 22)})
        clock.advance(1000)
        await coord.process_pending_timers()
        await coord.handle_update({"callback_query": _callback("cb2", 1001, "fwd:msg:22")})
        await coord.wait_for_background_tasks()

        assert x.created_tweets[1]["reply_to"] == "100"
    finally:
        await http.aclose()
        d1_server.close()


async def test_partial_thread_failure_rolls_back_and_allows_retry():
    clock = _Clock()
    d1_server = FakeD1Server()
    storage, http = d1_server.make_storage()
    try:
        await storage.init_schema()
        tg = _FakeTelegram()
        x = _FakeX()
        x.fail_on_tweet_index = 1  # fail on 2nd tweet of thread
        coord = BotCoordinator(
            storage=storage,
            channel_id=CHANNEL_ID,
            discussion_group_id=DISCUSSION_ID,
            telegram=tg,  # type: ignore[arg-type]
            x_client=x,
            now_ms_fn=clock,
        )

        long_text = "这是一条非常长的测试消息，会被自动拆成两条推文进行发送。" * 8
        await coord.handle_update({"channel_post": _channel_post(30, text=long_text)})
        await coord.handle_update({"message": _disc_auto_fwd(930, 30)})
        clock.advance(1000)
        await coord.process_pending_timers()

        await coord.handle_update({"callback_query": _callback("cb_fail", 1001, "fwd:msg:30")})
        await coord.wait_for_background_tasks()

        assert x.deleted_tweets == ["100"]
        group = await coord.get_post_group("msg:30")
        assert group is not None and group["status"] == "pending_confirm"
        assert "失败" in tg.edited_texts[-1]["text"]
    finally:
        await http.aclose()
        d1_server.close()
