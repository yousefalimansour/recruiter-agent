"""AI-driver fallback for unknown/changing ATS (Phase 3 §4 'AI driver', D3).

STATUS: documented stub — interface is stable, the LLM loop is NOT yet wired.

Rationale: hand-written playbooks (greenhouse/lever/ashby) cover the ~80% of
targets with predictable DOMs. The long-tail ~20% (Workday, SmartRecruiters,
custom career pages) have unstable markup where selectors break. For those, an
LLM reads the page and drives Playwright directly.

Chosen integration options (pick one when implementing — Phase 3 §4):
  * **Stagehand** — extends Playwright with ``act()`` / ``extract()`` /
    ``observe()``; deterministic code for known parts, AI only where selectors
    fail. Best for "mostly known, occasionally weird" forms.
  * **browser-use** — agent-first observe→decide→act loop; good for fully
    unknown flows; one LLM call per step (slower/pricier).
  * **Skyvern** — vision + LLM, single API, no per-site selectors; strong for
    the "any ATS" long tail.

The model here is Gemini (CONTRACT §0, ``GEMINI_MODEL``) via ``google-genai``,
reused from agent-core's LLM layer. This service would call it with the page's
accessibility tree / trimmed DOM and a JSON action schema.

Until implemented, this fallback fails SAFE: it screenshots the page and returns
``needs_human`` with reason ``unsupported_ats`` so the job is escalated to
Telegram rather than silently dropped (CONTRACT §6 rule 3).
"""

from __future__ import annotations

from typing import Any

from playwright.async_api import Page

from ..browser import capture_screenshot
from ..schemas import ApplyRequest, ApplyResult

ATS = "unknown"


async def observe(page: Page) -> dict[str, Any]:
    """Return a compact description of the page for the LLM to reason over.

    TODO(ai-fallback): build from ``page.accessibility.snapshot()`` plus visible
    form controls (label, type, required, current value). Keep it small — feed
    the accessibility tree, not raw HTML, to control token cost.
    """
    raise NotImplementedError("AI-driver observe() not yet implemented")


async def decide_actions(observation: dict[str, Any], req: ApplyRequest) -> list[dict[str, Any]]:
    """Ask Gemini for the next fill/click actions given the observation + profile.

    TODO(ai-fallback): call ``google-genai`` with structured output
    (``response_schema``) returning a list of typed actions, e.g.
    ``{"kind":"fill","target":"<selector-or-label>","value":"..."}`` /
    ``{"kind":"upload","target":"...","path":req.resume_path}`` /
    ``{"kind":"click","target":"..."}``. Never fabricate values — only use
    ``req.profile`` / ``req.answers`` (CONTRACT §6 rule 1); if a required field
    has no grounded value, emit ``{"kind":"escalate","reason":"unknown_question"}``.
    """
    raise NotImplementedError("AI-driver decide_actions() not yet implemented")


async def apply(page: Page, req: ApplyRequest) -> ApplyResult:
    """Fallback entrypoint (same signature as the deterministic playbooks).

    Currently fails safe. Reference implementation once wired:

        for _ in range(MAX_STEPS):
            obs = await observe(page)
            actions = await decide_actions(obs, req)
            for action in actions:
                if action["kind"] == "escalate":
                    return needs_human(action["reason"])
                await execute(page, action)   # fill/click/upload via browser.py
            if await _looks_complete(page):
                break
        return await finalize(page, req, ATS, submit_selectors_from_llm)

    The loop keeps deterministic mechanics (upload/pacing/blocker-detection/
    finalize) from the rest of the service and uses the LLM ONLY to locate and
    value fields — cheapest robust design (Phase 3 §4).
    """
    screenshot = await capture_screenshot(page, f"apply-{req.ats_type or ATS}-unsupported")
    return ApplyResult(
        status="needs_human",
        needs_human=True,
        human_reason="unsupported_ats",
        screenshot_path=screenshot,
        error=(
            f"No deterministic playbook for ats_type='{req.ats_type}' and the AI "
            "fallback driver is not yet implemented; escalated to human."
        ),
    )
