"""Browser lifecycle, per-ATS sessions, and human-like interaction helpers.

Design (Phase 3 §2):
  * One Playwright + one Chromium browser per process (started lazily).
  * Headful under Xvfb by default (``HEADLESS`` overrides) — headless Chromium
    is more fingerprintable.
  * ``storageState`` persisted per ``ats_type`` under ``app/sessions/`` so we do
    not re-login every run; saved on context close.
  * Human pacing: randomized delays, real typing cadence, scroll-before-click.
    This runs at *runtime* (not inside an n8n workflow) so using ``random`` is
    correct and expected.

Nothing here talks to the DB or agent-core; it only drives the browser and
writes artifacts to the shared ``/data`` volume.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

from playwright.async_api import (
    Browser,
    BrowserContext,
    Locator,
    Page,
    Playwright,
    async_playwright,
)

from .config import Settings, get_settings

# A modern, realistic desktop UA + viewport. Keeping these stable-but-real is
# better anti-bot hygiene than randomizing every request (Phase 3 §3).
_DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_DEFAULT_VIEWPORT = {"width": 1440, "height": 900}
_DEFAULT_LOCALE = "en-US"
_DEFAULT_TIMEZONE = "America/New_York"


class BrowserManager:
    """Owns the Playwright driver + a single shared Chromium browser.

    Contexts are created per apply/render call. A ``storageState`` file is loaded
    (if present) and re-saved on close so ATS logins survive across runs. Access
    is serialized with an async lock to keep pacing human and resource use bounded
    (Phase 3 §2 'one application at a time per context; cap concurrency').
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._start_lock = asyncio.Lock()
        # Serialize browser work; keeps timing human and memory bounded.
        self._work_lock = asyncio.Lock()

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Start Playwright + launch Chromium (idempotent, lazy-safe)."""
        if self._browser is not None:
            return
        async with self._start_lock:
            if self._browser is not None:  # double-checked under lock
                return
            self._settings.ensure_dirs()
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=self._settings.headless,
                channel=self._settings.browser_channel,
                slow_mo=self._settings.slow_mo_ms or 0,
                args=[
                    "--no-sandbox",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                ],
            )

    async def stop(self) -> None:
        """Close the browser + Playwright driver (idempotent)."""
        with contextlib.suppress(Exception):
            if self._browser is not None:
                await self._browser.close()
        with contextlib.suppress(Exception):
            if self._playwright is not None:
                await self._playwright.stop()
        self._browser = None
        self._playwright = None

    async def is_healthy(self) -> bool:
        """True if the browser is started and still connected."""
        return self._browser is not None and self._browser.is_connected()

    # -- sessions ------------------------------------------------------------

    def _state_path(self, ats_type: str) -> Path:
        """Return the ``storageState`` path for an ATS (one file per platform)."""
        safe = "".join(c for c in ats_type.lower() if c.isalnum() or c in ("-", "_")) or "default"
        return self._settings.sessions_dir / f"{safe}.json"

    async def refresh_session(self, ats_type: str) -> None:
        """(Re)establish a session for an ATS by writing a fresh storageState.

        The public ATS forms this service targets (Greenhouse/Lever/Ashby) do not
        require login, so a "refresh" simply resets any stale cookies to a clean
        state. When authenticated ATS (e.g. Workday) are added, this is where an
        interactive/credentialed re-login would populate the state file. Kept
        deterministic and side-effect-light so the ``POST /session/refresh``
        endpoint always succeeds for the supported ATS.
        """
        await self.start()
        assert self._browser is not None
        self._settings.ensure_dirs()
        context = await self._new_context(storage_state=None)
        try:
            await context.storage_state(path=str(self._state_path(ats_type)))
        finally:
            await context.close()

    async def _new_context(self, storage_state: str | None) -> BrowserContext:
        """Create a context with realistic fingerprint defaults."""
        assert self._browser is not None
        context = await self._browser.new_context(
            user_agent=_DEFAULT_UA,
            viewport=_DEFAULT_VIEWPORT,
            locale=_DEFAULT_LOCALE,
            timezone_id=_DEFAULT_TIMEZONE,
            storage_state=storage_state,
        )
        context.set_default_timeout(self._settings.nav_timeout_ms)
        context.set_default_navigation_timeout(self._settings.nav_timeout_ms)
        return context

    @contextlib.asynccontextmanager
    async def session(self, ats_type: str) -> AsyncIterator[Page]:
        """Yield a fresh page bound to the ATS session; persist state on exit.

        Serialized via ``_work_lock`` so only one application runs at a time.
        Loads the ATS ``storageState`` if it exists and re-saves it afterwards.
        """
        await self.start()
        async with self._work_lock:
            state_file = self._state_path(ats_type)
            context = await self._new_context(
                storage_state=str(state_file) if state_file.exists() else None,
            )
            page = await context.new_page()
            try:
                yield page
            finally:
                with contextlib.suppress(Exception):
                    self._settings.ensure_dirs()
                    await context.storage_state(path=str(state_file))
                with contextlib.suppress(Exception):
                    await context.close()

    @contextlib.asynccontextmanager
    async def blank_page(self) -> AsyncIterator[Page]:
        """Yield a throwaway page with no persisted session (used by /render)."""
        await self.start()
        async with self._work_lock:
            context = await self._new_context(storage_state=None)
            page = await context.new_page()
            try:
                yield page
            finally:
                with contextlib.suppress(Exception):
                    await context.close()


# ---------------------------------------------------------------------------
# Human-like pacing helpers (module-level so playbooks can import them).
# ---------------------------------------------------------------------------


async def human_pause(min_ms: int | None = None, max_ms: int | None = None) -> None:
    """Sleep a randomized, human-scale interval between actions."""
    s = get_settings()
    lo = s.min_action_delay_ms if min_ms is None else min_ms
    hi = s.max_action_delay_ms if max_ms is None else max_ms
    if hi < lo:
        lo, hi = hi, lo
    await asyncio.sleep(random.randint(lo, hi) / 1000.0)


async def human_type(locator: Locator, text: str) -> None:
    """Type into a field with a realistic per-keystroke cadence."""
    s = get_settings()
    await scroll_and_click(locator)
    with contextlib.suppress(Exception):
        await locator.fill("")  # clear pre-filled values before typing
    await locator.type(text, delay=random.randint(s.min_keystroke_delay_ms, s.max_keystroke_delay_ms))
    await human_pause()


async def scroll_and_click(locator: Locator) -> None:
    """Scroll a target into view, pause, then click — no super-human jumps."""
    with contextlib.suppress(Exception):
        await locator.scroll_into_view_if_needed()
    await human_pause(80, 260)
    await locator.click()


async def upload_file(locator: Locator, path: str | Path) -> None:
    """Attach a file via the (possibly hidden) ``<input type=file>``.

    Uses ``set_input_files`` directly on the input element, which works even for
    drag-drop uploaders whose real input is hidden (Phase 3 §5).
    """
    await locator.set_input_files(str(path))
    await human_pause(400, 900)  # let the ATS process/preview the upload


# ---------------------------------------------------------------------------
# Generic form helpers shared by all playbooks.
# ---------------------------------------------------------------------------


async def first_visible(page: Page, selectors: list[str]) -> Locator | None:
    """Return the first visible locator among ``selectors``, or ``None``.

    Playbook selectors list a few known variants per ATS; this picks whichever
    the current page actually renders (ATS markup drifts over time).
    """
    for selector in selectors:
        locator = page.locator(selector).first
        with contextlib.suppress(Exception):
            if await locator.count() > 0 and await locator.is_visible():
                return locator
    return None


async def fill_if_present(page: Page, selectors: list[str], value: str | None) -> bool:
    """Type ``value`` into the first matching visible field. Returns True if filled."""
    if not value:
        return False
    locator = await first_visible(page, selectors)
    if locator is None:
        return False
    await human_type(locator, value)
    return True


async def fill_screening_answers(page: Page, answers: dict[str, str]) -> None:
    """Best-effort fill of screening questions by matching label text.

    ``answers`` is pre-resolved upstream (agent-core answer service, Phase 5); we
    only place values. Matching is done on the visible label/placeholder so it is
    ATS-agnostic. Unmatched answers are simply skipped — the required-field gate
    (see :func:`find_unfilled_required`) will catch anything mandatory that we
    could not place and force escalation rather than a silent wrong submit.
    """
    for question, value in answers.items():
        if not value:
            continue
        locator = page.get_by_label(question, exact=False).first
        with contextlib.suppress(Exception):
            if await locator.count() > 0 and await locator.is_visible():
                await human_type(locator, str(value))
                continue
        # Fallback: placeholder match for unlabeled inputs.
        placeholder = page.locator(f"[placeholder*='{question[:40]}']").first
        with contextlib.suppress(Exception):
            if await placeholder.count() > 0 and await placeholder.is_visible():
                await human_type(placeholder, str(value))


async def find_unfilled_required(page: Page) -> list[str]:
    """Return labels/names of visible required fields that are still empty.

    Scans ``[required]`` / ``[aria-required=true]`` inputs, textareas and selects
    (Phase 3 §5 required-field detection). Used as a pre-submit gate: if anything
    is unfilled we escalate with ``unknown_question`` rather than submitting a
    partial application.
    """
    js = """
    () => {
      const missing = [];
      const nodes = document.querySelectorAll(
        'input[required], textarea[required], select[required],' +
        '[aria-required="true"]'
      );
      for (const el of nodes) {
        const type = (el.getAttribute('type') || '').toLowerCase();
        if (type === 'hidden' || el.disabled) continue;
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') continue;
        let empty;
        if (type === 'checkbox' || type === 'radio') empty = !el.checked;
        else if (type === 'file') empty = !(el.files && el.files.length);
        else empty = !el.value || !String(el.value).trim();
        if (empty) {
          const label = el.getAttribute('aria-label')
            || el.getAttribute('name')
            || el.getAttribute('id')
            || el.getAttribute('placeholder')
            || 'unnamed_field';
          missing.push(label);
        }
      }
      return missing;
    }
    """
    with contextlib.suppress(Exception):
        result = await page.evaluate(js)
        return [str(x) for x in result]
    return []


# ---------------------------------------------------------------------------
# Artifacts.
# ---------------------------------------------------------------------------


async def capture_screenshot(page: Page, label: str) -> str:
    """Save a full-page screenshot to ``/data/screenshots`` and return its path.

    Called on EVERY terminal state (CONTRACT §7 / Phase 3 §7) as proof and for
    debugging. Never raises — a failed screenshot must not mask the real result.
    """
    s = get_settings()
    s.ensure_dirs()
    safe = "".join(c for c in label.lower() if c.isalnum() or c in ("-", "_")) or "state"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out = s.screenshots_dir / f"{safe}-{stamp}.png"
    try:
        await page.screenshot(path=str(out), full_page=True)
    except Exception:  # noqa: BLE001 — best-effort artifact, never fatal
        with contextlib.suppress(Exception):
            await page.screenshot(path=str(out))  # viewport-only fallback
    return str(out)
