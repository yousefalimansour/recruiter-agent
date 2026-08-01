"""Apply orchestration + recovery engine (Phase 3 driver + Phase 4, WF4/WF5).

See ../../../PRoject-Plans/Arch/12-PHASE-3-browser-apply.md and 13-PHASE-4-recovery.md.
agent-core owns no browser; it calls ``playwright-svc /apply`` over HTTP and, on a
recoverable failure, runs ONE fix-and-retry (the Phase-4 problem→action table)
before escalating. Hard blockers (otp/captcha/assessment/signature/…) escalate
immediately. ``DRY_RUN`` (CONTRACT §6 rule 4) fills + screenshots but never
submits: the result is normalized to ``status="needs_human"``,
``needs_human=False``, ``human_reason="dry_run_review"`` so n8n can send a
Telegram approval. Every recovery attempt is written to ``recovery_logs`` and the
``applications`` row is updated with the terminal state.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app import coverletter, learning
from app.config import get_settings
from app.db import execute, fetchrow
from app.schemas import AnswerQuery, ApplyRequest, ApplyResult

logger = logging.getLogger(__name__)

_APPLY_TIMEOUT = 180.0
_SVC_TIMEOUT = 60.0

# Hard blockers: never auto-attempt, escalate straight to a human (plan §4.4).
BLOCKERS = frozenset(
    {"otp", "captcha", "assessment", "video_interview", "signature", "unknown_question", "legal"}
)

# Canonical questions used when recovering a screening-question blocker via the
# answer service (the ATS reason tells us the field, not the exact wording).
_CANONICAL_QUESTION = {
    "salary_q": "What are your salary expectations?",
    "salary": "What are your salary expectations?",
    "visa_q": "Do you require visa sponsorship to work here?",
    "sponsorship": "Do you require visa sponsorship to work here?",
    "work_authorization": "Are you legally authorized to work here?",
    "notice_period": "What is your notice period / earliest start date?",
    "start_date": "What is your earliest start date?",
    "years_experience": "How many years of professional experience do you have?",
}

_LINK_PROBLEMS = {
    "missing_portfolio": "portfolio",
    "missing_github": "github",
    "missing_linkedin": "linkedin",
}


class JobNotFoundError(ValueError):
    """Raised when the job id does not exist (router maps to HTTP 404)."""


class NotReadyError(ValueError):
    """Raised when prerequisites (a tailored resume) are missing (HTTP 409)."""


async def apply_to_job(job_id: str, dry_run: bool | None = None) -> ApplyResult:
    """Orchestrate an application for ``job_id`` and return the terminal result.

    Args:
        job_id: The job to apply to.
        dry_run: Override; ``None`` uses the ``DRY_RUN`` env default.

    Raises:
        JobNotFoundError: If the job does not exist.
        NotReadyError: If no tailored resume exists yet for the job.
    """

    settings = get_settings()
    effective_dry_run = settings.dry_run if dry_run is None else dry_run

    job = await _load_job(job_id)
    if job is None:
        raise JobNotFoundError(f"job {job_id} not found")

    resume = await _load_resume_version(job_id)
    if resume is None:
        raise NotReadyError(f"no resume_version for job {job_id}; run /tailor first")
    cover = await _load_cover_letter(job_id)
    prefs = await _load_preferences()

    ats_type = _ats_type(job)
    app_id = await _upsert_application(
        job_id, resume["id"], (cover or {}).get("id"), ats_type
    )

    req = ApplyRequest(
        ats_type=ats_type,
        url=job.get("url") or "",
        resume_path=resume.get("pdf_path") or "",
        cover_letter_path=None,
        profile=_as_dict(resume.get("profile_json")),
        answers=_seed_answers(prefs),
        dry_run=effective_dry_run,
    )

    result = await _call_apply(req, settings.playwright_svc_url)

    if _needs_recovery(result):
        result = await _recover_once(app_id, job, req, result, cover, prefs, settings)

    final = _finalize(result, effective_dry_run)
    await _update_application(app_id, final)
    logger.info("Apply job=%s → status=%s reason=%s", job_id, final.status, final.human_reason)
    return final


# --------------------------------------------------------------------------- #
# playwright-svc calls
# --------------------------------------------------------------------------- #
async def _call_apply(req: ApplyRequest, svc_url: str) -> ApplyResult:
    """POST an ApplyRequest to playwright-svc; map transport errors to 'failed'."""

    url = f"{svc_url.rstrip('/')}/apply"
    try:
        async with httpx.AsyncClient(timeout=_APPLY_TIMEOUT) as client:
            resp = await client.post(url, json=req.model_dump())
            resp.raise_for_status()
            return ApplyResult(**resp.json())
    except httpx.HTTPError as exc:
        logger.warning("playwright-svc /apply failed: %s", exc)
        return ApplyResult(status="failed", error=f"apply transport error: {exc}")


async def _svc_post(svc_url: str, path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """POST to a playwright-svc utility endpoint (/convert, /compress, ...)."""

    url = f"{svc_url.rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=_SVC_TIMEOUT) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return resp.json()
    except httpx.HTTPError as exc:
        logger.warning("playwright-svc %s failed: %s", path, exc)
        return None


# --------------------------------------------------------------------------- #
# Recovery engine (single fix-and-retry budget)
# --------------------------------------------------------------------------- #
async def _recover_once(
    app_id: Any,
    job: dict[str, Any],
    req: ApplyRequest,
    result: ApplyResult,
    cover: dict[str, Any] | None,
    prefs: dict[str, Any],
    settings: Any,
) -> ApplyResult:
    """Run at most one recovery action + retry; log the attempt."""

    problem = _problem_of(result)
    if problem in BLOCKERS:
        await _log_recovery(app_id, problem, "escalate_to_human", "escalated", {"reason": problem})
        return _escalate(result, problem)

    new_req, action, detail = await _plan_and_apply(app_id, problem, req, job, cover, prefs, settings)
    if new_req is None:
        await _log_recovery(app_id, problem, action, "escalated", detail)
        return _escalate(result, problem)

    retry = await _call_apply(new_req, settings.playwright_svc_url)
    if _needs_recovery(retry):
        await _log_recovery(app_id, problem, action, "escalated", detail)
        return _escalate(retry, _problem_of(retry))
    await _log_recovery(app_id, problem, action, "fixed", detail)
    return retry


def _escalate(result: ApplyResult, reason: str) -> ApplyResult:
    """Turn an unrecovered result into a human-review escalation with a reason."""

    return ApplyResult(
        status="needs_human",
        needs_human=True,
        human_reason=reason or "unknown",
        confirmation_ref=result.confirmation_ref,
        screenshot_path=result.screenshot_path,
        error=result.error,
    )


async def _plan_and_apply(
    app_id: Any,
    problem: str,
    req: ApplyRequest,
    job: dict[str, Any],
    cover: dict[str, Any] | None,
    prefs: dict[str, Any],
    settings: Any,
) -> tuple[ApplyRequest | None, str, dict[str, Any]]:
    """Map problem → action, mutate a copy of the request, return the plan.

    Returns ``(new_request | None, action_name, detail)``. ``None`` means the
    problem is not auto-recoverable and the caller should escalate.
    """

    svc_url = settings.playwright_svc_url

    # --- Missing profile link (portfolio/github/linkedin) ---
    if problem in _LINK_PROBLEMS:
        kind = _LINK_PROBLEMS[problem]
        link = (((req.profile.get("identity") or {}).get("links")) or {}).get(kind)
        if link:
            return _with_answer(req, kind, link), "add_profile_link", {"kind": kind, "link": link}
        return None, "add_profile_link", {"kind": kind, "reason": "link not in profile"}

    # --- Cover letter required ---
    if problem in ("cover_letter_required", "cover_letter"):
        cover_body = await _ensure_cover_letter(app_id, job, cover)
        if cover_body:
            return _with_answer(req, "cover_letter", cover_body), "generate_cover_letter", {"chars": len(cover_body)}
        return None, "generate_cover_letter", {"reason": "generation failed"}

    # --- Wrong file format (needs DOCX) ---
    if problem in ("wrong_format", "needs_docx", "docx_required"):
        converted = await _svc_post(svc_url, "/convert", {"path": req.resume_path, "target": "docx"})
        if converted and converted.get("path"):
            return _with_resume(req, converted["path"]), "convert_file", {"path": converted["path"]}
        return None, "convert_file", {"reason": "convert failed"}

    # --- PDF too large ---
    if problem in ("large_pdf", "pdf_too_large", "file_too_large"):
        compressed = await _svc_post(svc_url, "/compress", {"path": req.resume_path, "max_kb": 2000})
        if compressed and compressed.get("path"):
            return _with_resume(req, compressed["path"]), "compress_pdf", {"path": compressed["path"]}
        return None, "compress_pdf", {"reason": "compress failed"}

    # --- Session expired ---
    if problem in ("session_expired", "logged_out"):
        refreshed = await _svc_post(svc_url, "/session/refresh", {"ats_type": req.ats_type})
        if refreshed:
            return req, "refresh_session", {"ats_type": req.ats_type}
        return None, "refresh_session", {"reason": "refresh failed"}

    # --- Transient error / timeout / stale element → plain retry ---
    if problem in ("transient", "timeout", "stale"):
        return req, "retry", {"problem": problem}

    # --- Answerable screening question (salary/visa/notice/years) ---
    canonical = _CANONICAL_QUESTION.get(problem)
    if canonical:
        answer = await learning.resolve(
            AnswerQuery(question=canonical, company_id=_company_id(job))
        )
        if answer.needs_human or answer.answer is None:
            return None, "answer_question", {"question": canonical, "escalated": True}
        return _with_answer(req, problem, answer.answer), "answer_question", {
            "question": canonical, "answer": answer.answer, "source": answer.source,
        }

    # Anything else: not auto-recoverable.
    return None, "escalate_to_human", {"reason": problem}


async def _ensure_cover_letter(
    app_id: Any, job: dict[str, Any], cover: dict[str, Any] | None
) -> str | None:
    """Return an existing cover-letter body, or generate + persist a new one."""

    if cover and cover.get("body"):
        return cover["body"]
    try:
        created = await coverletter.generate_cover_letter(str(job["id"]))
    except Exception as exc:  # noqa: BLE001 - recovery must not crash the flow
        logger.warning("Cover-letter generation failed during recovery: %s", exc)
        return None
    cl_id = created["cover_letter_id"]
    await execute(
        "UPDATE applications SET cover_letter_id = $2::uuid, updated_at = now() WHERE id = $1",
        app_id, cl_id,
    )
    row = await fetchrow("SELECT body FROM cover_letters WHERE id = $1::uuid", cl_id)
    return row["body"] if row else None


def _with_answer(req: ApplyRequest, key: str, value: str) -> ApplyRequest:
    answers = dict(req.answers)
    answers[key] = value
    return req.model_copy(update={"answers": answers})


def _with_resume(req: ApplyRequest, resume_path: str) -> ApplyRequest:
    return req.model_copy(update={"resume_path": resume_path})


# --------------------------------------------------------------------------- #
# Result shaping
# --------------------------------------------------------------------------- #
def _needs_recovery(result: ApplyResult) -> bool:
    if result.status == "failed":
        return True
    if result.status == "needs_human" and result.human_reason != "dry_run_review":
        return True
    return False


def _problem_of(result: ApplyResult) -> str:
    if result.human_reason:
        return result.human_reason
    return _classify_error(result.error)


def _classify_error(error: str | None) -> str:
    low = (error or "").lower()
    if any(k in low for k in ("timeout", "timed out", "connect", "stale", "retry")):
        return "transient"
    if "session" in low or "logged out" in low or "unauthorized" in low:
        return "session_expired"
    return "unknown"


def _finalize(result: ApplyResult, dry_run: bool) -> ApplyResult:
    """Apply the DRY_RUN contract (rule 4) to the terminal result."""

    if not dry_run:
        return result
    # Genuine escalations / failures / skips surface unchanged during dry-run.
    if result.needs_human or result.status in ("failed", "skipped"):
        return result
    # Otherwise the form was filled but not submitted → one-tap review card:
    # status="needs_human" while needs_human=False, reason="dry_run_review".
    return ApplyResult(
        status="needs_human", needs_human=False, human_reason="dry_run_review",
        confirmation_ref=result.confirmation_ref, screenshot_path=result.screenshot_path,
    )


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #
async def _upsert_application(
    job_id: str, resume_version_id: Any, cover_letter_id: Any, ats_type: str
) -> Any:
    """Insert or resume the single application row for a job (idempotent)."""

    row = await fetchrow(
        """
        INSERT INTO applications
            (job_id, resume_version_id, cover_letter_id, ats_type, status, attempt_count)
        VALUES ($1::uuid, $2, $3, $4, 'in_progress', 1)
        ON CONFLICT (job_id) DO UPDATE SET
            status = 'in_progress',
            attempt_count = applications.attempt_count + 1,
            resume_version_id = EXCLUDED.resume_version_id,
            cover_letter_id = COALESCE(EXCLUDED.cover_letter_id, applications.cover_letter_id),
            ats_type = EXCLUDED.ats_type,
            updated_at = now()
        RETURNING id
        """,
        job_id, resume_version_id, cover_letter_id, ats_type,
    )
    return row["id"]


async def _update_application(app_id: Any, final: ApplyResult) -> None:
    await execute(
        """
        UPDATE applications SET
            status = $2,
            needs_human = $3,
            human_reason = $4,
            confirmation_ref = $5,
            screenshot_path = $6,
            error = $7,
            submitted_at = CASE WHEN $2 = 'submitted' THEN now() ELSE submitted_at END,
            updated_at = now()
        WHERE id = $1
        """,
        app_id, final.status, final.needs_human, final.human_reason,
        final.confirmation_ref, final.screenshot_path, final.error,
    )


async def _log_recovery(
    app_id: Any, problem: str, action: str, outcome: str, detail: dict[str, Any]
) -> None:
    await execute(
        """
        INSERT INTO recovery_logs (application_id, problem, action_taken, outcome, detail)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        """,
        app_id, problem, action, outcome, json.dumps(detail, ensure_ascii=False, default=str),
    )


# --------------------------------------------------------------------------- #
# Data loads & helpers
# --------------------------------------------------------------------------- #
async def _load_job(job_id: str) -> dict[str, Any] | None:
    row = await fetchrow(
        """
        -- COALESCE so aggregator listings keep jobs.company_name (see scoring._load_job).
        SELECT j.*, COALESCE(c.name, j.company_name) AS company_name,
               c.ats_type AS company_ats_type
        FROM jobs j LEFT JOIN companies c ON c.id = j.company_id
        WHERE j.id = $1::uuid
        """,
        job_id,
    )
    return dict(row) if row else None


async def _load_resume_version(job_id: str) -> dict[str, Any] | None:
    row = await fetchrow(
        """
        SELECT id, pdf_path, profile_json FROM resume_versions
        WHERE job_id = $1::uuid ORDER BY created_at DESC LIMIT 1
        """,
        job_id,
    )
    return dict(row) if row else None


async def _load_cover_letter(job_id: str) -> dict[str, Any] | None:
    row = await fetchrow(
        """
        SELECT id, body FROM cover_letters
        WHERE job_id = $1::uuid ORDER BY created_at DESC LIMIT 1
        """,
        job_id,
    )
    return dict(row) if row else None


async def _load_preferences() -> dict[str, Any]:
    row = await fetchrow("SELECT prefs FROM user_preferences WHERE id = 1")
    return _as_dict(row["prefs"]) if row else {}


def _ats_type(job: dict[str, Any]) -> str:
    company_ats = job.get("company_ats_type")
    if company_ats:
        return str(company_ats)
    source = job.get("source")
    if source in ("greenhouse", "lever", "ashby"):
        return str(source)
    return "unknown"


def _company_id(job: dict[str, Any]) -> str | None:
    cid = job.get("company_id")
    return str(cid) if cid is not None else None


def _seed_answers(prefs: dict[str, Any]) -> dict[str, Any]:
    """Pre-fill common screening answers from preferences (proactive)."""

    seed = {
        "salary_expectation": prefs.get("minimum_salary"),
        "requires_sponsorship": _yes_no(prefs.get("visa_sponsorship")),
        "authorized_us": _yes_no(prefs.get("authorized_US")),
        "willing_to_relocate": _yes_no(prefs.get("relocate")),
        "employment_type": prefs.get("employment_type"),
        "country": prefs.get("country"),
    }
    return {k: v for k, v in seed.items() if v is not None}


def _yes_no(value: Any) -> str | None:
    if value is None:
        return None
    return "Yes" if value else "No"


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}
