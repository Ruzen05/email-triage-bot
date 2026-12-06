"""Typed application configuration loaded from environment and `.env`."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

LLMProvider = Literal["auto", "ollama", "gemini", "openai", "heuristic"]
ResolvedLLMProvider = Literal["ollama", "gemini", "openai", "heuristic"]


def _parse_int(value: str | None, default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _parse_csv(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    items = [part.strip().lower() for part in value.split(",") if part.strip()]
    return tuple(dict.fromkeys(items))


def _normalize_provider(value: str | None) -> LLMProvider:
    candidate = (value or "auto").strip().lower()
    if candidate in ("auto", "ollama", "gemini", "openai", "heuristic"):
        return candidate  # type: ignore[return-value]
    return "auto"


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Immutable configuration for Email Triage Bot."""

    database_path: Path = Path("data/email_triage.db")
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    vip_senders: tuple[str, ...] = ()
    llm_provider: LLMProvider = "auto"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    discord_webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    urgent_threshold: int = 4
    web_host: str = "127.0.0.1"
    web_port: int = 8080

    def resolve_provider(self) -> ResolvedLLMProvider:
        """Resolve `"auto"` to a concrete provider based on available credentials."""
        if self.llm_provider != "auto":
            return self.llm_provider
        if self.gemini_api_key:
            return "gemini"
        if self.openai_api_key:
            return "openai"
        if os.getenv("OLLAMA_BASE_URL") or os.getenv("OLLAMA_MODEL"):
            return "ollama"
        return "heuristic"

    @property
    def imap_configured(self) -> bool:
        """Return True when minimum IMAP connection parameters are set."""
        return bool(self.imap_host and self.imap_user and self.imap_password)

    @property
    def discord_configured(self) -> bool:
        """Return True when a Discord webhook URL is configured."""
        return bool(self.discord_webhook_url)

    @property
    def telegram_configured(self) -> bool:
        """Return True when both Telegram bot token and chat ID are configured."""
        return bool(self.telegram_bot_token and self.telegram_chat_id)


def load_config(env_file: Path | str | None = None, *, override: bool = False) -> AppConfig:
    """Load `AppConfig` from `.env` (if present) and process environment variables."""
    if env_file is not None:
        load_dotenv(dotenv_path=Path(env_file), override=override)
    else:
        load_dotenv(override=override)

    threshold = _parse_int(os.getenv("URGENT_THRESHOLD"), 4)
    threshold = max(1, min(5, threshold))

    return AppConfig(
        database_path=Path(os.getenv("DATABASE_PATH", "data/email_triage.db")),
        imap_host=os.getenv("IMAP_HOST", "").strip(),
        imap_port=_parse_int(os.getenv("IMAP_PORT"), 993),
        imap_user=os.getenv("IMAP_USER", "").strip(),
        imap_password=os.getenv("IMAP_PASSWORD", ""),
        imap_folder=os.getenv("IMAP_FOLDER", "INBOX").strip() or "INBOX",
        vip_senders=_parse_csv(os.getenv("VIP_SENDERS")),
        llm_provider=_normalize_provider(os.getenv("LLM_PROVIDER")),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip().rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2").strip() or "llama3.2",
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip() or "gemini-2.0-flash",
        openai_base_url=(
            os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
        ),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
        discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", "").strip(),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        urgent_threshold=threshold,
        web_host=os.getenv("WEB_HOST", "127.0.0.1").strip() or "127.0.0.1",
        web_port=_parse_int(os.getenv("WEB_PORT"), 8080),
    )
