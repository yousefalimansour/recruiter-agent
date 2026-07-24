"""Jobs router — ``POST /jobs/{id}/score|tailor|coverletter|apply`` (CONTRACT §2)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import apply as apply_module
from app import coverletter, scoring, tailoring
from app.schemas import ApplyResult, JobScore

router = APIRouter(tags=["jobs"])


class ApplyBody(BaseModel):
    """Body for ``POST /jobs/{id}/apply``; ``dry_run=None`` → env default."""

    dry_run: bool | None = None


@router.post("/jobs/{job_id}/score", response_model=JobScore)
async def score_job(job_id: str) -> JobScore:
    """Score a job against the profile; persist the decision."""

    try:
        return await scoring.score_job(job_id)
    except scoring.JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/tailor")
async def tailor_job(job_id: str) -> dict:
    """Tailor + render the resume for a job (validation-gated)."""

    try:
        return await tailoring.tailor_resume(job_id)
    except tailoring.JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except tailoring.FabricationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/coverletter")
async def coverletter_job(job_id: str) -> dict:
    """Generate + persist a cover letter for a job."""

    try:
        return await coverletter.generate_cover_letter(job_id)
    except tailoring.JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/apply", response_model=ApplyResult)
async def apply_job(job_id: str, body: ApplyBody | None = None) -> ApplyResult:
    """Orchestrate the application (fill/recover/submit or dry-run review)."""

    body = body or ApplyBody()
    try:
        return await apply_module.apply_to_job(job_id, dry_run=body.dry_run)
    except apply_module.JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except apply_module.NotReadyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
