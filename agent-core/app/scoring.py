"""Match scoring: the single LLM call that gates the pipeline (Phase 1, WF2).

See ../../../PRoject-Plans/Arch/10-PHASE-1-discovery-scoring.md §4. We load the job
and ``user_preferences``, ask Gemini for a schema-locked score (schema == the
shared :class:`~app.schemas.JobScore` **minus** ``job_id``), then recompute the
overall score deterministically from the weighted dimensions and derive the
apply/human_review/reject decision from the env thresholds
(``SCORE_APPLY_THRESHOLD`` / ``SCORE_REVIEW_THRESHOLD``). The rubric forbids
inventing skills and prefers ``human_review`` when unsure (guardrails live in the
system prompt *and* in the deterministic override here). Every call is persisted
to ``ai_decisions`` for audit; ``jobs.match_score``/``status``/``priority_rank``
are updated.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Any

from app import discovery
from app.config import get_settings
from app.db import execute, fetchrow
from app.llm import generate_json
from app.schemas import JobScore, ScoreDimensions

logger = logging.getLogger(__name__)

# Weighting (plan §4). Sums to 1.0; each dimension is scored 0..100 by the model.
_WEIGHTS = {
    "skills_overlap": 0.40,
    "seniority_fit": 0.20,
    "location_visa_fit": 0.20,
    "remote_fit": 0.15,
    "recency": 0.05,
}

_STAGE = "scoring"

# job.status set from the decision (plan §4 / data-model state machine).
_STATUS_FOR_DECISION = {
    "apply": "qualified",
    "human_review": "needs_review",
    "reject": "rejected",
}

_SYSTEM_PROMPT = (
    "You are a precise technical recruiter scoring how well ONE job matches a "
    "candidate. Score ONLY on the provided profile/preferences — NEVER invent "
    "skills, seniority, or experience the candidate does not have. Each dimension "
    "is an integer 0..100. If a hard requirement is unmet (work authorization, "
    "years of experience) lower location_visa_fit / seniority_fit and add a "
    "red_flag. If you are uncertain, prefer the 'human_review' decision, never "
    "'apply'. List required_skills from the job and missing_skills the candidate "
    "lacks. Return strictly the requested JSON."
)


class JobNotFoundError(ValueError):
    """Raised when a job id does not exist (router maps this to HTTP 404)."""


def _score_schema() -> dict[str, Any]:
    """JSON schema for structured output == ``JobScore`` minus ``job_id``."""

    dim = {"type": "integer", "minimum": 0, "maximum": 100}
    return {
        "type": "object",
        "properties": {
            "match_score": dim,
            "dimensions": {
                "type": "object",
                "properties": {
                    "skills_overlap": dim,
                    "seniority_fit": dim,
                    "location_visa_fit": dim,
                    "remote_fit": dim,
                    "recency": dim,
                },
                "required": list(_WEIGHTS.keys()),
            },
            "required_skills": {"type": "array", "items": {"type": "string"}},
            "missing_skills": {"type": "array", "items": {"type": "string"}},
            "salary_meets_minimum": {"type": "boolean", "nullable": True},
            "red_flags": {"type": "array", "items": {"type": "string"}},
            "decision": {"type": "string", "enum": ["apply", "human_review", "reject"]},
            "reasons": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["match_score", "dimensions", "required_skills", "missing_skills", "decision"],
    }


def _build_prompt(job: dict[str, Any], prefs: dict[str, Any]) -> str:
    """Compose the user prompt from the job row + preferences."""

    salary = _format_salary(job)
    return (
        "CANDIDATE PREFERENCES (the knowledge base — treat as ground truth):\n"
        f"{json.dumps(prefs, ensure_ascii=False, indent=2)}\n\n"
        "JOB POSTING:\n"
        f"- title: {job.get('title')}\n"
        f"- company: {job.get('company_name')}\n"
        f"- location: {job.get('location')} (remote={job.get('remote')}, country={job.get('country')})\n"
        f"- seniority(guess): {job.get('seniority')}\n"
        f"- salary: {salary}\n"
        f"- tech_stack: {job.get('tech_stack')}\n"
        f"- description:\n{(job.get('description') or '')[:6000]}\n\n"
        "Score each dimension 0..100 and decide. Remember: never invent skills; "
        "prefer human_review when unsure."
    )


async def score_job(job_id: str) -> JobScore:
    """Score one job, persist the decision and return a :class:`JobScore`.

    Raises:
        JobNotFoundError: If ``job_id`` does not exist.
    """

    settings = get_settings()
    job = await _load_job(job_id)
    if job is None:
        raise JobNotFoundError(f"job {job_id} not found")

    prefs = _as_dict(
        (await fetchrow("SELECT prefs FROM user_preferences WHERE id = 1") or {}).get("prefs")
    )

    system = _SYSTEM_PROMPT
    prompt = _build_prompt(job, prefs)
    schema = _score_schema()
    raw = await asyncio.to_thread(generate_json, system, prompt, schema)

    dimensions = _clean_dimensions(raw.get("dimensions", {}))
    overall = _weighted_overall(dimensions)
    required_skills = [str(s) for s in raw.get("required_skills", [])]
    missing_skills = [str(s) for s in raw.get("missing_skills", [])]
    red_flags = [str(s) for s in raw.get("red_flags", [])]
    reasons = [str(s) for s in raw.get("reasons", [])]
    salary_meets = _salary_meets_minimum(job, prefs, raw.get("salary_meets_minimum"))

    decision = _decide(overall, salary_meets, red_flags, settings)

    score = JobScore(
        job_id=job_id,
        match_score=overall,
        dimensions=ScoreDimensions(**dimensions),
        required_skills=required_skills,
        missing_skills=missing_skills,
        salary_meets_minimum=salary_meets,
        red_flags=red_flags,
        decision=decision,
        reasons=reasons,
    )

    await _persist(job, score, dimensions, system, prompt, settings.gemini_model)
    return score


async def _load_job(job_id: str) -> dict[str, Any] | None:
    row = await fetchrow(
        """
        -- COALESCE, not c.name: `j.*` already carries jobs.company_name, and a
        -- bare `c.name AS company_name` shadows it with NULL for aggregator
        -- listings that have no companies row — which would feed the scorer a
        -- company literally named "None".
        SELECT j.*, COALESCE(c.name, j.company_name) AS company_name
        FROM jobs j LEFT JOIN companies c ON c.id = j.company_id
        WHERE j.id = $1::uuid
        """,
        job_id,
    )
    return dict(row) if row else None


def _clean_dimensions(raw: dict[str, Any]) -> dict[str, int]:
    """Coerce/clamp the five dimensions to ints in 0..100 (missing → 0)."""

    return {name: _clamp(raw.get(name, 0)) for name in _WEIGHTS}


def _weighted_overall(dimensions: dict[str, int]) -> int:
    """Deterministic overall score from the weighted dimensions (plan §4)."""

    total = sum(dimensions[name] * weight for name, weight in _WEIGHTS.items())
    return _clamp(round(total))


def _decide(
    overall: int,
    salary_meets: bool | None,
    red_flags: list[str],
    settings: Any,
) -> str:
    """Threshold decision with the plan's forced-review guardrails."""

    if overall >= settings.score_apply_threshold:
        decision = "apply"
    elif overall >= settings.score_review_threshold:
        decision = "human_review"
    else:
        decision = "reject"

    # Force human_review on strong-but-risky jobs (plan §4).
    if decision == "apply":
        if salary_meets is False:
            return "human_review"
        if any(_is_visa_flag(f) for f in red_flags):
            return "human_review"
    return decision


