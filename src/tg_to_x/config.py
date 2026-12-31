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
    cloudflare_account_id: str
    cloudflare_d1_database_id: str
    cloudflare_api_token: str
    x_cookies_file: str | None = "cookies.json"
    x_auth_token: str | None = None
    x_ct0: str | None = None
    x_impersonate: str = "chrome124"
    x_language: str = "zh-CN"
    x_user_agent: str | None = None
    x_proxy: str | None = None
    telegram_proxy: str | None = None
    cloudflare_proxy: str | None = None
    health_host: str = "0.0.0.0"
    health_port: int = 10000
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

    cloudflare_account_id = _require_env("CLOUDFLARE_ACCOUNT_ID")
    cloudflare_d1_database_id = _require_env("CLOUDFLARE_D1_DATABASE_ID")
    cloudflare_api_token = _require_env("CLOUDFLARE_API_TOKEN")

    cookies_file = (os.getenv("X_COOKIES_FILE") or "").strip() or None
    x_auth_token = (os.getenv("X_AUTH_TOKEN") or "").strip() or None
    x_ct0 = (os.getenv("X_CT0") or "").strip() or None

    if cookies_file is None and x_auth_token is None:
        for default_path in ("/etc/secrets/cookies.json", "cookies.json"):
            if Path(default_path).exists():
                cookies_file = default_path
                break
        if cookies_file is None:
            raise ValueError(
                "必须配置 X 认证信息：请设置 X_COOKIES_FILE（如 /etc/secrets/cookies.json）或 X_AUTH_TOKEN"
            )

    poll_timeout_raw = (os.getenv("POLL_TIMEOUT") or "30").strip()
    try:
        poll_timeout = max(5, min(60, int(poll_timeout_raw)))
    except ValueError as exc:
        raise ValueError(f"POLL_TIMEOUT 必须是整数，当前值: {poll_timeout_raw!r}") from exc

    health_port_raw = (os.getenv("HEALTH_PORT") or os.getenv("PORT") or "10000").strip()
    try:
        health_port = int(health_port_raw)
        if health_port < 0 or health_port > 65535:
            raise ValueError
    except ValueError as exc:
        raise ValueError(f"HEALTH_PORT / PORT 必须是 0~65535 整数，当前值: {health_port_raw!r}") from exc

    return BotConfig(
        telegram_bot_token=telegram_bot_token,
        telegram_channel_id=telegram_channel_id,
        telegram_discussion_group_id=telegram_discussion_group_id,
        cloudflare_account_id=cloudflare_account_id,
        cloudflare_d1_database_id=cloudflare_d1_database_id,
        cloudflare_api_token=cloudflare_api_token,
        x_cookies_file=cookies_file,
        x_auth_token=x_auth_token,
        x_ct0=x_ct0,
        x_impersonate=(os.getenv("X_IMPERSONATE") or "chrome124").strip() or "chrome124",
        x_language=(os.getenv("X_LANGUAGE") or "zh-CN").strip() or "zh-CN",
        x_user_agent=(os.getenv("X_USER_AGENT") or "").strip() or None,
        x_proxy=(os.getenv("X_PROXY") or "").strip() or None,
        telegram_proxy=(os.getenv("TELEGRAM_PROXY") or "").strip() or None,
        cloudflare_proxy=(os.getenv("CLOUDFLARE_PROXY") or "").strip() or None,
        health_host=(os.getenv("HEALTH_HOST") or "0.0.0.0").strip() or "0.0.0.0",
        health_port=health_port,
        poll_timeout=poll_timeout,
        log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper() or "INFO",
    )
