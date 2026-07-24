"""Greenhouse playbook (Phase 3 §4 — 'Easy': predictable form, stable ids).

Handles both the classic ``boards.greenhouse.io`` embedded form and the newer
``job-boards.greenhouse.io`` layout. Selectors are listed as ordered fallbacks
because Greenhouse markup drifts; whichever variant the page renders is used.

Flow: reveal the form (some embeds hide it behind an "Apply" button) → fill
identity + links → upload résumé/cover-letter → place screening answers →
``finalize`` (gate + dry-run + submit).
"""

from __future__ import annotations

import contextlib

from playwright.async_api import Page

from ..browser import (
    fill_if_present,
    fill_screening_answers,
    first_visible,
    human_pause,
    scroll_and_click,
    upload_file,
)
from ..schemas import ApplyRequest, ApplyResult
from ._base import fill_by_label, finalize, profile_get, split_name

ATS = "greenhouse"

_APPLY_BUTTON = [
    "a#apply_button",
    "button#apply_button",
    "a:has-text('Apply for this job')",
    "button:has-text('Apply')",
]
_FIRST_NAME = ["#first_name", "input[name='first_name']", "input[autocomplete='given-name']"]
_LAST_NAME = ["#last_name", "input[name='last_name']", "input[autocomplete='family-name']"]
_EMAIL = ["#email", "input[name='email']", "input[type='email']"]
_PHONE = ["#phone", "input[name='phone']", "input[type='tel']"]
_RESUME_INPUT = [
    "input[type='file']#resume",
    "input[type='file'][id*='resume' i]",
    "[data-field='resume'] input[type='file']",
    "input[type='file'][name*='resume' i]",
    "input[type='file']",
]
_COVER_INPUT = [
    "input[type='file'][id*='cover' i]",
    "input[type='file'][name*='cover' i]",
]
_COVER_TEXTAREA = ["#cover_letter_text", "textarea[name*='cover' i]"]
_SUBMIT = ["#submit_app", "button#submit_app", "button[type='submit']", "input[type='submit']"]


async def _ensure_form(page: Page) -> None:
    """Click the 'Apply' button if the form fields are not yet visible."""
    if await first_visible(page, _FIRST_NAME) is not None:
        return
    button = await first_visible(page, _APPLY_BUTTON)
    if button is not None:
        await scroll_and_click(button)
        with contextlib.suppress(Exception):
            await page.wait_for_selector(_FIRST_NAME[0], timeout=15_000)


async def apply(page: Page, req: ApplyRequest) -> ApplyResult:
    """Fill and (unless dry-run) submit a Greenhouse application."""
    profile = req.profile
    first, last = split_name(profile_get(profile, "identity.name"))

    await _ensure_form(page)
    await human_pause()

    await fill_if_present(page, _FIRST_NAME, first)
    await fill_if_present(page, _LAST_NAME, last)
    await fill_if_present(page, _EMAIL, profile_get(profile, "identity.email"))
    await fill_if_present(page, _PHONE, profile_get(profile, "identity.phone"))

    # Résumé upload (required by virtually every Greenhouse posting).
    resume_input = await first_visible(page, _RESUME_INPUT)
    if resume_input is None:
        # Hidden inputs are common; fall back to the first file input regardless
        # of visibility so drag-drop uploaders still work (Phase 3 §5).
        resume_input = page.locator("input[type='file']").first
    with contextlib.suppress(Exception):
        await upload_file(resume_input, req.resume_path)

    # Optional cover letter (file first, else paste into the text area).
    if req.cover_letter_path:
        cover_input = await first_visible(page, _COVER_INPUT)
        if cover_input is not None:
            with contextlib.suppress(Exception):
                await upload_file(cover_input, req.cover_letter_path)

    # Profile links (custom questions, matched by label).
    await fill_by_label(page, ["LinkedIn"], profile_get(profile, "identity.links.linkedin"))
    await fill_by_label(page, ["GitHub"], profile_get(profile, "identity.links.github"))
    await fill_by_label(
        page, ["Website", "Portfolio"], profile_get(profile, "identity.links.portfolio")
    )

    # Pre-resolved screening answers (Phase 5 answer service placed these).
    await fill_screening_answers(page, {str(k): str(v) for k, v in req.answers.items()})

    return await finalize(page, req, ATS, _SUBMIT)
