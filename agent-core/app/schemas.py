"""Shared pydantic models — the wire contract for agent-core.

These mirror CONTRACT.md §5 exactly (field names, types, ``Literal`` sets and
defaults). Other modules and the router layer import from here; the Gemini
structured-output schema for scoring is ``JobScore`` minus ``job_id``.

See CONTRACT.md §2 (HTTP shapes) and §5 (schemas).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #
class ScoreDimensions(BaseModel):
    """Per-dimension breakdown behind a job's overall match score."""

    skills_overlap: int
    seniority_fit: int
    location_visa_fit: int
    remote_fit: int
    recency: int


class JobScore(BaseModel):
    """Result of scoring one job against the user's profile/preferences."""

    job_id: str
    match_score: int  # 0..100
    dimensions: ScoreDimensions
    required_skills: list[str]
    missing_skills: list[str]
    salary_meets_minimum: bool | None = None
    red_flags: list[str] = []
    decision: Literal["apply", "human_review", "reject"]
    reasons: list[str] = []


# --------------------------------------------------------------------------- #
# Apply
# --------------------------------------------------------------------------- #
class ApplyRequest(BaseModel):
    """Payload sent to playwright-svc ``POST /apply`` (CONTRACT.md §2)."""

    ats_type: str
    url: str
    resume_path: str
    cover_letter_path: str | None = None
    profile: dict
    answers: dict = {}
    dry_run: bool = True


class ApplyResult(BaseModel):
    """Outcome of an application attempt (returned by apply flows)."""

    status: Literal["submitted", "needs_human", "failed", "skipped"]
    needs_human: bool = False
    # otp|captcha|assessment|signature|unknown_question|dry_run_review|...
    human_reason: str | None = None
    confirmation_ref: str | None = None
    screenshot_path: str | None = None
    error: str | None = None


# --------------------------------------------------------------------------- #
# Answering / learning
# --------------------------------------------------------------------------- #
class AnswerQuery(BaseModel):
    """Question lookup request for ``POST /answers/resolve``."""

    question: str
    field_type: str = "text"
    company_id: str | None = None


class AnswerResult(BaseModel):
    """Resolved answer plus provenance and escalation flag."""

    answer: str | None
    source: Literal["stored", "preferences", "profile", "generated", "none"]
    confidence: float
    needs_human: bool


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
class DailyReport(BaseModel):
    """Nightly digest aggregate for ``GET /report/daily``."""

    jobs_found: int
    qualified: int
    applied: int
    need_manual_review: int
    rejected: int
    top_blockers: list[str] = []
