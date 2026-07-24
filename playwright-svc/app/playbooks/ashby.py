"""Ashby playbook (Phase 3 §4 — 'Medium': React widgets, hydration waits).

Targets ``jobs.ashbyhq.com/<company>/<id>``. Ashby renders its form client-side,
so we wait for hydration before touching fields and prefer accessible-label
matching (its ids are generated, e.g. ``_systemfield_*``). File inputs are hidden
behind a drag-drop zone; we set files on the underlying ``input[type=file]``
directly (Phase 3 §5).
"""

from __future__ import annotations

import contextlib

from playwright.async_api import Page

from ..browser import (
    fill_screening_answers,
    first_visible,
    human_pause,
    scroll_and_click,
    upload_file,
)
from ..schemas import ApplyRequest, ApplyResult
from ._base import fill_by_label, finalize, profile_get

ATS = "ashby"

_APPLY_BUTTON = [
    "button:has-text('Apply for this Job')",
    "a:has-text('Apply for this Job')",
    "button:has-text('Apply')",
]
_NAME = ["Name", "Full name"]
_EMAIL = ["Email"]
_PHONE = ["Phone"]
_LINKEDIN = ["LinkedIn"]
_GITHUB = ["GitHub"]
_PORTFOLIO = ["Website", "Portfolio"]
_RESUME_INPUT = [
    "input[type='file'][name*='resume' i]",
    "input[type='file'][accept*='pdf']",
    "input[type='file']",
]
_SUBMIT = [
    "button:has-text('Submit Application')",
    "button:has-text('Submit application')",
    "button[type='submit']",
]


async def _ensure_form(page: Page) -> None:
    """Reveal the application form and wait for React hydration."""
    # Wait for the SPA to settle before probing for fields.
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("networkidle", timeout=20_000)

    name_field = page.get_by_label("Name", exact=False).first
    with contextlib.suppress(Exception):
        if await name_field.count() > 0 and await name_field.is_visible():
            return

    button = await first_visible(page, _APPLY_BUTTON)
    if button is not None:
        await scroll_and_click(button)
        with contextlib.suppress(Exception):
            await page.get_by_label("Name", exact=False).first.wait_for(
                state="visible", timeout=20_000
            )


async def apply(page: Page, req: ApplyRequest) -> ApplyResult:
    """Fill and (unless dry-run) submit an Ashby application."""
    profile = req.profile

    await _ensure_form(page)
    await human_pause()

    await fill_by_label(page, _NAME, profile_get(profile, "identity.name"))
    await fill_by_label(page, _EMAIL, profile_get(profile, "identity.email"))
    await fill_by_label(page, _PHONE, profile_get(profile, "identity.phone"))
    await fill_by_label(page, _LINKEDIN, profile_get(profile, "identity.links.linkedin"))
    await fill_by_label(page, _GITHUB, profile_get(profile, "identity.links.github"))
    await fill_by_label(page, _PORTFOLIO, profile_get(profile, "identity.links.portfolio"))

    resume_input = await first_visible(page, _RESUME_INPUT)
    if resume_input is None:
        resume_input = page.locator("input[type='file']").first
    with contextlib.suppress(Exception):
        await upload_file(resume_input, req.resume_path)

    await fill_screening_answers(page, {str(k): str(v) for k, v in req.answers.items()})

    return await finalize(page, req, ATS, _SUBMIT)
