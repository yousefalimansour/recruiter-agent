"""Cover-letter generation — short, personalized, never fabricated (Phase 2 §5).

See ../../../PRoject-Plans/Arch/11-PHASE-2-resume-coverletter.md §5. Generated only
when a job requires one: a <=180-word letter grounded strictly in the TRUE master
profile + the job description, tying to 1-2 real projects and addressing the
company/role specifically. Persisted to ``cover_letters``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.config import get_settings
from app.db import fetchrow
from app.llm import generate_json
from app.tailoring import JobNotFoundError, _load_master_profile

logger = logging.getLogger(__name__)

MAX_WORDS = 180

_SYSTEM = (
    "You write concise, honest cover letters for a software engineer. Ground "
    "every sentence ONLY in the provided profile and job description — never "
    "invent skills, employers, or achievements. Tie to 1-2 real projects that "
    "match the role. Address the specific company and role; no generic filler. "
    f"Hard limit: {MAX_WORDS} words. Return JSON with a single 'body' string."
)
_SYSTEM_STRICT = _SYSTEM + " STRICT: your previous draft exceeded the word limit; be shorter."


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"body": {"type": "string"}},
        "required": ["body"],
    }


async def generate_cover_letter(job_id: str) -> dict[str, str]:
    """Generate + persist a cover letter for ``job_id``.

    Returns:
        ``{"cover_letter_id": str}`` (CONTRACT §2).

    Raises:
        JobNotFoundError: If the job does not exist.
    """

    settings = get_settings()
    master = _load_master_profile()
    job = await _load_job(job_id)
    if job is None:
        raise JobNotFoundError(f"job {job_id} not found")

    prompt = _build_prompt(master, job)
    schema = _schema()

    body = ""
    for system in (_SYSTEM, _SYSTEM_STRICT):
        result = await asyncio.to_thread(generate_json, system, prompt, schema)
        body = str(result.get("body", "")).strip()
        if _word_count(body) <= MAX_WORDS:
            break
        logger.info("Cover letter over %d words; retrying stricter.", MAX_WORDS)

    body = _enforce_word_cap(body, MAX_WORDS)

    row = await fetchrow(
        "INSERT INTO cover_letters (job_id, body, model) VALUES ($1::uuid, $2, $3) RETURNING id",
        job_id, body, settings.gemini_model,
    )
    cover_letter_id = str(row["id"])
    logger.info("Cover letter %s created for job %s (%d words).", cover_letter_id, job_id, _word_count(body))
    return {"cover_letter_id": cover_letter_id}


def _build_prompt(master: dict[str, Any], job: dict[str, Any]) -> str:
    identity = master.get("identity") or {}
    projects = master.get("projects") or []
    return (
        f"CANDIDATE: {identity.get('name')} — {identity.get('title')}\n"
        f"SUMMARY: {master.get('summary')}\n"
        f"PROJECTS (use the most relevant 1-2):\n{_project_lines(projects)}\n\n"
        f"COMPANY: {job.get('company_name')}\n"
        f"ROLE: {job.get('title')}\n"
        f"JOB DESCRIPTION:\n{(job.get('description') or '')[:4000]}\n\n"
        f"Write the cover letter body only (<= {MAX_WORDS} words)."
    )


def _project_lines(projects: list[Any]) -> str:
    lines = []
    for proj in projects[:4]:
        if isinstance(proj, dict):
            bullets = "; ".join(str(b) for b in (proj.get("bullets") or [])[:2])
            lines.append(f"- {proj.get('name')}: {bullets}")
    return "\n".join(lines)


def _word_count(text: str) -> int:
    return len(text.split())


def _enforce_word_cap(text: str, max_words: int) -> str:
    """Safety net: hard-trim to ``max_words`` if the model still overran."""

    words = text.split()
    if len(words) <= max_words:
        return text
    logger.warning("Trimming cover letter from %d to %d words.", len(words), max_words)
    return " ".join(words[:max_words]).rstrip(",;:") + "."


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
