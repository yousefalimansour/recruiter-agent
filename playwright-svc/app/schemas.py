"""Pydantic request/response models for playwright-svc.

These mirror the shared schemas in CONTRACT §5 exactly (``ApplyRequest`` /
``ApplyResult``). ``playwright-svc`` is a *separate* service from ``agent-core``
and must not import its ``schemas.py``; instead we keep a byte-compatible copy of
the two shared models here plus the small per-endpoint request/response models
that only this service needs (render / session / convert / compress).

Any change to ``ApplyRequest`` / ``ApplyResult`` MUST be mirrored in
``agent-core/app/schemas.py`` and vice-versa — they are wire-compatible.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Shared with agent-core (CONTRACT §5) — keep field names/types identical.
# ---------------------------------------------------------------------------


class ApplyRequest(BaseModel):
    """Input to ``POST /apply`` (CONTRACT §5).

    ``resume_path`` / ``cover_letter_path`` are paths inside the shared ``/data``
    volume (produced by ``/render`` or the tailoring stage). ``profile`` is the
    tailored ``master_profile`` dict; ``answers`` maps screening-question text to
    a pre-resolved answer value (resolved upstream by agent-core's answer
    service). ``dry_run`` follows CONTRACT §6 rule 4.
    """

    ats_type: str
    url: str
    resume_path: str
    cover_letter_path: str | None = None
    profile: dict = Field(default_factory=dict)
    answers: dict = Field(default_factory=dict)
    dry_run: bool = True


class ApplyResult(BaseModel):
    """Output of ``POST /apply`` (CONTRACT §5).

    ``human_reason`` is a short machine token such as ``otp`` | ``captcha`` |
    ``assessment`` | ``video_interview`` | ``signature`` | ``unknown_question`` |
    ``dry_run_review``. Note the dry-run special case (CONTRACT §6 rule 4):
    ``status="needs_human"`` while ``needs_human=False`` and
    ``human_reason="dry_run_review"``.
    """

    status: Literal["submitted", "needs_human", "failed", "skipped"]
    needs_human: bool = False
    human_reason: str | None = None
    confirmation_ref: str | None = None
    screenshot_path: str | None = None
    error: str | None = None


# ---------------------------------------------------------------------------
# playwright-svc-only endpoint models (CONTRACT §2 playwright-svc rows).
# ---------------------------------------------------------------------------


class HealthResponse(BaseModel):
    """``GET /health`` → ``{"status":"ok"}`` (CONTRACT §0)."""

    status: Literal["ok"] = "ok"


class RenderRequest(BaseModel):
    """``POST /render`` input: a master-profile dict + a file label."""

    profile: dict
    label: str = "resume"


class RenderResponse(BaseModel):
    """``POST /render`` output: path to the rendered PDF in ``/data``."""

    pdf_path: str


class SessionRefreshRequest(BaseModel):
    """``POST /session/refresh`` input: which ATS session to re-establish."""

    ats_type: str


class SessionRefreshResponse(BaseModel):
    """``POST /session/refresh`` output."""

    ok: bool = True


class ConvertRequest(BaseModel):
    """``POST /convert`` input: source file path + target format (e.g. docx)."""

    path: str
    target: Literal["docx", "pdf"] = "docx"


class ConvertResponse(BaseModel):
    """``POST /convert`` output: path to the converted file."""

    path: str


class CompressRequest(BaseModel):
    """``POST /compress`` input: source PDF path + size ceiling in kilobytes."""

    path: str
    max_kb: int = 2000


class CompressResponse(BaseModel):
    """``POST /compress`` output: path to the (possibly) compressed PDF."""

    path: str
