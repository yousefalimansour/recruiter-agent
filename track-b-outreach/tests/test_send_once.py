"""Regression tests for the SEND-ONCE contract in ``send.py``.

This list of recruiters is contacted exactly one time, ever. A duplicate email
is unrecoverable and embarrassing, so the guarantee is pinned by tests:

  1. A contact that is already claimed is NEVER handed to SMTP.
  2. The claim is written BEFORE SMTP is touched (so a crash loses an email
     rather than duplicating one).
  3. A provably-pre-send failure (auth/connect) releases the claim for retry.
  4. An ambiguous failure KEEPS the claim, so the contact is never re-sent.
  5. Real sending refuses to run unless OUTREACH_ENABLED is true.
"""

from __future__ import annotations

import asyncio
import smtplib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import send as send_mod  # noqa: E402
from config import Settings  # noqa: E402


class FakeConn:
    """Minimal asyncpg-shaped stub that records the SQL it is asked to run."""

    def __init__(self, *, rows, claim_returns):
        self._rows = rows
        self._claim_returns = list(claim_returns)
        self.executed: list[str] = []
        self.claims = 0

    async def fetchval(self, query, *args):
        q = " ".join(query.split())
        if "min(sent_at)" in q:
            return None  # no history -> day 0 of warm-up
        if "interval" in q:
            return 0  # nothing sent in last 24h
        if q.startswith("INSERT INTO outreach_sends"):
            self.claims += 1
            return self._claim_returns.pop(0) if self._claim_returns else None
        if "count(*) FROM outreach_contacts" in q:
            return 0
        if "count(*) FROM outreach_sends" in q:
            return 1
        return None

    async def fetch(self, query, *args):
        return self._rows

    async def execute(self, query, *args):
        self.executed.append(" ".join(query.split()))
        return "UPDATE 1"

    async def close(self):
        return None


CONTACT = {
    "id": "11111111-1111-1111-1111-111111111111",
    "email": "recruiter@example.com",
    "company_name": "Example Co",
    "domain": "example.com",
    "country_guess": "SA",
}


@pytest.fixture
def wired(monkeypatch, tmp_path):
    """Patch settings, profile, personalization and the CV so run() is isolated."""
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 fake")

    settings = Settings(
        smtp_host="smtp.gmail.com",
        smtp_user="me@gmail.com",
        smtp_password="app-password",
        mail_from="Me <me@gmail.com>",
        outreach_enabled=True,
        outreach_cv_path=str(cv),
        outreach_min_delay_sec=0.0,
        outreach_max_delay_sec=0.0,
    )
    monkeypatch.setattr(send_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(send_mod, "load_profile", lambda: {"identity": {"name": "Yousef"}})
    monkeypatch.setattr(
        send_mod,
        "personalize",
        lambda contact, profile, settings: {
            "subject": "Backend engineer available",
            "body": "Hello",
            "sector": "tech",
            "source": "test",
        },
    )
    return settings


def _run(conn, monkeypatch, smtp_side_effect=None):
    """Drive send_mod.run() against a FakeConn, recording SMTP invocations."""
    sent: list[str] = []

    def fake_smtp(settings, msg):
        sent.append(msg["To"])
        if smtp_side_effect:
            raise smtp_side_effect

    monkeypatch.setattr(send_mod, "connect", lambda s: _async(conn))
    monkeypatch.setattr(send_mod, "send_via_smtp", fake_smtp)
    asyncio.run(send_mod.run(limit=None, dry_run=False))
    return sent


async def _async(value):
    return value


def test_already_claimed_contact_is_never_emailed(wired, monkeypatch):
    """Guard 1: a pre-existing claim means SMTP is never invoked."""
    conn = FakeConn(rows=[CONTACT], claim_returns=[None])  # conflict -> no id
    sent = _run(conn, monkeypatch)
    assert sent == [], "a contact with an existing claim must never be emailed again"
    assert conn.claims == 1


def test_claim_is_written_before_smtp(wired, monkeypatch):
    """Guard 2: the durable claim precedes the SMTP handoff."""
    order: list[str] = []
    conn = FakeConn(rows=[CONTACT], claim_returns=["claim-1"])

    real_fetchval = conn.fetchval

    async def tracking_fetchval(query, *args):
        if " ".join(query.split()).startswith("INSERT INTO outreach_sends"):
            order.append("claim")
        return await real_fetchval(query, *args)

    conn.fetchval = tracking_fetchval

    def fake_smtp(settings, msg):
        order.append("smtp")

    monkeypatch.setattr(send_mod, "connect", lambda s: _async(conn))
    monkeypatch.setattr(send_mod, "send_via_smtp", fake_smtp)
    asyncio.run(send_mod.run(limit=None, dry_run=False))

    assert order == ["claim", "smtp"], "claim must be durable before SMTP is touched"
    assert any("UPDATE outreach_sends SET sent_at" in q for q in conn.executed)


def test_pre_send_failure_releases_claim(wired, monkeypatch):
    """Guard 3: auth failure never reached the server -> safe to requeue."""
    conn = FakeConn(rows=[CONTACT], claim_returns=["claim-1"])
    _run(conn, monkeypatch, smtp_side_effect=smtplib.SMTPAuthenticationError(535, b"bad creds"))

    assert any("DELETE FROM outreach_sends" in q for q in conn.executed), "claim should be released"
    assert any("status = 'queued'" in q for q in conn.executed), "contact should return to queue"
    assert not any("SET sent_at" in q for q in conn.executed)


def test_ambiguous_failure_keeps_claim(wired, monkeypatch):
    """Guard 4: unknown failure -> keep the claim, never risk a second email."""
    conn = FakeConn(rows=[CONTACT], claim_returns=["claim-1"])
    _run(conn, monkeypatch, smtp_side_effect=RuntimeError("connection reset mid-DATA"))

    assert not any("DELETE FROM outreach_sends" in q for q in conn.executed), (
        "an ambiguous failure must NOT release the claim -- the message may have been delivered"
    )
    assert not any("SET sent_at" in q for q in conn.executed)


def test_refuses_to_send_when_not_armed(wired, monkeypatch, tmp_path):
    """Guard 5: OUTREACH_ENABLED=false makes a real send impossible."""
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 fake")
    disarmed = Settings(
        smtp_host="smtp.gmail.com",
        outreach_enabled=False,
        outreach_cv_path=str(cv),
    )
    monkeypatch.setattr(send_mod, "get_settings", lambda: disarmed)

    with pytest.raises(SystemExit, match="OUTREACH_ENABLED"):
        asyncio.run(send_mod.run(limit=None, dry_run=False))
