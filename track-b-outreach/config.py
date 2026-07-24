"""Shared configuration + DB helper for Track B (cold-email outreach).

The three Track B scripts (``clean_csv.py``, ``personalize.py``, ``send.py``)
all read the same env vars and talk to the same Postgres, so the ``Settings``
object and the asyncpg ``connect`` helper live here instead of being copy-pasted.

Env var names come verbatim from CONTRACT.md §3; table/columns from §4.
Plan: ../PRoject-Plans/Arch/20-COLD-EMAIL-OUTREACH.md
"""

from __future__ import annotations

from functools import lru_cache

import asyncpg
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings, read from environment / ``.env`` (never committed).

    Field names map case-insensitively to the CONTRACT §3 env var names
    (e.g. ``gemini_api_key`` -> ``GEMINI_API_KEY``). The extra ``outreach_*``
    knobs are Track-B-local tuning for warm-up and pacing; they have safe
    defaults so nothing breaks if they are unset.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- LLM (CONTRACT §3) ---
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-latest"

    # --- Database (CONTRACT §3) ---
    database_url: str = "postgresql://recruiter:recruiter@postgres:5432/recruiter"

    # --- SMTP / mail (CONTRACT §3) ---
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = ""

    # --- Track B behaviour (CONTRACT §3) ---
    daily_email_throttle: int = 15
    outreach_csv_path: str = "../sheet_20260720_171706_generated_by_Kimi_AI.csv"
    data_dir: str = "/data"

    # --- Track-B-local knobs (safe defaults; not secrets) ---
    # Arm switch for real sending. Defaults FALSE so an accidental `send.py`
    # can never put mail on the wire: this list is contacted exactly once, and
    # an unintended run is unrecoverable. Set true only for the real campaign.
    outreach_enabled: bool = False
    # Path to the tailored CV PDF to attach. Defaults under DATA_DIR/resumes.
    outreach_cv_path: str = ""
    # Warm-up: start small and ramp so a fresh domain isn't flagged on day one.
    outreach_warmup_initial: int = 10
    outreach_warmup_daily_step: int = 5
    # Randomized human-like delay between sends (seconds).
    outreach_min_delay_sec: float = 45.0
    outreach_max_delay_sec: float = 120.0

    def cv_path(self) -> str:
        """Resolved path to the CV PDF to attach (env override or default)."""
        return self.outreach_cv_path or f"{self.data_dir.rstrip('/')}/resumes/backend_v1.pdf"


@lru_cache
def get_settings() -> Settings:
    """Return a cached ``Settings`` instance (read once per process)."""
    return Settings()


async def connect(settings: Settings | None = None) -> asyncpg.Connection:
    """Open a single asyncpg connection to the outreach database.

    Scripts are short-lived batch jobs, so a single connection is simpler and
    cheaper than a pool. Caller is responsible for ``await conn.close()``.
    """
    settings = settings or get_settings()
    return await asyncpg.connect(settings.database_url)
