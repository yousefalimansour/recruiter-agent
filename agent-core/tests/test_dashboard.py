"""Dashboard read-endpoints must be zero-safe and match the frontend shapes.

The DB boundary (``fetch`` / ``fetchval`` used by ``app.routers.dashboard`` and
its delegate ``app.routers.reports``) is mocked, so these run without keys or a
live database (CONTRACT §7). See recruiter-web/FRONTEND-CONTRACT.md for shapes.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from app.routers import dashboard, reports


def _mock_scalars(monkeypatch: pytest.MonkeyPatch, values: dict[str, int]) -> None:
    """Route each SQL query to a canned scalar based on the table it touches."""

    async def fake_fetchval(query: str, *_args) -> int:
        q = query.lower()
        if "from jobs" in q and "status in ('qualified'" in q:
            return values.get("jobs_qualified", 0)
        if "from jobs" in q and "status = 'rejected'" in q:
            return values.get("jobs_rejected", 0)
        if "from jobs" in q and "status = 'needs_review'" in q:
            return values.get("jobs_needs_review", 0)
        if "from jobs" in q:
            return values.get("jobs_total", 0)
        if "from applications" in q and "status = 'submitted'" in q:
            return values.get("apps_submitted", 0)
        if "from applications" in q and "status = 'needs_human'" in q:
            return values.get("apps_needs_human", 0)
        if "from applications" in q and "status = 'replied'" in q:
            return values.get("apps_replied", 0)
        if "from applications" in q:
            return values.get("apps_total", 0)
        if "from outreach_contacts" in q:
            return values.get("outreach_queued", 0)
        if "from outreach_sends" in q and "replied_at" in q:
            return values.get("outreach_replied", 0)
        if "from outreach_sends" in q and "bounced" in q:
            return values.get("outreach_bounced", 0)
        if "from outreach_sends" in q:
            return values.get("outreach_sent", 0)
        return 0

    # ``daily_report`` lives in reports.py and calls its own ``fetchval``/``fetch``.
    monkeypatch.setattr(dashboard, "fetchval", fake_fetchval)
    monkeypatch.setattr(reports, "fetchval", fake_fetchval)


def test_overview_empty_db_is_zero_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_scalars(monkeypatch, values={})

    async def fake_fetch(*_args, **_kwargs):
        return []  # reports.daily_report blocker rows

    monkeypatch.setattr(reports, "fetch", fake_fetch)

    result = asyncio.run(dashboard.dashboard_overview())

    # Daily digest (mirrors DailyReport / frontend `daily`).
    assert result.daily.jobs_found == 0
    assert result.daily.top_blockers == []
    # Funnel + outreach all zeroed, never crashing.
    assert result.funnel.discovered == 0 and result.funnel.replied == 0
    assert result.outreach.sent == 0 and result.outreach.bounced == 0
    # reply_rate must not divide-by-zero.
    assert result.reply_rate == 0.0
    # generated_at is a valid ISO-8601 timestamp.
    assert datetime.fromisoformat(result.generated_at)


def test_overview_aggregates_and_reply_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_scalars(
        monkeypatch,
        values={
            "jobs_total": 120,
            "jobs_qualified": 40,
            "jobs_rejected": 30,
            "apps_total": 25,
            "apps_submitted": 18,
            "apps_replied": 3,
            "apps_needs_human": 4,
            "jobs_needs_review": 2,
            "outreach_queued": 50,
            "outreach_sent": 20,
            "outreach_replied": 5,
            "outreach_bounced": 1,
        },
    )

    async def fake_fetch(*_args, **_kwargs):
        return [{"human_reason": "captcha"}, {"human_reason": "otp"}]

    monkeypatch.setattr(reports, "fetch", fake_fetch)

    result = asyncio.run(dashboard.dashboard_overview())

    assert result.daily.jobs_found == 120
    assert result.daily.qualified == 40
    assert result.daily.applied == 18
    assert result.daily.need_manual_review == 6  # 4 apps + 2 jobs
    assert result.daily.rejected == 30
    assert result.daily.top_blockers == ["captcha", "otp"]

    assert result.funnel.discovered == 120
    assert result.funnel.qualified == 40
    assert result.funnel.applied == 25
    assert result.funnel.submitted == 18
    assert result.funnel.replied == 3

    assert result.outreach.queued == 50
    assert result.outreach.sent == 20
    assert result.outreach.replied == 5
    assert result.outreach.bounced == 1
    assert result.reply_rate == 0.25  # 5 / 20


def test_recent_empty_db_returns_empty_items(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch(*_args, **_kwargs):
        return []

    monkeypatch.setattr(dashboard, "fetch", fake_fetch)

    result = asyncio.run(dashboard.dashboard_recent(limit=10))
    assert result.items == []


def test_recent_maps_rows_and_handles_nulls(monkeypatch: pytest.MonkeyPatch) -> None:
    when = datetime(2026, 7, 21, 9, 30, tzinfo=timezone.utc)
    captured: dict[str, object] = {}

    async def fake_fetch(query: str, *args):
        captured["limit"] = args[0]
        return [
            {
                "company": "Acme",
                "role": "Backend Engineer",
                "ats": "greenhouse",
                "status": "submitted",
                "match_score": 87,
                "time": when,
            },
            {  # nullable fields → safe fallbacks, no crash
                "company": None,
                "role": None,
                "ats": None,
                "status": None,
                "match_score": None,
                "time": None,
            },
        ]

    monkeypatch.setattr(dashboard, "fetch", fake_fetch)

    result = asyncio.run(dashboard.dashboard_recent(limit=5))

    assert captured["limit"] == 5  # limit forwarded as a bound param
    first, second = result.items
    assert first.company == "Acme"
    assert first.role == "Backend Engineer"
    assert first.ats == "greenhouse"
    assert first.status == "submitted"
    assert first.match_score == 87
    assert first.time == when.isoformat()
    # Null row falls back rather than raising.
    assert second.company == "—" and second.ats == "unknown"
    assert second.status == "pending" and second.match_score is None
    assert second.time == ""


def test_recent_limit_is_clamped(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    async def fake_fetch(query: str, *args):
        captured["limit"] = args[0]
        return []

    monkeypatch.setattr(dashboard, "fetch", fake_fetch)

    asyncio.run(dashboard.dashboard_recent(limit=9999))
    assert captured["limit"] == 100  # upper bound
    asyncio.run(dashboard.dashboard_recent(limit=0))
    assert captured["limit"] == 1  # lower bound