def _is_visa_flag(flag: str) -> bool:
    low = flag.lower()
    return any(k in low for k in ("visa", "authorization", "authorized", "sponsor", "citizen"))


def _salary_meets_minimum(job: dict[str, Any], prefs: dict[str, Any], llm_value: Any) -> bool | None:
    """Prefer a deterministic salary check; fall back to the model's opinion."""

    minimum = _parse_amount(prefs.get("minimum_salary"))
    job_salary = job.get("salary_max") or job.get("salary_min")
    if minimum is not None and job_salary is not None:
        try:
            return float(job_salary) >= minimum
        except (TypeError, ValueError):
            pass
    if isinstance(llm_value, bool):
        return llm_value
    return None


async def _persist(
    job: dict[str, Any],
    score: JobScore,
    dimensions: dict[str, int],
    system: str,
    prompt: str,
    model: str,
) -> None:
    """Write the ``ai_decisions`` audit row and update the ``jobs`` row."""

    reasons_blob = json.dumps(
        {
            "dimensions": dimensions,
            "reasons": score.reasons,
            "red_flags": score.red_flags,
            "required_skills": score.required_skills,
            "missing_skills": score.missing_skills,
            "salary_meets_minimum": score.salary_meets_minimum,
        },
        ensure_ascii=False,
    )
    prompt_hash = hashlib.sha256(f"{system}\n{prompt}".encode("utf-8")).hexdigest()

    await execute(
        """
        INSERT INTO ai_decisions
            (job_id, stage, decision, score, reasons, model, prompt_hash, tokens_in, tokens_out)
        VALUES ($1::uuid, $2, $3, $4, $5::jsonb, $6, $7, NULL, NULL)
        """,
        score.job_id, _STAGE, score.decision, score.match_score,
        reasons_blob, model, prompt_hash,
    )

    priority_rank = discovery.compute_priority_rank(
        job.get("country"), job.get("remote"), job.get("posted_at"), score.match_score,
        job.get("seniority"),
    )
    await execute(
        "UPDATE jobs SET match_score = $2, status = $3, priority_rank = $4 WHERE id = $1::uuid",
        score.job_id, score.match_score, _STATUS_FOR_DECISION[score.decision], priority_rank,
    )


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #
def _clamp(value: Any) -> int:
    try:
        return max(0, min(100, int(round(float(value)))))
    except (TypeError, ValueError):
        return 0


def _parse_amount(value: Any) -> float | None:
    """Extract a leading numeric amount from e.g. ``"3500 USD"``."""

    if value is None:
        return None
    match = re.search(r"[\d,.]+", str(value))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _format_salary(job: dict[str, Any]) -> str:
    lo, hi, cur = job.get("salary_min"), job.get("salary_max"), job.get("salary_currency") or ""
    if lo or hi:
        return f"{lo or '?'}–{hi or '?'} {cur}".strip()
    return "not disclosed"


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}
