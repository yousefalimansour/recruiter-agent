"""Bail-out signature detection (Phase 3 §6, Phase 4 §4).

We NEVER solve CAPTCHAs, OTPs, assessments, video interviews or e-signatures —
by design those escalate to the human. This module only *detects* them by
inspecting the DOM/URL and returns a short ``human_reason`` token that flows into
``ApplyResult.human_reason`` (and ``applications.human_reason``); the caller then
screenshots and returns ``needs_human``.

Returned tokens (align with CONTRACT §5 ``human_reason`` examples):
    ``captcha`` | ``otp`` | ``assessment`` | ``video_interview`` | ``signature``

Returns ``None`` when the page looks clear to proceed.
"""

from __future__ import annotations

import contextlib
import re
from urllib.parse import urlparse

from playwright.async_api import Page

# Third-party hosts that mean "left the ATS into a blocker flow".
_ASSESSMENT_HOSTS = (
    "hackerrank.com",
    "codility.com",
    "coderpad.io",
    "codesignal.com",
    "testgorilla.com",
    "hackerearth.com",
)
_VIDEO_HOSTS = ("hirevue.com", "sparkhire.com", "willo.video", "vidcruiter.com")
_SIGNATURE_HOSTS = ("docusign.com", "docusign.net", "hellosign.com", "adobesign.com")

# DOM signatures. Kept as (reason, css_selector) pairs; first hit wins.
_DOM_SIGNATURES: tuple[tuple[str, str], ...] = (
    # CAPTCHA widgets / iframes / scripts.
    ("captcha", "iframe[src*='recaptcha']"),
    ("captcha", "iframe[src*='hcaptcha']"),
    ("captcha", "iframe[src*='turnstile']"),
    ("captcha", "iframe[title*='captcha' i]"),
    ("captcha", "div.g-recaptcha"),
    ("captcha", "div.h-captcha"),
    ("captcha", "div.cf-turnstile"),
    ("captcha", "script[src*='challenges.cloudflare.com']"),
    ("captcha", "[data-sitekey]"),
    # Digital-signature embeds.
    ("signature", "iframe[src*='docusign']"),
    ("signature", "iframe[src*='hellosign']"),
    ("signature", "iframe[src*='adobesign']"),
    # Video-interview embeds.
    ("video_interview", "iframe[src*='hirevue']"),
    ("video_interview", "iframe[src*='sparkhire']"),
)

# Copy that strongly implies an OTP / verification-code step.
_OTP_TEXT = re.compile(
    r"(we (?:just )?sent (?:you )?a (?:code|verification)|"
    r"enter the (?:\d+[- ]?digit )?code|one[- ]?time (?:pass ?code|code|password)|"
    r"verification code|confirm your email|check your (?:email|phone) for)",
    re.IGNORECASE,
)
# Attribute hints for OTP inputs.
_OTP_INPUT_SELECTORS = (
    "input[autocomplete='one-time-code']",
    "input[name*='otp' i]",
    "input[id*='otp' i]",
    "input[name*='verification' i]",
    "input[aria-label*='verification code' i]",
    "input[placeholder*='verification code' i]",
)


def _host(url: str) -> str:
    with contextlib.suppress(Exception):
        return (urlparse(url).hostname or "").lower()
    return ""


async def detect_blocker(page: Page) -> str | None:
    """Inspect the current page and return a blocker token, or ``None``.

    Order matters: a redirect to an assessment/video/signature host is the
    strongest signal, then explicit CAPTCHA/OTP widgets, then OTP copy. All
    checks are best-effort and swallow errors — detection must never itself
    crash an apply attempt.
    """
    host = _host(page.url)

    # 1) Off-ATS redirects (assessment / video / signature).
    if any(host.endswith(h) or h in host for h in _ASSESSMENT_HOSTS):
        return "assessment"
    if any(host.endswith(h) or h in host for h in _VIDEO_HOSTS):
        return "video_interview"
    if any(host.endswith(h) or h in host for h in _SIGNATURE_HOSTS):
        return "signature"

    # 2) DOM widget signatures (CAPTCHA / signature / video embeds).
    for reason, selector in _DOM_SIGNATURES:
        with contextlib.suppress(Exception):
            if await page.locator(selector).count() > 0:
                return reason

    # 3) OTP inputs.
    for selector in _OTP_INPUT_SELECTORS:
        with contextlib.suppress(Exception):
            if await page.locator(selector).count() > 0:
                return "otp"

    # 4) OTP copy in visible body text.
    with contextlib.suppress(Exception):
        body_text = await page.inner_text("body")
        if body_text and _OTP_TEXT.search(body_text):
            return "otp"

    return None
