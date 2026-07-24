"""Shared apply-flow helpers used by every per-ATS playbook (Phase 3 §4).

Kept in its own module (not ``__init__``) so playbooks can import these without a
circular import against the registry. Provides profile accessors, confirmation
parsing, and the pre-submit :func:`finalize` gate that honours ``dry_run``
(CONTRACT §6 rule 4) and screenshots every terminal state (CONTRACT §7).
"""

from __future__ import annotations

import contextlib
import re
from typing import Any

from playwright.async_api import Page

from ..blockers import detect_blocker
from ..browser import (
    capture_screenshot,
    find_unfilled_required,
    first_visible,
    human_pause,
    human_type,
    scroll_and_click,
)
from ..schemas import ApplyRequest, ApplyResult

# ---------------------------------------------------------------------------
# Profile access helpers (master_profile shape, Phase 2 §1).
# ---------------------------------------------------------------------------


def profile_get(profile: dict, path: str, default: str = "") -> str:
    """Read a dotted path (e.g. ``identity.links.github``) from the profile."""
    node: Any = profile
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return default
    return str(node) if node is not None else default


def split_name(full_name: str) -> tuple[str, str]:
    """Split a display name into (first, last) for ATS with separate fields."""
    parts = (full_name or "").strip().split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


async def fill_by_label(page: Page, labels: list[str], value: str | None) -> bool:
    """Type ``value`` into the first field whose accessible label matches.

    Tries each substring in ``labels`` against the page's accessible labels
    (case-insensitive, partial). Returns True on the first successful fill. Used
    for custom ATS fields (LinkedIn/GitHub/website/screening) that have no stable
    id but a human-readable label.
    """
    if not value:
        return False
    for label in labels:
        locator = page.get_by_label(re.compile(re.escape(label), re.IGNORECASE)).first
        with contextlib.suppress(Exception):
            if await locator.count() > 0 and await locator.is_visible():
                await human_type(locator, value)
                return True
    return False


# ---------------------------------------------------------------------------
# Confirmation parsing + submit finalization.
# ---------------------------------------------------------------------------

_CONFIRM_TEXT = re.compile(
    r"(thank you for (?:your )?apply|thanks for applying|application (?:has been )?"
    r"(?:submitted|received|sent)|we(?:'| ha)ve received your application|"
    r"your application was submitted|successfully submitted)",
    re.IGNORECASE,
)


async def parse_confirmation(page: Page) -> str | None:
    """Return a short confirmation string if the post-submit page looks successful.

    Looks for canonical success copy, else a confirmation-y URL. Used to set
    ``ApplyResult.confirmation_ref`` reliably rather than assuming submit worked
    (Phase 3 §9 'confirmation parser').
    """
    with contextlib.suppress(Exception):
        text = await page.inner_text("body")
        if text:
            match = _CONFIRM_TEXT.search(text)
            if match:
                return match.group(0).strip()[:200]
    if re.search(r"(confirm|thank|success|submitted)", page.url, re.IGNORECASE):
        return page.url
    return None


async def _tick_required_consents(page: Page) -> None:
    """Best-effort tick of obvious consent/privacy checkboxes before the gate.

    Many ATS gate submit on a single "I agree to the privacy policy" checkbox.
    We only tick clearly-consent checkboxes (never demographic/EEO ones) so the
    required-field gate does not falsely escalate a routine consent box.
    """
    consent = page.locator(
        "input[type=checkbox][name*='consent' i], "
        "input[type=checkbox][name*='privacy' i], "
        "input[type=checkbox][id*='consent' i], "
        "input[type=checkbox][id*='privacy' i], "
        "input[type=checkbox][name*='gdpr' i]"
    )
    with contextlib.suppress(Exception):
        count = await consent.count()
        for i in range(count):
            box = consent.nth(i)
            if await box.is_visible() and not await box.is_checked():
                await scroll_and_click(box)


async def finalize(
    page: Page,
    req: ApplyRequest,
    ats_type: str,
    submit_selectors: list[str],
) -> ApplyResult:
    """Run the pre-submit gate, honour dry-run, submit, and screenshot.

    Order of checks (Phase 3 §4 'before submit … detect blockers … submit'):
      1. tick routine consent checkboxes;
      2. blocker recheck → escalate with the blocker reason (even in dry-run:
         a CAPTCHA/OTP is a genuine human-only condition, CONTRACT §6 rule 3);
      3. required-field gate → escalate ``unknown_question`` if anything
         mandatory is still empty (we never submit a partial application);
      4. dry-run → screenshot + ``dry_run_review`` and STOP (CONTRACT §6 rule 4);
      5. real submit → confirmation parse → ``submitted``.

    Always attaches a screenshot to the returned :class:`ApplyResult`.
    """
    await _tick_required_consents(page)
    await human_pause()

    # 2) Blocker recheck just before we would submit.
    blocker = await detect_blocker(page)
    if blocker is not None:
        shot = await capture_screenshot(page, f"apply-{ats_type}-{blocker}")
        return ApplyResult(
            status="needs_human",
            needs_human=True,
            human_reason=blocker,
            screenshot_path=shot,
        )

    # 3) Required-field gate — never submit a partial application.
    missing = await find_unfilled_required(page)
    if missing:
        shot = await capture_screenshot(page, f"apply-{ats_type}-missing")
        return ApplyResult(
            status="needs_human",
            needs_human=True,
            human_reason="unknown_question",
            error=f"required fields unfilled: {', '.join(missing[:12])}",
            screenshot_path=shot,
        )

    # 4) Dry-run: fill + screenshot, do NOT submit (CONTRACT §6 rule 4).
    if req.dry_run:
        shot = await capture_screenshot(page, f"apply-{ats_type}-dryrun")
        return ApplyResult(
            status="needs_human",
            needs_human=False,
            human_reason="dry_run_review",
            screenshot_path=shot,
        )

    # 5) Real submit.
    submit = await first_visible(page, submit_selectors)
    if submit is None:
        shot = await capture_screenshot(page, f"apply-{ats_type}-nosubmit")
        return ApplyResult(
            status="failed",
            error="submit button not found",
            screenshot_path=shot,
        )
    await scroll_and_click(submit)
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("networkidle", timeout=20_000)
    await human_pause(800, 1600)

    # A blocker can appear AFTER submit (bot-check on the confirmation POST).
    post_blocker = await detect_blocker(page)
    if post_blocker is not None:
        shot = await capture_screenshot(page, f"apply-{ats_type}-{post_blocker}")
        return ApplyResult(
            status="needs_human",
            needs_human=True,
            human_reason=post_blocker,
            screenshot_path=shot,
        )

    confirmation = await parse_confirmation(page)
    shot = await capture_screenshot(page, f"apply-{ats_type}-submitted")
    if confirmation is None:
        # Submitted but no positive confirmation — surface for a human check
        # rather than falsely claiming success (Phase 3 §9).
        return ApplyResult(
            status="needs_human",
            needs_human=True,
            human_reason="unconfirmed_submit",
            screenshot_path=shot,
            error="submit clicked but no confirmation detected",
        )
    return ApplyResult(
        status="submitted",
        confirmation_ref=confirmation,
        screenshot_path=shot,
    )
