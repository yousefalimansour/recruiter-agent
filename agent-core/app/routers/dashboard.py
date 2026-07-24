"""Dashboard router — read-only aggregates for the recruiter-web frontend.

Two endpoints power the Next.js dashboard (recruiter-web
``FRONTEND-CONTRACT.md`` §"Backend endpoints to ADD to agent-core"):

- ``GET /dashboard/overview`` → funnel + daily digest + Track-B outreach counts,
  aggregated from the Postgres tables of CONTRACT.md §4.
- ``GET /dashboard/recent`` → the latest applications joined to jobs/companies.

Everything here is **zero-safe**: on an empty (or unreachable-then-empty) DB the
endpoints return zeros / empty lists rather than raising, so the frontend can
render its "demo data" fallback without a 500. The ``daily`` block reuses the
existing ``/report/daily`` aggregation (``app.routers.reports.daily_report``).

See recruiter-web/FRONTEND-CONTRACT.md and CONTRACT.md §2/§4.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel

from app.db import fetch, fetchval
from app.routers.reports import daily_report
from app.schemas import DailyReport

router = APIRouter(tags=["dashboard"])


# --------------------------------------------------------------------------- #
# Response models (frontend wire shapes — mirror recruiter-web lib/types.ts)
# --------------------------------------------------------------------------- #
class FunnelCounts(BaseModel):
    """Pipeline funnel: jobs flow discovered → qualified → applied → submitted → replied."""

    discovered: int = 0
    qualified: int = 0
    applied: int = 0
    submitted: int = 0
    replied: int = 0


class OutreachCounts(BaseModel):
    """Track-B cold-email counters (from ``outreach_contacts`` / ``outreach_sends``)."""

    queued: int = 0
    sent: int = 0
    replied: int = 0
    bounced: int = 0


class DashboardOverview(BaseModel):
    """Aggregate snapshot for ``GET /dashboard/overview``."""

    daily: DailyReport
    funnel: FunnelCounts
    outreach: OutreachCounts
    reply_rate: float = 0.0
    generated_at: str


class RecentItem(BaseModel):
    """One row of the "recent applications" table."""

    company: str
    role: str
    ats: str
    status: str
    match_score: int | None = None
    time: str


class RecentApplications(BaseModel):
    """Envelope for ``GET /dashboard/recent``."""

    items: list[RecentItem] = []


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
@router.get("/dashboard/overview", response_model=DashboardOverview)
async def dashboard_overview() -> DashboardOverview:
    """Return the funnel + daily digest + outreach snapshot for the dashboard."""

    daily = await daily_report()

    # --- Funnel: cumulative pipeline stages -------------------------------- #
    discovered = await fetchval("SELECT count(*) FROM jobs")
    qualified = await fetchval(
        "SELECT count(*) FROM jobs WHERE status IN ('qualified', 'ready_to_apply')"
    )
    applied = await fetchval("SELECT count(*) FROM applications")
    submitted = await fetchval(
        "SELECT count(*) FROM applications WHERE status = 'submitted'"
    )
    replied = await fetchval(
        "SELECT count(*) FROM applications WHERE status = 'replied'"
    )

    funnel = FunnelCounts(
        discovered=_int(discovered),
        qualified=_int(qualified),
        applied=_int(applied),
        submitted=_int(submitted),
        replied=_int(replied),
    )

    # --- Outreach (Track B) ------------------------------------------------- #
    queued = await fetchval(
        "SELECT count(*) FROM outreach_contacts WHERE status IN ('new', 'queued')"
    )
    sent = await fetchval(
        "SELECT count(*) FROM outreach_sends WHERE sent_at IS NOT NULL"
    )
    out_replied = await fetchval(
        "SELECT count(*) FROM outreach_sends WHERE replied_at IS NOT NULL"
    )
    bounced = await fetchval(
        "SELECT count(*) FROM outreach_sends WHERE bounced IS TRUE"
    )

    outreach = OutreachCounts(
        queued=_int(queued),
        sent=_int(sent),
        replied=_int(out_replied),
        bounced=_int(bounced),
    )

    reply_rate = round(outreach.replied / outreach.sent, 4) if outreach.sent else 0.0

    return DashboardOverview(
        daily=daily,
        funnel=funnel,
        outreach=outreach,
        reply_rate=reply_rate,
        generated_at=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/dashboard/recent", response_model=RecentApplications)
async def dashboard_recent(limit: int = 10) -> RecentApplications:
    """Return the most recent applications joined to their job + company."""

    limit = max(1, min(limit, 100))
    rows = await fetch(
        """
        SELECT
            c.name          AS company,
            j.title         AS role,
            a.ats_type      AS ats,
            a.status        AS status,
            j.match_score   AS match_score,
            COALESCE(a.submitted_at, a.updated_at, a.created_at) AS time
        FROM applications a
        JOIN jobs j ON j.id = a.job_id
        LEFT JOIN companies c ON c.id = j.company_id
        ORDER BY COALESCE(a.submitted_at, a.updated_at, a.created_at) DESC
        LIMIT $1
        """,
        limit,
    )

    items = [
        RecentItem(
            company=r["company"] or "—",
            role=r["role"] or "—",
            ats=r["ats"] or "unknown",
            status=r["status"] or "pending",
            match_score=r["match_score"],
            time=_iso(r["time"]),
        )
        for r in rows
    ]
    return RecentApplications(items=items)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _int(value: object) -> int:
    return int(value) if value is not None else 0


def _iso(value: object) -> str:
    """Render a timestamp column as an ISO-8601 string (empty string if null)."""

    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if value is not None else ""
