from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any, Literal

from .clients.telegram import TelegramApiError, TelegramClient
from .clients.x_twifork import XPublisher
from .core.filter import (
    TG_BOT_API_MAX_FILE_BYTES,
    X_IMAGE_MAX_BYTES,
    evaluate_post_group,
)
from .core.footer import build_channel_footer_edit, compute_normalized_content_hash
from .core.transformer import format_confirmation_message
from .models import SupportedMediaItem
from .storage import CloudflareD1Storage

logger = logging.getLogger(__name__)

SINGLE_POST_DEBOUNCE_MS = 600
MEDIA_GROUP_DEBOUNCE_MS = 1500
MAX_MEDIA_GROUP_WAIT_MS = 4500
ORPHAN_DISCUSSION_TIMEOUT_MS = 60_000
PENDING_LINK_CLEANUP_INTERVAL_MS = 5 * 60 * 1000

FORWARD_BUTTON_LABEL = "转发到 X"
RESYNC_BUTTON_LABEL = "同步更新到 X（删旧重发）"


def _default_now_ms() -> int:
    return int(time.time() * 1000)


class BotCoordinator:
    """
    Coordinates Telegram channel posts, discussion-group auto-forwards, album aggregation,
    admin confirmation buttons, X publishing via twifork, and edit/resync lifecycle.
    State is persisted in Cloudflare D1.
    """

    def __init__(
        self,
        *,
        storage: CloudflareD1Storage,
        channel_id: int,
        discussion_group_id: int,
        telegram: TelegramClient,
        x_client: XPublisher,
        now_ms_fn: Callable[[], int] = _default_now_ms,
    ) -> None:
        self._storage = storage
        self._channel_id = channel_id
        self._discussion_group_id = discussion_group_id
        self._telegram = telegram
        self._x_client = x_client
        self._now_ms = now_ms_fn
        self._last_cleanup_ms = 0
        self.timer_wake_event = asyncio.Event()
        self._background_tasks: set[asyncio.Task[Any]] = set()

    async def recover_interrupted_jobs(self) -> int:
        """Recovers any groups stuck in `forwarding` or `resyncing` after an unexpected restart."""
        now = self._now_ms()
        c1 = await self._storage.execute(
            "UPDATE post_groups SET status = 'pending_confirm', updated_at = ? WHERE status = 'forwarding'",
            (now,),
        )
        c2 = await self._storage.execute(
            "UPDATE post_groups SET status = 'forwarded', updated_at = ? WHERE status = 'resyncing'",
            (now,),
        )
        recovered = c1 + c2
        if recovered:
            logger.warning("已恢复 %d 条因上次中断停留在进行中的任务状态", recovered)
        return recovered

    async def wait_for_background_tasks(self, timeout: float = 30.0) -> None:
        if not self._background_tasks:
            return
        tasks = list(self._background_tasks)
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()

    # ---------- Group & Item Queries ----------

    @staticmethod
    def _make_group_key(msg: dict[str, Any]) -> str:
        media_group_id = msg.get("media_group_id")
        if media_group_id:
            return f"mg:{media_group_id}"
        return f"msg:{msg['message_id']}"

    async def get_post_group(self, group_key: str) -> dict[str, Any] | None:
        return await self._storage.query_one(
            "SELECT * FROM post_groups WHERE group_key = ?",
            (group_key,),
        )

    async def _get_channel_item(self, channel_msg_id: int) -> dict[str, Any] | None:
        return await self._storage.query_one(
            "SELECT * FROM channel_items WHERE channel_msg_id = ?",
            (channel_msg_id,),
        )

    async def _get_group_messages(self, group_key: str) -> list[dict[str, Any]]:
        rows = await self._storage.query_all(
            "SELECT message_json FROM channel_items WHERE group_key = ? ORDER BY channel_msg_id ASC",
            (group_key,),
        )
        return [json.loads(r["message_json"]) for r in rows]

    async def next_timer_at_ms(self) -> int | None:
        row = await self._storage.query_one(
            """
            SELECT MIN(ready_at) AS next_time
            FROM post_groups
            WHERE status = 'collecting' AND ready_at IS NOT NULL
            """
        )
        if row is None or row["next_time"] is None:
            return None
        return int(row["next_time"])

    def _notify_timer_scheduler(self) -> None:
        self.timer_wake_event.set()

    # ---------- Update Router ----------

    async def handle_update(self, update: dict[str, Any]) -> None:
        if "channel_post" in update and isinstance(update["channel_post"], dict):
            await self.ingest_channel_post(update["channel_post"])
        elif "edited_channel_post" in update and isinstance(update["edited_channel_post"], dict):
            await self.ingest_edited_channel_post(update["edited_channel_post"])
        elif "message" in update and isinstance(update["message"], dict):
            await self.ingest_discussion_auto_forward(update["message"])
        elif "callback_query" in update and isinstance(update["callback_query"], dict):
            await self.handle_callback_query(update["callback_query"])

    # ---------- Inbound Telegram Updates ----------

    async def ingest_channel_post(self, msg: dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        if int(chat.get("id", 0)) != self._channel_id:
            return

        now = self._now_ms()
        msg_id = int(msg["message_id"])
        group_key = self._make_group_key(msg)
        is_album = bool(msg.get("media_group_id"))

        # Check if discussion group auto-forward already arrived earlier
        pending_row = await self._storage.query_one(
            "SELECT discussion_msg_id FROM pending_discussion_links WHERE channel_msg_id = ?",
            (msg_id,),
        )
        pending_discussion_id = (
            int(pending_row["discussion_msg_id"]) if pending_row is not None else None
        )
        if pending_discussion_id is not None:
            await self._storage.execute(
                "DELETE FROM pending_discussion_links WHERE channel_msg_id = ?",
                (msg_id,),
            )

        existing_group = await self.get_post_group(group_key)
        if existing_group is None:
            ready_at = now + (MEDIA_GROUP_DEBOUNCE_MS if is_album else SINGLE_POST_DEBOUNCE_MS)
            await self._storage.execute(
                """
                INSERT INTO post_groups (
                    group_key, primary_channel_msg_id, caption_channel_msg_id,
                    primary_discussion_msg_id, reply_to_channel_msg_id,
                    status, button_msg_id, resync_button_msg_id,
                    x_post_ids_json, x_url, forwarded_content_hash,
                    ready_at, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, NULL, 'collecting', NULL, NULL, NULL, NULL, NULL, ?, ?, ?)
                """,
                (group_key, msg_id, pending_discussion_id, ready_at, now, now),
            )
        else:
            primary_channel_msg_id = min(int(existing_group["primary_channel_msg_id"]), msg_id)
            cur_disc = existing_group["primary_discussion_msg_id"]
            if pending_discussion_id is None:
                primary_discussion_msg_id = cur_disc
            elif cur_disc is None:
                primary_discussion_msg_id = pending_discussion_id
            else:
                primary_discussion_msg_id = min(int(cur_disc), pending_discussion_id)

            if existing_group["status"] == "collecting":
                debounce = MEDIA_GROUP_DEBOUNCE_MS if is_album else SINGLE_POST_DEBOUNCE_MS
                next_ready_at = min(
                    now + debounce,
                    int(existing_group["created_at"]) + MAX_MEDIA_GROUP_WAIT_MS,
                )
            else:
                next_ready_at = existing_group["ready_at"]

            await self._storage.execute(
                """
                UPDATE post_groups
                SET primary_channel_msg_id = ?,
                    primary_discussion_msg_id = ?,
                    ready_at = ?,
                    updated_at = ?
                WHERE group_key = ?
                """,
                (primary_channel_msg_id, primary_discussion_msg_id, next_ready_at, now, group_key),
            )

        await self._storage.execute(
            """
            INSERT INTO channel_items (
                channel_msg_id, group_key, discussion_msg_id,
                is_skipped, skip_reason, message_json, updated_at
            ) VALUES (?, ?, ?, 0, NULL, ?, ?)
            ON CONFLICT(channel_msg_id) DO UPDATE SET
                discussion_msg_id = COALESCE(channel_items.discussion_msg_id, excluded.discussion_msg_id),
                message_json = excluded.message_json,
                updated_at = excluded.updated_at
            """,
            (msg_id, group_key, pending_discussion_id, json.dumps(msg, ensure_ascii=False), now),
        )

        self._notify_timer_scheduler()

    async def ingest_discussion_auto_forward(self, msg: dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        if int(chat.get("id", 0)) != self._discussion_group_id:
            return
        if not msg.get("is_automatic_forward"):
            return

        origin = msg.get("forward_origin")
        if (
            not isinstance(origin, dict)
            or origin.get("type") != "channel"
            or not isinstance(origin.get("chat"), dict)
            or int(origin["chat"].get("id", 0)) != self._channel_id
        ):
            return

        now = self._now_ms()
        channel_msg_id = int(origin["message_id"])
        discussion_msg_id = int(msg["message_id"])

        existing_item = await self._get_channel_item(channel_msg_id)
        if existing_item is None:
            await self._storage.execute(
                """
                INSERT INTO pending_discussion_links (channel_msg_id, discussion_msg_id, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(channel_msg_id) DO UPDATE SET
                    discussion_msg_id = MIN(pending_discussion_links.discussion_msg_id, excluded.discussion_msg_id)
                """,
                (channel_msg_id, discussion_msg_id, now),
            )
            return

        await self._storage.execute(
            "UPDATE channel_items SET discussion_msg_id = ?, updated_at = ? WHERE channel_msg_id = ?",
            (discussion_msg_id, now, channel_msg_id),
        )

        group = await self.get_post_group(str(existing_item["group_key"]))
        if group is None:
            return

        cur_disc = group["primary_discussion_msg_id"]
        next_primary_disc = (
            discussion_msg_id if cur_disc is None else min(int(cur_disc), discussion_msg_id)
        )

        ready_at = group["ready_at"]
        if group["status"] == "collecting" and ready_at is not None and int(ready_at) <= now:
            next_ready_at = now + 100
        else:
            next_ready_at = ready_at

        await self._storage.execute(
            """
            UPDATE post_groups
            SET primary_discussion_msg_id = ?, ready_at = ?, updated_at = ?
            WHERE group_key = ?
            """,
            (next_primary_disc, next_ready_at, now, group["group_key"]),
        )

        if group["status"] == "collecting":
            self._notify_timer_scheduler()

    async def process_pending_timers(self) -> None:
        now = self._now_ms()

        # Periodically prune stale pending discussion links without extra writes on every wake
        if now - self._last_cleanup_ms >= PENDING_LINK_CLEANUP_INTERVAL_MS:
            await self._storage.execute(
                "DELETE FROM pending_discussion_links WHERE created_at < ?",
                (now - PENDING_LINK_CLEANUP_INTERVAL_MS,),
            )
            self._last_cleanup_ms = now

        collecting_groups = await self._storage.query_all(
            """
            SELECT * FROM post_groups
            WHERE status = 'collecting' AND ready_at IS NOT NULL AND ready_at <= ?
            ORDER BY ready_at ASC
            """,
            (now,),
        )

        for group in collecting_groups:
            group_key = str(group["group_key"])
            if group["primary_discussion_msg_id"] is None:
                if now - int(group["created_at"]) >= ORPHAN_DISCUSSION_TIMEOUT_MS:
                    await self._storage.execute(
                        "UPDATE post_groups SET status = 'skipped', ready_at = NULL, updated_at = ? WHERE group_key = ?",
                        (now, group_key),
                    )
                else:
                    await self._storage.execute(
                        "UPDATE post_groups SET ready_at = ?, updated_at = ? WHERE group_key = ?",
                        (now + 3000, now, group_key),
                    )
                continue

            messages = await self._get_group_messages(group_key)
            if not messages:
                await self._storage.execute(
                    "UPDATE post_groups SET status = 'skipped', ready_at = NULL, updated_at = ? WHERE group_key = ?",
                    (now, group_key),
                )
                continue

            evaluated = evaluate_post_group(messages, self._channel_id)
            if evaluated.skip:
                logger.info("静默跳过频道消息组 %s (原因: %s)", group_key, evaluated.skip_reason)
                await self._storage.execute(
                    "UPDATE post_groups SET status = 'skipped', ready_at = NULL, updated_at = ? WHERE group_key = ?",
                    (now, group_key),
                )
                continue

            text = format_confirmation_message(evaluated.warnings, evaluated.plan, "forward")
            sent = await self._telegram.send_message(
                chat_id=self._discussion_group_id,
                text=text,
                reply_parameters={
                    "message_id": int(group["primary_discussion_msg_id"]),
                    "allow_sending_without_reply": False,
                },
                reply_markup={
                    "inline_keyboard": [
                        [
                            {
                                "text": FORWARD_BUTTON_LABEL,
                                "callback_data": f"fwd:{group_key}",
                            }
                        ]
                    ]
                },
                link_preview_options={"is_disabled": True},
            )

            await self._storage.execute(
                """
                UPDATE post_groups
                SET status = 'pending_confirm',
                    button_msg_id = ?,
                    caption_channel_msg_id = ?,
                    reply_to_channel_msg_id = ?,
                    ready_at = NULL,
                    updated_at = ?
                WHERE group_key = ?
                """,
                (
                    int(sent["message_id"]),
                    evaluated.caption_message_id,
                    evaluated.reply_to_channel_message_id,
                    now,
                    group_key,
                ),
            )
            logger.info(
                "已在讨论组发送转发确认按钮: group=%s, button_msg_id=%s",
                group_key,
                sent["message_id"],
            )

    async def ingest_edited_channel_post(self, msg: dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        if int(chat.get("id", 0)) != self._channel_id:
            return

        msg_id = int(msg["message_id"])
        item = await self._get_channel_item(msg_id)
        if item is None:
            return

        now = self._now_ms()
        await self._storage.execute(
            "UPDATE channel_items SET message_json = ?, updated_at = ? WHERE channel_msg_id = ?",
            (json.dumps(msg, ensure_ascii=False), now, msg_id),
        )

        group_key = str(item["group_key"])
        group = await self.get_post_group(group_key)
        if group is None:
            return

        messages = await self._get_group_messages(group_key)
        status = str(group["status"])

        if status == "collecting":
            return

        if status == "pending_confirm":
            evaluated = evaluate_post_group(messages, self._channel_id)
            if evaluated.skip:
                if group["button_msg_id"] is not None:
                    await self._safe_delete_message(
                        self._discussion_group_id, int(group["button_msg_id"])
                    )
                await self._storage.execute(
                    "UPDATE post_groups SET status = 'skipped', button_msg_id = NULL, updated_at = ? WHERE group_key = ?",
                    (now, group_key),
                )
                return

            await self._storage.execute(
                """
                UPDATE post_groups
                SET caption_channel_msg_id = ?, reply_to_channel_msg_id = ?, updated_at = ?
                WHERE group_key = ?
                """,
                (evaluated.caption_message_id, evaluated.reply_to_channel_message_id, now, group_key),
            )

            if group["button_msg_id"] is not None:
                updated_prompt = format_confirmation_message(
                    evaluated.warnings, evaluated.plan, "forward"
                )
                try:
                    await self._telegram.edit_message_text(
                        chat_id=self._discussion_group_id,
                        message_id=int(group["button_msg_id"]),
                        text=updated_prompt,
                        reply_markup={
                            "inline_keyboard": [
                                [
                                    {
                                        "text": FORWARD_BUTTON_LABEL,
                                        "callback_data": f"fwd:{group_key}",
                                    }
                                ]
                            ]
                        },
                        link_preview_options={"is_disabled": True},
                    )
                except TelegramApiError as err:
                    if not err.is_message_not_modified:
                        raise
            return

        if status == "forwarded":
            known_x_url = group["x_url"]
            new_hash = compute_normalized_content_hash(messages, known_x_url)
            if group["forwarded_content_hash"] and new_hash == group["forwarded_content_hash"]:
                # Self-edit guard: ignore bot's own footer insertion or no-op metadata edits
                return

            evaluated = evaluate_post_group(messages, self._channel_id, known_x_url)
            if evaluated.skip:
                return

            await self._storage.execute(
                """
                UPDATE post_groups
                SET caption_channel_msg_id = ?, reply_to_channel_msg_id = ?, updated_at = ?
                WHERE group_key = ?
                """,
                (evaluated.caption_message_id, evaluated.reply_to_channel_message_id, now, group_key),
            )

            prompt_text = format_confirmation_message(evaluated.warnings, evaluated.plan, "resync")
            reply_markup = {
                "inline_keyboard": [
                    [
                        {
                            "text": RESYNC_BUTTON_LABEL,
                            "callback_data": f"resync:{group_key}",
                        }
                    ]
                ]
            }

            if group["resync_button_msg_id"] is not None:
                try:
                    await self._telegram.edit_message_text(
                        chat_id=self._discussion_group_id,
                        message_id=int(group["resync_button_msg_id"]),
                        text=prompt_text,
                        reply_markup=reply_markup,
                        link_preview_options={"is_disabled": True},
                    )
                    return
                except TelegramApiError as err:
                    if err.is_message_not_modified:
                        return
                    # Fall through and send a fresh button message if previous one was deleted

            if group["primary_discussion_msg_id"] is not None:
                sent = await self._telegram.send_message(
                    chat_id=self._discussion_group_id,
                    text=prompt_text,
                    reply_parameters={
                        "message_id": int(group["primary_discussion_msg_id"]),
                        "allow_sending_without_reply": True,
                    },
                    reply_markup=reply_markup,
                    link_preview_options={"is_disabled": True},
                )
                await self._storage.execute(
                    "UPDATE post_groups SET resync_button_msg_id = ?, updated_at = ? WHERE group_key = ?",
                    (int(sent["message_id"]), now, group_key),
                )

    # ---------- Callback Query & Publish Pipeline ----------

    async def handle_callback_query(self, cb: dict[str, Any]) -> None:
        cb_id = str(cb["id"])
        data = str(cb.get("data") or "")

        mode: Literal["fwd", "resync"]
        if data.startswith("fwd:"):
            mode = "fwd"
            group_key = data[4:]
        elif data.startswith("resync:"):
            mode = "resync"
            group_key = data[7:]
        else:
            await self._telegram.answer_callback_query(callback_query_id=cb_id, text="未知操作")
            return

        cb_msg = cb.get("message")
        if isinstance(cb_msg, dict) and isinstance(cb_msg.get("chat"), dict):
            if int(cb_msg["chat"].get("id", 0)) != self._discussion_group_id:
                return

        user_id = int(cb["from"]["id"])
        is_admin = await self._telegram.is_admin_in_channel_or_group(
            self._channel_id,
            self._discussion_group_id,
            user_id,
        )
        if not is_admin:
            await self._telegram.answer_callback_query(
                callback_query_id=cb_id,
                text="仅频道或讨论组管理员可以执行转发操作",
                show_alert=True,
            )
            return

        group = await self.get_post_group(group_key)
        if group is None:
            await self._telegram.answer_callback_query(
                callback_query_id=cb_id,
                text="找不到对应的频道消息记录",
                show_alert=True,
            )
            return

        now = self._now_ms()
        status = str(group["status"])
        if mode == "fwd":
            if status == "forwarding":
                await self._telegram.answer_callback_query(
                    callback_query_id=cb_id, text="正在转发中，请勿重复点击"
                )
                return
            if status == "forwarded":
                await self._telegram.answer_callback_query(
                    callback_query_id=cb_id, text="该消息已经转发到 X"
                )
                return
            if status != "pending_confirm":
                await self._telegram.answer_callback_query(
                    callback_query_id=cb_id,
                    text="该消息当前状态不支持转发",
                    show_alert=True,
                )
                return

            # Atomic compare-and-swap in D1 to prevent concurrent double-clicks
            changed = await self._storage.execute(
                "UPDATE post_groups SET status = 'forwarding', updated_at = ? WHERE group_key = ? AND status = 'pending_confirm'",
                (now, group_key),
            )
            if changed == 0:
                await self._telegram.answer_callback_query(
                    callback_query_id=cb_id, text="正在转发中，请勿重复点击"
                )
                return

            await self._telegram.answer_callback_query(
                callback_query_id=cb_id, text="正在转发至 X，请稍候…"
            )
        else:
            if status == "resyncing":
                await self._telegram.answer_callback_query(
                    callback_query_id=cb_id, text="正在同步更新到 X，请勿重复点击"
                )
                return
            if status != "forwarded":
                await self._telegram.answer_callback_query(
                    callback_query_id=cb_id,
                    text="该消息尚未转发或状态不可同步",
                    show_alert=True,
                )
                return

            changed = await self._storage.execute(
                "UPDATE post_groups SET status = 'resyncing', updated_at = ? WHERE group_key = ? AND status = 'forwarded'",
                (now, group_key),
            )
            if changed == 0:
                await self._telegram.answer_callback_query(
                    callback_query_id=cb_id, text="正在同步更新到 X，请勿重复点击"
                )
                return

            await self._telegram.answer_callback_query(
                callback_query_id=cb_id, text="正在删旧重发至 X，请稍候…"
            )

        task = asyncio.create_task(self.execute_publish_pipeline(group_key, mode))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _upload_media_item_to_x(self, item: SupportedMediaItem) -> str:
        max_bytes = X_IMAGE_MAX_BYTES if item.kind == "photo" else TG_BOT_API_MAX_FILE_BYTES
        downloaded = await self._telegram.download_file_bytes(
            item.file_id,
            item.mime_type,
            max_bytes=max_bytes,
        )
        return await self._x_client.upload_media(
            downloaded.data,
            downloaded.mime_type,
            item.kind,
        )

    async def _resolve_parent_tweet_id(self, reply_to_channel_msg_id: int | None) -> str | None:
        if reply_to_channel_msg_id is None:
            return None
        parent_item = await self._get_channel_item(reply_to_channel_msg_id)
        if parent_item is None:
            return None
        parent_group = await self.get_post_group(str(parent_item["group_key"]))
        if parent_group is None or not parent_group["x_post_ids_json"]:
            return None
        try:
            ids = json.loads(parent_group["x_post_ids_json"])
            return str(ids[-1]) if isinstance(ids, list) and ids else None
        except Exception:
            return None

    async def execute_publish_pipeline(
        self,
        group_key: str,
        mode: Literal["fwd", "resync"],
    ) -> None:
        group = await self.get_post_group(group_key)
        if group is None:
            return

        is_resync = mode == "resync"
        revert_status = "forwarded" if is_resync else "pending_confirm"
        active_button_msg_id = (
            int(group["resync_button_msg_id"])
            if is_resync and group["resync_button_msg_id"] is not None
            else (
                int(group["button_msg_id"])
                if not is_resync and group["button_msg_id"] is not None
                else None
            )
        )
        old_x_url = group["x_url"]
        created_tweet_ids: list[str] = []

        try:
            messages = await self._get_group_messages(group_key)
            evaluated = evaluate_post_group(messages, self._channel_id, old_x_url)
            if evaluated.skip or not evaluated.plan.segments:
                raise RuntimeError("消息不包含可转发到 X 的内容")

            content_hash = compute_normalized_content_hash(messages, old_x_url)

            # Step 1: Download & upload ALL media before deleting old tweets
            uploaded_media_ids_per_segment: list[list[str] | None] = []
            for segment in evaluated.plan.segments:
                if segment.media_batch and segment.media_batch.items:
                    ids: list[str] = []
                    for media_item in segment.media_batch.items:
                        media_id = await self._upload_media_item_to_x(media_item)
                        ids.append(media_id)
                    uploaded_media_ids_per_segment.append(ids)
                else:
                    uploaded_media_ids_per_segment.append(None)

            # Step 2: If resyncing, delete old X tweet chain now that new media are ready
            if is_resync and group["x_post_ids_json"]:
                old_ids = json.loads(group["x_post_ids_json"])
                if isinstance(old_ids, list):
                    for old_id in old_ids:
                        await self._x_client.delete_tweet(str(old_id), ignore_not_found=True)

            # Step 3: Publish thread segments sequentially
            reply_to_tweet_id = await self._resolve_parent_tweet_id(
                evaluated.reply_to_channel_message_id
            )
            resolved_username = self._x_client.username

            for idx, segment in enumerate(evaluated.plan.segments):
                media_ids = uploaded_media_ids_per_segment[idx]
                created = await self._x_client.create_tweet(
                    text=segment.text,
                    media_ids=media_ids,
                    reply_to=reply_to_tweet_id,
                )
                created_tweet_ids.append(created.id)
                reply_to_tweet_id = created.id
                if created.username and not resolved_username:
                    resolved_username = created.username

            first_tweet_id = created_tweet_ids[0]
            x_url = (
                f"https://x.com/{resolved_username}/status/{first_tweet_id}"
                if resolved_username
                else f"https://x.com/i/status/{first_tweet_id}"
            )

            # Step 4: Persist forwarded state & hash BEFORE editing Telegram channel post
            # so the resulting edited_channel_post immediately hits the self-edit guard
            now = self._now_ms()
            await self._storage.execute(
                """
                UPDATE post_groups
                SET status = 'forwarded',
                    button_msg_id = CASE WHEN ? = 0 THEN NULL ELSE button_msg_id END,
                    resync_button_msg_id = CASE WHEN ? = 1 THEN NULL ELSE resync_button_msg_id END,
                    x_post_ids_json = ?,
                    x_url = ?,
                    forwarded_content_hash = ?,
                    updated_at = ?
                WHERE group_key = ?
                """,
                (
                    1 if is_resync else 0,
                    1 if is_resync else 0,
                    json.dumps(created_tweet_ids),
                    x_url,
                    content_hash,
                    now,
                    group_key,
                ),
            )

            # Step 5: Delete confirmation button message in discussion group
            if active_button_msg_id is not None:
                await self._safe_delete_message(self._discussion_group_id, active_button_msg_id)

            # Step 6: Append "\n\n[**在 X 上查看**](x_url)" to original channel message
            target_channel_msg = next(
                (m for m in messages if int(m["message_id"]) == evaluated.caption_message_id),
                messages[0],
            )
            primary_disc_id = (
                int(group["primary_discussion_msg_id"])
                if group["primary_discussion_msg_id"] is not None
                else None
            )
            await self._append_footer_to_channel_post(
                target_channel_msg, x_url, old_x_url, primary_disc_id
            )
            logger.info("转发成功: group=%s, tweets=%s, url=%s", group_key, created_tweet_ids, x_url)

        except Exception as exc:
            logger.exception("发布到 X 失败 (group=%s, mode=%s)", group_key, mode)

            # Best-effort rollback of partial tweets created in this failed attempt
            for tweet_id in created_tweet_ids:
                try:
                    await self._x_client.delete_tweet(tweet_id, ignore_not_found=True)
                except Exception:
                    logger.warning("回滚删除半成品推文 %s 失败", tweet_id)

            await self._storage.execute(
                "UPDATE post_groups SET status = ?, updated_at = ? WHERE group_key = ?",
                (revert_status, self._now_ms(), group_key),
            )

            err_msg = str(exc) or exc.__class__.__name__
            truncated_err = f"{err_msg[:350]}…" if len(err_msg) > 350 else err_msg

            if active_button_msg_id is not None:
                try:
                    await self._telegram.edit_message_text(
                        chat_id=self._discussion_group_id,
                        message_id=active_button_msg_id,
                        text=(
                            f"❌ {'同步更新' if is_resync else '转发'}到 X 失败，请稍后重试。\n"
                            f"错误详情：{truncated_err}"
                        ),
                        reply_markup={
                            "inline_keyboard": [
                                [
                                    {
                                        "text": (
                                            RESYNC_BUTTON_LABEL
                                            if is_resync
                                            else FORWARD_BUTTON_LABEL
                                        ),
                                        "callback_data": f"{mode}:{group_key}",
                                    }
                                ]
                            ]
                        },
                        link_preview_options={"is_disabled": True},
                    )
                except Exception:
                    logger.warning("更新失败提示消息时出错 (msg_id=%s)", active_button_msg_id)

    async def _append_footer_to_channel_post(
        self,
        target_msg: dict[str, Any],
        x_url: str,
        old_x_url: str | None,
        discussion_msg_id: int | None,
    ) -> None:
        plan = build_channel_footer_edit(target_msg, x_url, old_x_url)
        if not plan.ok:
            reason = (
                f"原频道消息追加链接后超出 Telegram {plan.max_length} 字符上限"
                if plan.reason == "EXCEEDS_LIMIT"
                else "原频道消息类型不支持编辑"
            )
            await self._send_footer_fallback_notice(discussion_msg_id, x_url, reason)
            return

        try:
            if plan.method == "editMessageText":
                await self._telegram.edit_message_text(
                    chat_id=plan.chat_id,
                    message_id=plan.message_id,
                    text=plan.text or "",
                    entities=plan.entities,
                    link_preview_options=plan.link_preview_options,
                )
            else:
                await self._telegram.edit_message_caption(
                    chat_id=plan.chat_id,
                    message_id=plan.message_id,
                    caption=plan.caption or "",
                    caption_entities=plan.caption_entities,
                    show_caption_above_media=plan.show_caption_above_media,
                )
        except TelegramApiError as err:
            if err.is_message_not_modified:
                return
            reason = (
                "原频道消息追加链接后超出 Telegram 字数上限"
                if err.is_message_too_long
                else f"编辑原频道消息失败（{err}）"
            )
            await self._send_footer_fallback_notice(discussion_msg_id, x_url, reason)
        except Exception as err:
            await self._send_footer_fallback_notice(
                discussion_msg_id, x_url, f"编辑原频道消息失败（{err}）"
            )

    async def _send_footer_fallback_notice(
        self,
        discussion_msg_id: int | None,
        x_url: str,
        reason: str,
    ) -> None:
        if discussion_msg_id is None:
            return
        try:
            await self._telegram.send_message(
                chat_id=self._discussion_group_id,
                text=f"已转发至 X：{x_url}\n（未自动回写原频道链接：{reason}）",
                reply_parameters={
                    "message_id": discussion_msg_id,
                    "allow_sending_without_reply": True,
                },
                link_preview_options={"is_disabled": True},
            )
        except Exception:
            logger.warning("发送讨论组兜底链接消息失败")

    async def _safe_delete_message(self, chat_id: int, message_id: int) -> None:
        try:
            await self._telegram.delete_message(chat_id, message_id)
        except TelegramApiError as err:
            if err.is_message_to_delete_not_found:
                return
            logger.error("删除确认按钮消息失败 (msg_id=%s): %s", message_id, err)
        except Exception as err:
            logger.error("删除确认按钮消息失败 (msg_id=%s): %s", message_id, err)
