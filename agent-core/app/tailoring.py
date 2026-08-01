"""Resume tailoring with a hard anti-fabrication gate (Phase 2, WF3).

See ../../../PRoject-Plans/Arch/11-PHASE-2-resume-coverletter.md. We load the true
``master_profile.json`` and the job, ask Gemini to reorder/reword ONLY the
allowed sections (schema == the master-profile shape), then enforce the
CONTRACT §6.1 validation gate deterministically:

* ``set(tailored.skills) ⊆ set(master.skills)`` — no invented skills,
* employers / titles / dates unchanged (as a multiset — reordering is allowed),
* the ``design`` block is byte-identical.

On violation we retry once with a stricter prompt, then raise. The validated
profile is rendered to a pixel-identical PDF through ``playwright-svc /render``
and stored in ``resume_versions``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.db import fetchrow
from app.llm import generate_json

logger = logging.getLogger(__name__)

# resume/master_profile.json lives at the project root, two levels above app/.
_DEFAULT_MASTER_PATH = Path(__file__).resolve().parents[2] / "resume" / "master_profile.json"

# Fields the LLM may transform vs. fields that are immutable truth.
_ALLOWED_TO_EDIT = ("summary", "skills", "projects", "experience")
_RENDER_TIMEOUT = 60.0

_SYSTEM_BASE = (
    "You are an expert ATS resume optimizer. You receive a TRUE master profile "
    "and a job description. You may ONLY: rewrite the summary to mirror the JD's "
    "language, reorder skills/projects/experience by relevance, and rephrase "
    "bullets using JD keywords THAT ARE ALREADY TRUE in the profile. You MUST "
    "NOT add any skill, employer, job title, date, project, or metric that is not "
    "already present. Never touch the 'design' block. Keep keyword density "
    "natural (no stuffing): inject a missing keyword in at most the skills block "
    "plus one genuinely-supporting bullet. Return the FULL profile in the same "
    "JSON shape."
)
_SYSTEM_STRICT_SUFFIX = (
    " STRICT RETRY: your previous output added facts that are not in the master "
    "profile. Output the SAME employers, titles, dates and ONLY skills that "
    "already appear in the master profile. Do not add anything new."
)


class FabricationError(ValueError):
    """Raised when the tailored profile fails the anti-fabrication gate."""


class JobNotFoundError(ValueError):
    """Raised when a job id does not exist (router maps this to HTTP 404)."""


def _load_master_profile() -> dict[str, Any]:
    """Load the master profile JSON (env ``MASTER_PROFILE_PATH`` overrides path)."""

    path = Path(os.getenv("MASTER_PROFILE_PATH", str(_DEFAULT_MASTER_PATH)))
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


async def tailor_resume(job_id: str) -> dict[str, Any]:
    """Tailor the resume for ``job_id``; render + persist; return the summary dict.

    Returns:
        ``{"resume_version_id": str, "pdf_path": str, "ats_score_est": int}``.

    Raises:
        JobNotFoundError: If the job does not exist.
        FabricationError: If tailoring fails the validation gate twice.
    """

    settings = get_settings()
    master = _load_master_profile()
    job = await _load_job(job_id)
    if job is None:
        raise JobNotFoundError(f"job {job_id} not found")

    required_skills, missing_skills = await _load_skill_hints(job_id)
    schema = _profile_schema()

    tailored: dict[str, Any] | None = None
    last_error = ""
    for strict in (False, True):
        system = _SYSTEM_BASE + (_SYSTEM_STRICT_SUFFIX if strict else "")
        prompt = _build_prompt(master, job, required_skills, missing_skills)
        candidate = await asyncio.to_thread(generate_json, system, prompt, schema)
        candidate = _restore_immutable(candidate, master)
        ok, last_error = _validate_gate(master, candidate)
        if ok:
            tailored = candidate
            break
        logger.warning("Tailoring gate rejected output (strict=%s): %s", strict, last_error)

    if tailored is None:
        raise FabricationError(f"tailored resume failed validation gate: {last_error}")

    label = _make_label(master, job_id)
    pdf_path = await _render_pdf(tailored, label, settings.playwright_svc_url)
    keywords_used = _keywords_used(tailored, required_skills)
    ats_score_est = _estimate_ats_score(tailored, required_skills)

    row = await fetchrow(
        """
        INSERT INTO resume_versions
            (job_id, label, profile_json, keywords_used, pdf_path, ats_score_est)
        VALUES ($1::uuid, $2, $3::jsonb, $4, $5, $6)
        RETURNING id
        """,
        job_id, label, json.dumps(tailored, ensure_ascii=False),
        keywords_used, pdf_path, ats_score_est,
    )
    resume_version_id = str(row["id"])
    logger.info("Tailored resume %s for job %s (ats_est=%s)", resume_version_id, job_id, ats_score_est)
    return {
        "resume_version_id": resume_version_id,
        "pdf_path": pdf_path,
        "ats_score_est": ats_score_est,
    }


# --------------------------------------------------------------------------- #
# The validation gate (CONTRACT §6.1)
# --------------------------------------------------------------------------- #
def _validate_gate(master: dict[str, Any], tailored: dict[str, Any]) -> tuple[bool, str]:
    """Return ``(ok, reason)`` — the deterministic anti-fabrication check."""

    master_skills = _flatten_skills(master)
    tailored_skills = _flatten_skills(tailored)
    added = tailored_skills - master_skills
    if added:
        return False, f"added skills not in master profile: {sorted(added)}"

    if _experience_signature(master) != _experience_signature(tailored):
        return False, "employers/titles/dates were changed"

    if _canonical(master.get("design")) != _canonical(tailored.get("design")):
        return False, "design block was modified (must be byte-identical)"

    return True, ""


def _flatten_skills(profile: dict[str, Any]) -> set[str]:
    """Flatten the nested skills dict into a lowercase set."""

    skills = profile.get("skills") or {}
    values: list[str] = []
    if isinstance(skills, dict):
        for group in skills.values():
            if isinstance(group, list):
                values.extend(str(v) for v in group)
    elif isinstance(skills, list):
        values.extend(str(v) for v in skills)
    return {v.strip().lower() for v in values if v and str(v).strip()}


def _experience_signature(profile: dict[str, Any]) -> Counter:
    """Multiset of ``(company, role, dates)`` — order-independent identity."""

    sig: Counter = Counter()
    for entry in profile.get("experience") or []:
        if not isinstance(entry, dict):
            continue
        sig[(
            str(entry.get("company", "")).strip().lower(),
            str(entry.get("role", "")).strip().lower(),
            str(entry.get("dates", "")).strip().lower(),
        )] += 1
    return sig


def _restore_immutable(tailored: dict[str, Any], master: dict[str, Any]) -> dict[str, Any]:
    """Force immutable sections back to master values (defense in depth).

    The gate still *validates* what the model returned (so cheating is detected),
    but we overwrite ``design`` and any section the model was not allowed to edit
    so the rendered artifact can never drift from the truth.
    """

    result = dict(tailored)
    result["design"] = master.get("design")
    for key, value in master.items():
        if key.startswith("_"):  # e.g. the "_note" guidance key
            result[key] = value
        elif key not in _ALLOWED_TO_EDIT and key != "design":
            result[key] = value
    return result


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# Prompt / schema / rendering
# --------------------------------------------------------------------------- #
def _build_prompt(
    master: dict[str, Any],
    job: dict[str, Any],
    required_skills: list[str],
    missing_skills: list[str],
) -> str:
    master_for_prompt = {k: v for k, v in master.items() if not k.startswith("_")}
    return (
        "MASTER PROFILE (the ONLY facts you may use):\n"
        f"{json.dumps(master_for_prompt, ensure_ascii=False, indent=2)}\n\n"
        "TARGET JOB:\n"
        f"- title: {job.get('title')}\n"
        f"- company: {job.get('company_name')}\n"
        f"- required_skills (from scoring): {required_skills}\n"
        f"- missing_skills (surface, do NOT fake): {missing_skills}\n"
        f"- description:\n{(job.get('description') or '')[:6000]}\n\n"
        "Return the full tailored profile. Weave only truthful required_skills "
        "into skills/summary/bullets. Leave design untouched."
    )


def _profile_schema() -> dict[str, Any]:
    """JSON schema mirroring the master-profile shape for structured output."""

    str_arr = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "object",
        "properties": {
            "identity": {"type": "object"},
            "summary": {"type": "string"},
            "skills": {
                "type": "object",
                "properties": {
                    "languages": str_arr,
                    "frameworks": str_arr,
                    "tools": str_arr,
                },
            },
            "projects": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "bullets": str_arr,
                        "tech": str_arr,
                        "url": {"type": "string"},
                    },
                },
            },
            "experience": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "role": {"type": "string"},
                        "company": {"type": "string"},
                        "dates": {"type": "string"},
                        "bullets": str_arr,
                    },
                },
            },
            "education": {"type": "array", "items": {"type": "object"}},
            "certifications": str_arr,
            "design": {"type": "object"},
        },
        "required": ["summary", "skills", "experience"],
    }


async def _render_pdf(profile: dict[str, Any], label: str, svc_url: str) -> str:
    """POST the profile to playwright-svc ``/render`` and return the PDF path."""

    url = f"{svc_url.rstrip('/')}/render"
    async with httpx.AsyncClient(timeout=_RENDER_TIMEOUT) as client:
        resp = await client.post(url, json={"profile": profile, "label": label})
        resp.raise_for_status()
        data = resp.json()
    pdf_path = data.get("pdf_path")
    if not pdf_path:
        raise RuntimeError(f"render service returned no pdf_path: {data!r}")
    return pdf_path


# --------------------------------------------------------------------------- #
# Scoring helpers & data loads
# --------------------------------------------------------------------------- #
async def _load_job(job_id: str) -> dict[str, Any] | None:
    row = await fetchrow(
        """
        -- COALESCE so aggregator listings keep jobs.company_name (see scoring._load_job).
        SELECT j.*, COALESCE(c.name, j.company_name) AS company_name
        FROM jobs j LEFT JOIN companies c ON c.id = j.company_id
        WHERE j.id = $1::uuid
        """,
        job_id,
    )
    return dict(row) if row else None


async def _load_skill_hints(job_id: str) -> tuple[list[str], list[str]]:
    """Pull required/missing skills from the latest scoring decision, if any."""

    row = await fetchrow(
        """
        SELECT reasons FROM ai_decisions
        WHERE job_id = $1::uuid AND stage = 'scoring'
        ORDER BY created_at DESC LIMIT 1
        """,
        job_id,
    )
    if not row or row["reasons"] is None:
        return [], []
    reasons = row["reasons"]
    if isinstance(reasons, str):
        try:
            reasons = json.loads(reasons)
        except ValueError:
            return [], []
    required = [str(s) for s in reasons.get("required_skills", [])]
    missing = [str(s) for s in reasons.get("missing_skills", [])]
    return required, missing


def _keywords_used(tailored: dict[str, Any], required_skills: list[str]) -> list[str]:
    have = _flatten_skills(tailored)
    return [kw for kw in required_skills if kw.strip().lower() in have]


def _estimate_ats_score(tailored: dict[str, Any], required_skills: list[str]) -> int:
    """Honest keyword-coverage heuristic for ``ats_score_est`` (0..100)."""

    if not required_skills:
        return 75
    have = _flatten_skills(tailored)
    covered = sum(1 for kw in required_skills if kw.strip().lower() in have)
    coverage = covered / len(required_skills)
    return max(0, min(100, 60 + round(coverage * 40)))


def _make_label(master: dict[str, Any], job_id: str) -> str:
    title = (master.get("identity") or {}).get("title") or "resume"
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "resume"
    return f"{slug}_{job_id[:8]}"
