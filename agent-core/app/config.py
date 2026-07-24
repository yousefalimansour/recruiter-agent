"""Application configuration via pydantic-settings.

Reads every environment variable relevant to agent-core from CONTRACT.md §3.
No secrets live in code; values come from the process environment (populated
from ``.env`` in local/dev, and from the platform env in production).

See ../PRoject-Plans/Arch/01-SYSTEM-ARCHITECTURE.md §7 (secrets) and CONTRACT.md §3.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed view over the process environment.

    Field names are lowercase; the matching env var is the uppercase name
    (``case_sensitive=False``). Unknown env vars are ignored so this class can
    coexist with vars owned by other services (n8n, playwright-svc).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- LLM (Google Gemini) ---
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-latest"
    gemini_embed_model: str = "text-embedding-004"

    # --- Database ---
    database_url: str = "postgresql://recruiter:recruiter@postgres:5432/recruiter"

    # --- Telegram ---
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # --- Services ---
    agent_core_url: str = "http://agent-core:8000"
    playwright_svc_url: str = "http://playwright-svc:8080"
    data_dir: str = "/data"

    # --- Frontend (recruiter-web) ---
    # Allowed CORS origin for the dashboard read-endpoints. Default ``*`` for
    # dev; set to the deployed Vercel origin in production.
    frontend_origin: str = "*"

    # --- Apply behavior ---
    dry_run: bool = True
    daily_application_cap: int = 50
    score_apply_threshold: int = 80
    score_review_threshold: int = 65

    # --- Track B email ---
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = ""
    daily_email_throttle: int = 15
    outreach_csv_path: str = Field(
        default="../sheet_20260720_171706_generated_by_Kimi_AI.csv"
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a process-wide cached :class:`Settings` instance.

    Cached so the environment is parsed once. Tests that need a fresh read
    (e.g. after monkeypatching env vars) can call ``get_settings.cache_clear()``.
    """

    return Settings()
