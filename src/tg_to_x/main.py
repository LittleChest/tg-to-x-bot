from __future__ import annotations

import asyncio
import logging
import signal
import sys
import time

from .clients.telegram import TelegramApiError, TelegramClient
from .clients.x_twifork import TwiforkXClient
from .config import BotConfig, load_config
from .coordinator import BotCoordinator
from .health import start_health_server
from .storage import CloudflareD1Storage

logger = logging.getLogger(__name__)

ALLOWED_UPDATES = [
    "channel_post",
    "edited_channel_post",
    "message",
    "callback_query",
]


async def _timer_loop(coordinator: BotCoordinator, stop_event: asyncio.Event) -> None:
    """Runs debounced album aggregation & confirmation-button dispatch timers."""
    while not stop_event.is_set():
        coordinator.timer_wake_event.clear()
        try:
            await coordinator.process_pending_timers()
        except Exception:
            logger.exception("处理延迟聚合任务时发生错误")

        try:
            next_at = await coordinator.next_timer_at_ms()
        except Exception:
            logger.exception("查询下一次聚合触发时间失败，5 秒后重试")
            next_at = int(time.time() * 1000) + 5000

        if next_at is None:
            wait_sec: float | None = None
        else:
            now_ms = int(time.time() * 1000)
            wait_sec = max(0.05, (next_at - now_ms) / 1000.0)

        wake_task = asyncio.create_task(coordinator.timer_wake_event.wait())
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            await asyncio.wait(
                {wake_task, stop_task},
                timeout=wait_sec,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for t in (wake_task, stop_task):
                if not t.done():
                    t.cancel()


async def _poll_loop(
    *,
    telegram: TelegramClient,
    coordinator: BotCoordinator,
    storage: CloudflareD1Storage,
    poll_timeout: int,
    stop_event: asyncio.Event,
) -> None:
    """Long-polls Telegram Bot API `getUpdates` and persists offset in Cloudflare D1."""
    last_update_id = await storage.get_last_update_id()
    offset = last_update_id + 1 if last_update_id is not None else None
    backoff = 1.0

    logger.info("开始 Telegram getUpdates 长轮询 (offset=%s, timeout=%ss)", offset, poll_timeout)

    while not stop_event.is_set():
        try:
            updates = await telegram.get_updates(
                offset=offset,
                timeout=poll_timeout,
                allowed_updates=ALLOWED_UPDATES,
            )
            backoff = 1.0
        except asyncio.CancelledError:
            raise
        except TelegramApiError as err:
            delay = float(err.retry_after) if err.retry_after else backoff
            logger.warning("getUpdates 接口错误: %s，%.1f 秒后重试", err, delay)
            backoff = min(backoff * 2.0, 30.0)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            continue
        except Exception as err:
            logger.warning("getUpdates 网络异常: %s，%.1f 秒后重试", err, backoff)
            delay = backoff
            backoff = min(backoff * 2.0, 30.0)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            continue

        if not updates:
            continue

        last_processed_id: int | None = None
        try:
            for update in updates:
                update_id = int(update["update_id"])
                try:
                    await coordinator.handle_update(update)
                except Exception:
                    logger.exception("处理 update_id=%s 时发生未捕获异常", update_id)
                finally:
                    last_processed_id = update_id
                    offset = update_id + 1
        finally:
            if last_processed_id is not None:
                try:
                    await storage.set_last_update_id(last_processed_id, int(time.time() * 1000))
                except Exception:
                    logger.exception("持久化 update_id=%s 到 Cloudflare D1 失败", last_processed_id)


async def run_bot(config: BotConfig) -> None:
    storage = CloudflareD1Storage(
        account_id=config.cloudflare_account_id,
        database_id=config.cloudflare_d1_database_id,
        api_token=config.cloudflare_api_token,
        proxy=config.cloudflare_proxy,
    )
    telegram = TelegramClient(config.telegram_bot_token, proxy=config.telegram_proxy)
    x_client = TwiforkXClient(
        language=config.x_language,
        impersonate=config.x_impersonate,
        user_agent=config.x_user_agent,
        proxy=config.x_proxy,
    )

    health_server: asyncio.AbstractServer | None = None

    try:
        if config.health_port > 0:
            health_server = await start_health_server(
                host=config.health_host,
                port=config.health_port,
            )

        await storage.init_schema()
        logger.info("Cloudflare D1 已连接并完成表结构初始化 (db=%s)", config.cloudflare_d1_database_id)

        x_client.load_auth(
            cookies_file=config.x_cookies_file,
            auth_token=config.x_auth_token,
            ct0=config.x_ct0,
        )
        username = await x_client.verify_session()
        logger.info(
            "X 会话校验成功 (username=%s, impersonate=%s)",
            username or "<unknown>",
            config.x_impersonate,
        )

        me = await telegram.get_me()
        logger.info("Telegram Bot 已连接: @%s (id=%s)", me.get("username"), me.get("id"))

        # Clear any stale webhook so getUpdates never hits 409 Conflict
        await telegram.delete_webhook(drop_pending_updates=False)
        logger.info("已确保清除旧 Webhook，切换到 getUpdates 轮询模式")

        coordinator = BotCoordinator(
            storage=storage,
            channel_id=config.telegram_channel_id,
            discussion_group_id=config.telegram_discussion_group_id,
            telegram=telegram,
            x_client=x_client,
        )
        await coordinator.recover_interrupted_jobs()

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                # Windows fallback
                pass

        timer_task = asyncio.create_task(_timer_loop(coordinator, stop_event))
        poll_task = asyncio.create_task(
            _poll_loop(
                telegram=telegram,
                coordinator=coordinator,
                storage=storage,
                poll_timeout=config.poll_timeout,
                stop_event=stop_event,
            )
        )

        await stop_event.wait()
        logger.info("收到退出信号，正在优雅关闭…")
        poll_task.cancel()
        timer_task.cancel()
        await asyncio.gather(poll_task, timer_task, return_exceptions=True)
        await coordinator.wait_for_background_tasks(timeout=15.0)
    finally:
        if health_server is not None:
            health_server.close()
            await health_server.wait_closed()
        await telegram.aclose()
        await storage.aclose()


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # Keep httpx from logging full Telegram bot token / API URLs at INFO level
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def run() -> None:
    try:
        config = load_config()
    except Exception as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        sys.exit(1)

    _configure_logging(config.log_level)
    try:
        asyncio.run(run_bot(config))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        logger.error("机器人异常退出: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    run()
