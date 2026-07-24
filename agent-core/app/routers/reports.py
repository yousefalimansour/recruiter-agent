"""Reports router — ``GET /report/daily`` (CONTRACT §2).

Aggregates today's pipeline activity (jobs discovered/qualified/rejected,
applications submitted, items needing manual review, and the top escalation
reasons) into the shared :class:`~app.schemas.DailyReport`. n8n sends this as the
nightly Telegram digest.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.db import fetch, fetchval
from app.schemas import DailyReport

router = APIRouter(tags=["reports"])

_TODAY = "date_trunc('day', now())"


@router.get("/report/daily", response_model=DailyReport)
async def daily_report() -> DailyReport:
    """Return today's aggregate digest."""

    jobs_found = await fetchval(
        f"SELECT count(*) FROM jobs WHERE discovered_at >= {_TODAY}"
    )
    qualified = await fetchval(
        f"SELECT count(*) FROM jobs WHERE discovered_at >= {_TODAY} "
        "AND status IN ('qualified', 'ready_to_apply')"
    )
    rejected = await fetchval(
        f"SELECT count(*) FROM jobs WHERE discovered_at >= {_TODAY} AND status = 'rejected'"
    )
    applied = await fetchval(
        f"SELECT count(*) FROM applications WHERE submitted_at >= {_TODAY} AND status = 'submitted'"
    )
    review_apps = await fetchval(
        f"SELECT count(*) FROM applications WHERE updated_at >= {_TODAY} AND status = 'needs_human'"
    )
    review_jobs = await fetchval(
        f"SELECT count(*) FROM jobs WHERE discovered_at >= {_TODAY} AND status = 'needs_review'"
    )
    blocker_rows = await fetch(
        f"""
        SELECT human_reason FROM applications
        WHERE updated_at >= {_TODAY}
          AND human_reason IS NOT NULL
          AND human_reason <> 'dry_run_review'
        GROUP BY human_reason
        ORDER BY count(*) DESC
        LIMIT 5
        """
    )

    return DailyReport(
        jobs_found=_int(jobs_found),
        qualified=_int(qualified),
        applied=_int(applied),
        need_manual_review=_int(review_apps) + _int(review_jobs),
        rejected=_int(rejected),
        top_blockers=[r["human_reason"] for r in blocker_rows],
    )


def _int(value: object) -> int:
    return int(value) if value is not None else 0
