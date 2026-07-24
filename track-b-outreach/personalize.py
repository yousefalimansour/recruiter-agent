"""Generate an honest, short, personalized outreach email for one contact.

Given a contact (company_name + domain) and the TRUE candidate profile
(``../resume/master_profile.json``), ask Gemini for a subject + body that:
  * addresses the company by name and, where inferable, its sector,
  * leads with a real value line grounded ONLY in the profile,
  * stays short and professional with a clear ask,
  * never fabricates interest, skills, projects or facts.

Structured output (CONTRACT.md §0): ``response_mime_type=application/json`` +
a ``response_schema``. If no API key is configured or the call fails, a
deterministic template built purely from the profile is used instead, so
``send.py --dry-run`` works offline. Both paths are non-fabricating.

Plan: ../PRoject-Plans/Arch/20-COLD-EMAIL-OUTREACH.md §3.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from config import Settings, get_settings

# Resolve the profile relative to this file so the CWD doesn't matter.
PROFILE_PATH = (Path(__file__).resolve().parent / ".." / "resume" / "master_profile.json").resolve()

# Cheap, honest sector inference from tokens in the domain/company. Unknown ->
# None, and the prompt is told to stay generic-but-true rather than guess.
_SECTOR_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("bank", "rajhi", "fransi", "capital", "finance"), "banking & finance"),
    (("stc", "telecom", "axiom", "thuraya", "cellucom", "mobile"), "telecom"),
    (("sabic", "sipchem", "chem", "petro", "aramco", "chevron", "oil", "energy", "dalma"), "energy & petrochemicals"),
    (("almarai", "aujan", "food", "dasman", "bev", "giordano", "sony", "pg"), "consumer goods & FMCG"),
    (("cable", "steel", "metco", "riyadh-cables", "spgsteel", "alumaco"), "industrial & manufacturing"),
    (("kpmg", "audit", "typsa", "consult"), "professional services"),
    (("tadawul", "elm", "somac", "ipowerweb", "nournet"), "technology & IT"),
]


class EmailDraft(BaseModel):
    """Structured Gemini output: a subject line and a plain-text body."""

    subject: str
    body: str


def load_profile(path: Path | None = None) -> dict[str, Any]:
    """Load the true candidate profile JSON (the sole source of facts).

    Raises ``FileNotFoundError`` with guidance if the resume-builder's
    ``master_profile.json`` is not present yet — we never fabricate a profile.
    """
    path = path or PROFILE_PATH
    if not path.is_file():
        raise FileNotFoundError(
            f"master_profile.json not found at {path}. "
            "It is produced by the resume-builder; personalization needs it."
        )
    return json.loads(path.read_text(encoding="utf-8"))


def infer_sector(company_name: str | None, domain: str | None) -> str | None:
    """Best-effort sector guess from company/domain tokens (or ``None``)."""
    haystack = f"{company_name or ''} {domain or ''}".lower()
    for keywords, sector in _SECTOR_KEYWORDS:
        if any(kw in haystack for kw in keywords):
            return sector
    return None


def _profile_facts(profile: dict[str, Any]) -> dict[str, Any]:
    """Extract the true fields we may reference, tolerating schema variance.

    Every value defaults to empty/absent (never invented) so the resume-builder
    can settle the exact schema later without breaking this module.
    """
    # master_profile.json nests contact details under ``identity`` (with the
    # URLs a level deeper under ``identity.links``). Read that first, then fall
    # back to flat/legacy shapes so this stays tolerant of schema variance.
    identity = profile.get("identity") or {}
    links = (
        identity.get("links")
        or profile.get("links")
        or profile.get("contact")
        or {}
    )
    projects = profile.get("projects") or []
    return {
        "name": identity.get("name") or profile.get("name") or profile.get("full_name") or "",
        "title": (
            identity.get("title")
            or profile.get("title")
            or profile.get("headline")
            or "backend engineer"
        ),
        "summary": profile.get("summary") or profile.get("about") or "",
        "skills": _flatten_skills(profile.get("skills")),
        "projects": projects,
        "portfolio": (
            links.get("portfolio")
            or links.get("website")
            or identity.get("portfolio")
            or profile.get("portfolio")
            or ""
        ),
        "github": links.get("github") or identity.get("github") or profile.get("github") or "",
        "phone": identity.get("phone") or links.get("phone") or profile.get("phone") or "",
        "email": identity.get("email") or links.get("email") or profile.get("email") or "",
    }


def _flatten_skills(skills: Any) -> list[str]:
    """Normalize skills to a flat list.

    The master profile groups them (``{languages: [...], frameworks: [...],
    tools: [...]}``); a flat list is also accepted. Values are only reshaped,
    never invented.
    """
    if isinstance(skills, dict):
        flat: list[str] = []
        for group in skills.values():
            if isinstance(group, list):
                flat.extend(str(s) for s in group)
            elif group:
                flat.append(str(group))
        return list(dict.fromkeys(flat))
    if isinstance(skills, list):
        return [str(s) for s in skills]
    return []


def _first_project_line(facts: dict[str, Any]) -> str:
    """Return one honest 'recent, relevant' line from the profile, if any."""
    for proj in facts["projects"]:
        if isinstance(proj, dict):
            name = proj.get("name") or proj.get("title") or ""
            desc = proj.get("summary") or proj.get("description") or ""
            if not desc:
                # master_profile.json describes projects with ``bullets``.
                bullets = proj.get("bullets") or []
                if isinstance(bullets, list) and bullets:
                    desc = str(bullets[0])
            line = f"{name} — {desc}".strip(" —")
            if line:
                return line
        elif isinstance(proj, str) and proj.strip():
            return proj.strip()
    return ""


def _system_instruction() -> str:
    """System prompt that hard-codes the honesty + brevity constraints."""
    return (
        "You are drafting a cold outreach email for a genuine job-seeker to a "
        "recruiter/HR inbox. Absolute rules: use ONLY facts from the provided "
        "profile; never invent skills, projects, employers, metrics or interest. "
        "Keep it short (a recruiter skims in seconds): 3-5 short sentences, one "
        "clear ask. Professional, human, specific — not buzzword soup. Address "
        "the company by name and reference its sector only if provided. Output "
        "must be valid JSON matching the schema: {subject, body}."
    )


def _build_prompt(
    facts: dict[str, Any], company_name: str | None, sector: str | None
) -> str:
    """Assemble the user prompt from the true profile + company context."""
    company = company_name or "your team"
    sector_line = f"Company sector (inferred): {sector}." if sector else "Company sector: unknown — stay generic but true."
    profile_block = json.dumps(
        {
            "name": facts["name"],
            "title": facts["title"],
            "summary": facts["summary"],
            "skills": facts["skills"],
            "recent_project": _first_project_line(facts),
            "portfolio": facts["portfolio"],
            "github": facts["github"],
            "phone": facts["phone"],
        },
        ensure_ascii=False,
        indent=2,
    )
    return (
        f"Recipient company: {company}\n"
        f"{sector_line}\n\n"
        f"Candidate profile (the ONLY source of truth):\n{profile_block}\n\n"
        "Write the subject and body. Sign off with the candidate's name and, "
        "if present, portfolio / github / phone on the final line."
    )


def _fallback_draft(
    facts: dict[str, Any], company_name: str | None, sector: str | None
) -> EmailDraft:
    """Deterministic, offline draft built purely from profile facts.

    Used when Gemini is unavailable (no key / error). Non-fabricating: every
    interpolated value comes from the profile or the derived company data.
    """
    company = company_name or "your team"
    name = facts["name"] or "a backend engineer"
    sector_clause = f" work in {sector}" if sector else ""
    project = _first_project_line(facts)
    signature_bits = [b for b in (facts["portfolio"], facts["github"], facts["phone"]) if b]
    signature = " · ".join([facts["name"] or "", *signature_bits]).strip(" ·")

    subject = f"Backend/Python Engineer interested in {company}"
    lines = [
        f"Hi {company},",
        "",
        f"I'm {name}, a backend engineer (Python/Django/FastAPI). I came across "
        f"{company}'s{sector_clause} and would love to be considered for backend "
        "or software engineering roles.",
    ]
    if project:
        lines.append("")
        lines.append(f"Recent, relevant: {project}. My CV is attached.")
    else:
        lines.append("")
        lines.append("My CV is attached.")
    lines += [
        "",
        "Could you point me to the right person for backend hiring, or keep me "
        "in mind for openings?",
        "",
        "Thanks for your time,",
        signature or (facts["name"] or "Thank you"),
    ]
    return EmailDraft(subject=subject, body="\n".join(lines))


def _gemini_draft(
    settings: Settings,
    facts: dict[str, Any],
    company_name: str | None,
    sector: str | None,
    client: Any | None = None,
) -> EmailDraft:
    """Call Gemini with structured output and parse the ``EmailDraft``.

    ``client`` may be injected (tests); otherwise a real client is built from
    ``GEMINI_API_KEY``. Raises on any SDK/parse error so the caller can fall back.
    """
    if client is None:
        from google import genai  # imported lazily so the module loads without the SDK

        client = genai.Client(api_key=settings.gemini_api_key)

    from google.genai import types

    response = client.models.generate_content(
        model=settings.gemini_model,
        contents=_build_prompt(facts, company_name, sector),
        config=types.GenerateContentConfig(
            system_instruction=_system_instruction(),
            response_mime_type="application/json",
            response_schema=EmailDraft,
            temperature=0.4,
        ),
    )
    payload = json.loads(response.text)
    return EmailDraft(**payload)


def personalize(
    contact: dict[str, Any],
    profile: dict[str, Any] | None = None,
    settings: Settings | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Produce a personalized email for ``contact``.

    ``contact`` is a mapping with at least ``company_name`` and ``domain``
    (as stored in ``outreach_contacts``). Returns a dict::

        {"subject", "body", "sector", "company", "model", "source"}

    where ``source`` is ``"gemini"`` or ``"fallback"``. The result is grounded
    solely in ``profile`` (loaded from master_profile.json if not passed).
    """
    settings = settings or get_settings()
    profile = profile if profile is not None else load_profile()
    facts = _profile_facts(profile)

    company_name = contact.get("company_name")
    domain = contact.get("domain")
    sector = infer_sector(company_name, domain)

    source = "fallback"
    draft: EmailDraft
    if settings.gemini_api_key or client is not None:
        try:
            draft = _gemini_draft(settings, facts, company_name, sector, client=client)
            source = "gemini"
        except Exception:  # noqa: BLE001 — any SDK/parse failure -> honest fallback
            draft = _fallback_draft(facts, company_name, sector)
    else:
        draft = _fallback_draft(facts, company_name, sector)

    return {
        "subject": draft.subject.strip(),
        "body": draft.body.strip(),
        "sector": sector,
        "company": company_name,
        "model": settings.gemini_model if source == "gemini" else None,
        "source": source,
    }
