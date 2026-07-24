"""Deterministic résumé render: master-profile dict → PDF (Phase 2 §4).

Loads the *locked* template (``resume/template.html`` + ``resume/template.css``,
owned by resume-builder), fills it with Jinja2 from the posted profile, sets it as
page content, and prints to PDF via Playwright's ``page.pdf()``. Same input →
same pixels; the LLM never touches the design (CONTRACT §6 rule 1, Phase 2 §1).

Output path: ``DATA_DIR/resumes/<label>.pdf`` (shared ``/data`` volume, CONTRACT
§2 ``/render`` row).
"""

from __future__ import annotations

import re
from pathlib import Path

from jinja2 import Environment, StrictUndefined

from .browser import BrowserManager
from .config import Settings, get_settings

# PDF print options — A4, print backgrounds so CSS colors/accent render, small
# margins. Kept deterministic so the design diff vs the base résumé stays 0.
_PDF_OPTIONS = {
    "format": "A4",
    "print_background": True,
    "prefer_css_page_size": True,
    "margin": {"top": "0", "right": "0", "bottom": "0", "left": "0"},
}

_LABEL_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")


def _safe_label(label: str) -> str:
    """Sanitize a user-supplied label into a safe single-segment filename."""
    cleaned = _LABEL_SAFE.sub("_", (label or "resume").strip()).strip("._-")
    return cleaned or "resume"


def _build_html(profile: dict, settings: Settings) -> str:
    """Render the locked HTML template with the profile, inlining the CSS.

    The CSS is inlined into a ``<style>`` tag (rather than a ``<link>``) so the
    PDF is self-contained regardless of ``page.set_content`` base URL. If the
    template contains its own ``<link rel=stylesheet href="template.css">`` we
    leave it; the inlined block takes precedence and works offline.
    """
    html_path: Path = settings.resume_template_html
    css_path: Path = settings.resume_template_css
    if not html_path.exists():
        raise FileNotFoundError(
            f"Résumé template not found at {html_path}. It is produced by "
            "resume-builder (CONTRACT §1 resume/template.html)."
        )

    template_src = html_path.read_text(encoding="utf-8")
    env = Environment(autoescape=True, undefined=StrictUndefined)
    rendered = env.from_string(template_src).render(**profile)

    if css_path.exists():
        css = css_path.read_text(encoding="utf-8")
        style_block = f"<style>\n{css}\n</style>"
        if "</head>" in rendered:
            rendered = rendered.replace("</head>", f"{style_block}</head>", 1)
        else:
            rendered = f"{style_block}\n{rendered}"
    return rendered


async def render_pdf(
    profile: dict,
    label: str,
    manager: BrowserManager,
    settings: Settings | None = None,
) -> str:
    """Render ``profile`` to ``DATA_DIR/resumes/<label>.pdf`` and return the path.

    Uses a throwaway (session-less) page from the shared browser. Raises
    ``FileNotFoundError`` if the locked template is missing, and ``KeyError`` /
    ``jinja2.UndefinedError`` if the profile omits a field the template requires
    (StrictUndefined) — surfacing bad input loudly instead of printing a blank
    résumé.
    """
    settings = settings or get_settings()
    settings.ensure_dirs()

    html = _build_html(profile, settings)
    out_path = settings.resumes_dir / f"{_safe_label(label)}.pdf"

    async with manager.blank_page() as page:
        await page.set_content(html, wait_until="networkidle")
        await page.pdf(path=str(out_path), **_PDF_OPTIONS)

    return str(out_path)
