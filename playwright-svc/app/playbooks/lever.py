"""Lever playbook (Phase 3 §4 — 'Easy': simple single-page form).

Targets ``jobs.lever.co/<company>/<id>/apply``. Lever uses stable ``name``
attributes (``name``, ``email``, ``phone``, ``org``, ``resume``, and
``urls[LinkedIn|GitHub|Portfolio]``), so selectors are mostly exact with light
fallbacks. If handed the posting page rather than the apply page, we click
through to the form first.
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
from ._base import finalize, profile_get

ATS = "lever"

_APPLY_LINK = [
    "a.postings-btn:has-text('Apply')",
    "a[href$='/apply']",
    "a:has-text('Apply for this job')",
]
_FULL_NAME = ["input[name='name']", "input[autocomplete='name']"]
_EMAIL = ["input[name='email']", "input[type='email']"]
_PHONE = ["input[name='phone']", "input[type='tel']"]
_ORG = ["input[name='org']"]
_RESUME_INPUT = ["input[name='resume']", "input[type='file'][name*='resume' i]", "input[type='file']"]
_LINKEDIN = ["input[name='urls[LinkedIn]']", "input[name*='LinkedIn' i]"]
_GITHUB = ["input[name='urls[GitHub]']", "input[name*='GitHub' i]"]
_PORTFOLIO = ["input[name='urls[Portfolio]']", "input[name*='Portfolio' i]", "input[name='urls[Other]']"]
_COMMENTS = ["textarea[name='comments']"]
_SUBMIT = [
    "button.template-btn-submit",
    "button[type='submit']",
    "button:has-text('Submit application')",
    "input[type='submit']",
]


async def _ensure_form(page: Page) -> None:
    """Navigate from a posting page to the apply form if needed."""
    if await first_visible(page, _FULL_NAME) is not None:
        return
    link = await first_visible(page, _APPLY_LINK)
    if link is not None:
        await scroll_and_click(link)
        with contextlib.suppress(Exception):
            await page.wait_for_selector(_FULL_NAME[0], timeout=15_000)


async def apply(page: Page, req: ApplyRequest) -> ApplyResult:
    """Fill and (unless dry-run) submit a Lever application."""
    profile = req.profile

    await _ensure_form(page)
    await human_pause()

    await fill_if_present(page, _FULL_NAME, profile_get(profile, "identity.name"))
    await fill_if_present(page, _EMAIL, profile_get(profile, "identity.email"))
    await fill_if_present(page, _PHONE, profile_get(profile, "identity.phone"))

    # 'Current company' — use the most recent experience employer if present.
    experience = profile.get("experience") or []
    current_company = ""
    if isinstance(experience, list) and experience and isinstance(experience[0], dict):
        current_company = str(experience[0].get("company", ""))
    await fill_if_present(page, _ORG, current_company)

    await fill_if_present(page, _LINKEDIN, profile_get(profile, "identity.links.linkedin"))
    await fill_if_present(page, _GITHUB, profile_get(profile, "identity.links.github"))
    await fill_if_present(page, _PORTFOLIO, profile_get(profile, "identity.links.portfolio"))

    resume_input = await first_visible(page, _RESUME_INPUT)
    if resume_input is None:
        resume_input = page.locator("input[type='file']").first
    with contextlib.suppress(Exception):
        await upload_file(resume_input, req.resume_path)

    await fill_screening_answers(page, {str(k): str(v) for k, v in req.answers.items()})

    return await finalize(page, req, ATS, _SUBMIT)
