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

    # --- LLM routing ---
    # "auto" (prefer OpenRouter when its key is set, fall back to Gemini),
    # "openrouter", or "gemini". app.llm fails over on rate-limit errors.
    llm_provider: str = "auto"

    # --- LLM (Google Gemini) ---
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-latest"
    gemini_embed_model: str = "text-embedding-004"
    # Free tier throttles per minute; ~4s spacing keeps batch runs under it.
    gemini_min_interval_sec: float = 4.0
    gemini_daily_cap: int = 0  # 0 = no local cap

    # --- LLM (OpenRouter) ---
    openrouter_api_key: str = ""
    openrouter_model: str = "openai/gpt-oss-20b:free"
    # ":free" endpoints allow 20 requests/minute. Failed requests still count,
    # so we pace locally rather than discovering the ceiling with a 429.
    openrouter_rpm: int = 20
    # Daily request cap OpenRouter applies to free models: 50 while lifetime
    # credits are under $10, 1000 after a one-time $10 purchase. Raise this
    # only to match your actual account tier.
    openrouter_daily_cap: int = 50
    openrouter_site_url: str = ""
    openrouter_app_name: str = "recruiter-agent"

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
