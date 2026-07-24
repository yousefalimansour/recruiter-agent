"""Runtime configuration for playwright-svc (pydantic-settings).

Env var names come straight from CONTRACT §3. No secrets live in code; only
``.env.example`` (owned by infra-builder) is committed. Importing this module
never touches the filesystem beyond reading env — directory creation is done
lazily by callers via :meth:`Settings.ensure_dirs`.

Plan refs: ``PRoject-Plans/Arch/12-PHASE-3-browser-apply.md`` §2 (headful +
Xvfb, storageState per ATS).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven settings.

    Only the vars this service actually needs are declared; unknown env vars are
    ignored (``extra="ignore"``) so the shared ``.env`` from CONTRACT §3 can be
    mounted wholesale without validation errors.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Shared data volume (CONTRACT §3) -------------------------------------
    data_dir: Path = Field(
        default=Path("/data"),
        validation_alias="DATA_DIR",
        description="Shared volume mounted in both services for resumes/screenshots.",
    )

    # --- Browser behaviour ----------------------------------------------------
    headless: bool = Field(
        default=False,
        validation_alias="HEADLESS",
        description=(
            "Run Chromium headless. Default False → headful under Xvfb, which is "
            "far less bot-flagged (Phase 3 §2). Override to True for CI/local."
        ),
    )
    browser_channel: str | None = Field(
        default=None,
        validation_alias="BROWSER_CHANNEL",
        description="Optional Chromium channel (e.g. 'chrome'). None = bundled Chromium.",
    )
    nav_timeout_ms: int = Field(
        default=45_000,
        validation_alias="NAV_TIMEOUT_MS",
        description="Default navigation/selector timeout in milliseconds.",
    )
    slow_mo_ms: int = Field(
        default=0,
        validation_alias="SLOW_MO_MS",
        description="Playwright slow-mo. Human pacing is done in code; keep 0 in prod.",
    )

    # --- Human-pacing knobs (Phase 3 §2 'no super-human timing') --------------
    min_action_delay_ms: int = Field(default=180, validation_alias="MIN_ACTION_DELAY_MS")
    max_action_delay_ms: int = Field(default=650, validation_alias="MAX_ACTION_DELAY_MS")
    min_keystroke_delay_ms: int = Field(default=35, validation_alias="MIN_KEYSTROKE_DELAY_MS")
    max_keystroke_delay_ms: int = Field(default=120, validation_alias="MAX_KEYSTROKE_DELAY_MS")

    # --- Server ---------------------------------------------------------------
    port: int = Field(default=8080, validation_alias="PORT")

    # --- Résumé template (produced by resume-builder at project root) ---------
    resume_template_dir: Path = Field(
        default=Path(__file__).resolve().parents[2] / "resume",
        validation_alias="RESUME_TEMPLATE_DIR",
        description="Directory holding template.html + template.css (CONTRACT §1 resume/).",
    )

    # --- Derived paths --------------------------------------------------------
    @property
    def sessions_dir(self) -> Path:
        """Where per-ATS ``storageState`` JSON files live (gitignored, runtime)."""
        return Path(__file__).resolve().parent / "sessions"

    @property
    def resumes_dir(self) -> Path:
        """Rendered résumé PDFs (shared with agent-core via ``/data``)."""
        return self.data_dir / "resumes"

    @property
    def screenshots_dir(self) -> Path:
        """Proof-of-submission / debug screenshots (CONTRACT §7, Phase 3 §7)."""
        return self.data_dir / "screenshots"

    @property
    def resume_template_html(self) -> Path:
        return self.resume_template_dir / "template.html"

    @property
    def resume_template_css(self) -> Path:
        return self.resume_template_dir / "template.css"

    def ensure_dirs(self) -> None:
        """Create the runtime output directories if missing (idempotent)."""
        for path in (self.sessions_dir, self.resumes_dir, self.screenshots_dir):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a process-wide cached :class:`Settings` instance."""
    return Settings()
