"""
Zentrale Konfiguration für FabBot – Issue #120.

Alle Env-Vars an einem Ort, typsicher via pydantic-settings.
Zugriff ausschließlich über get_settings() – nie os.getenv() direkt.

get_settings() ist lru_cache'd (eine Instanz pro Prozess).
In Tests: get_settings.cache_clear() vor jedem Test (conftest.py-Fixture).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings


def _default_knowledge_dir() -> str:
    return str(Path.home() / "Documents" / "Wissen")


class Settings(BaseSettings):
    # ── LLM ──────────────────────────────────────────────────────────────────
    # ANTHROPIC_API_KEY wird direkt von langchain-anthropic aus os.environ gelesen.
    anthropic_model_sonnet: str = "claude-sonnet-5-5"
    anthropic_model_haiku: str = "claude-haiku-5-5"

    # ── LangSmith Telemetry ───────────────────────────────────────────────────
    langchain_tracing_v2: str = ""
    langchain_api_key: SecretStr = SecretStr("")
    langchain_project: str = "FabBot"
    langchain_endpoint: str = "https://api.smith.langchain.com"

    # ── Web-Search APIs ───────────────────────────────────────────────────────
    tavily_api_key: SecretStr | None = None
    brave_api_key: SecretStr | None = None

    # ── OpenAI ────────────────────────────────────────────────────────────────
    openai_api_key: SecretStr = SecretStr("")
    openai_tts_voice: str = "nova"
    openai_tts_model: str = "tts-1"

    # ── Storage / Retrieval ───────────────────────────────────────────────────
    knowledge_dir: str = Field(default_factory=_default_knowledge_dir)

    # ── Chat ──────────────────────────────────────────────────────────────────
    chat_context_window: int = 20
    memory_nudge_interval: int = 10
    profile_snapshot_ttl: float = 300.0
    fabbot_extra_paths: str = ""
    agent_result_max_chars: int = 2000
    agent_result_ttl_turns: int = 1

    # ── Telegram ──────────────────────────────────────────────────────────────
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_allowed_user_ids: str = ""
    telegram_chat_id: str = ""
    telegram_mfa_channel_id: str = ""

    # ── Flug-Bot (Phase 247) ──────────────────────────────────────────────────
    # Eigener Bot-Token + eigene Allowlist: Nutzer des Flug-Bots erreichen nie
    # Supervisor/Terminal. Ohne FLUG_BOT_TOKEN bleibt der Flug-Bot aus.
    flug_bot_token: SecretStr = SecretStr("")
    flug_allowed_user_ids: str = ""
    travelpayouts_token: SecretStr = SecretStr("")
    # Bewusst str: ein Tippfehler ("6h") darf Settings() – und damit FabBot –
    # nicht scheitern lassen; der Watcher parst defensiv.
    flug_watch_interval: str = "21600"
    # Phase 248: Live-Bestätigung von Alarmen bei Duffel. Nur Live-Token
    # (Test-Token liefern Fake-Flüge und werden ignoriert); Kappe in bot/flug/live.py.
    duffel_token: SecretStr = SecretStr("")

    # ── Scheduler-Zeiten ──────────────────────────────────────────────────────
    briefing_time: str = "07:30"
    health_check_time: str = "06:00"
    session_summary_time: str = "23:30"
    session_summary_min_messages: int = 10
    session_summary_max_chars: int = 600
    party_report_day: int = 2
    party_report_time: str = "20:00"
    evening_checkin_time: str = "21:00"
    mfa_watch_url: str = "https://www.mfa-in-berlin.de/ausbildungsplatz-finden"
    mfa_watch_interval: int = 3600
    evening_checkin_enabled: bool = True
    proactive_quiet_start: int = 22
    proactive_quiet_end: int = 8

    # ── TTS ───────────────────────────────────────────────────────────────────
    tts_enabled: bool = True

    # ── WhatsApp ──────────────────────────────────────────────────────────────
    wa_service_port: int = 8767

    # ── Watchdog ──────────────────────────────────────────────────────────────
    watchdog_auto_restart: bool = True
    watchdog_restart_delay_min: int = 5
    watchdog_max_restarts: int = 3

    # ── Media-Limits ──────────────────────────────────────────────────────────
    image_max_px: int = 1920
    image_max_bytes: int = 5_000_000
    pdf_max_bytes: int = 20_000_000
    pdf_max_chars: int = 100_000
    audio_max_bytes: int = 25_000_000

    # ── Focus-Mode ────────────────────────────────────────────────────────────
    focus_soft_mute_min: int = 15
    focus_hard_mute_min: int = 60

    model_config = {"extra": "ignore"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
