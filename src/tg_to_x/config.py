from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class BotConfig:
    telegram_bot_token: str
    telegram_channel_id: int
    telegram_discussion_group_id: int
    x_cookies_file: str | None = "cookies.json"
    x_auth_token: str | None = None
    x_ct0: str | None = None
    x_impersonate: str = "chrome124"
    x_language: str = "en-US"
    x_proxy: str | None = None
    telegram_proxy: str | None = None
    database_path: str = "data/bot.db"
    poll_timeout: int = 30
    log_level: str = "INFO"


def _require_env(name: str) -> str:
    val = (os.getenv(name) or "").strip()
    if not val:
        raise ValueError(f"缺少必填环境变量: {name}")
    return val


def _require_int_env(name: str) -> int:
    raw = _require_env(name)
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是整数，当前值: {raw!r}") from exc


def load_config(env_file: str | Path | None = None) -> BotConfig:
    """Loads configuration from `.env` (if present) and environment variables."""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        load_dotenv(override=False)

    telegram_bot_token = _require_env("TELEGRAM_BOT_TOKEN")
    telegram_channel_id = _require_int_env("TELEGRAM_CHANNEL_ID")
    telegram_discussion_group_id = _require_int_env("TELEGRAM_DISCUSSION_GROUP_ID")

    cookies_file = (os.getenv("X_COOKIES_FILE") or "").strip() or None
    x_auth_token = (os.getenv("X_AUTH_TOKEN") or "").strip() or None
    x_ct0 = (os.getenv("X_CT0") or "").strip() or None

    if cookies_file is None and x_auth_token is None:
        # Default fallback path if user didn't explicitly unset it
        if Path("cookies.json").exists():
            cookies_file = "cookies.json"
        else:
            raise ValueError(
                "必须配置 X 认证信息：请设置 X_COOKIES_FILE（如 cookies.json）或 X_AUTH_TOKEN"
            )

    poll_timeout_raw = (os.getenv("POLL_TIMEOUT") or "30").strip()
    try:
        poll_timeout = max(5, min(60, int(poll_timeout_raw)))
    except ValueError as exc:
        raise ValueError(f"POLL_TIMEOUT 必须是整数，当前值: {poll_timeout_raw!r}") from exc

    return BotConfig(
        telegram_bot_token=telegram_bot_token,
        telegram_channel_id=telegram_channel_id,
        telegram_discussion_group_id=telegram_discussion_group_id,
        x_cookies_file=cookies_file,
        x_auth_token=x_auth_token,
        x_ct0=x_ct0,
        x_impersonate=(os.getenv("X_IMPERSONATE") or "chrome124").strip() or "chrome124",
        x_language=(os.getenv("X_LANGUAGE") or "en-US").strip() or "en-US",
        x_proxy=(os.getenv("X_PROXY") or "").strip() or None,
        telegram_proxy=(os.getenv("TELEGRAM_PROXY") or "").strip() or None,
        database_path=(os.getenv("DATABASE_PATH") or "data/bot.db").strip() or "data/bot.db",
        poll_timeout=poll_timeout,
        log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper() or "INFO",
    )
