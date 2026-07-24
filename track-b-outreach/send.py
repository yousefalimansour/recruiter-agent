"""Throttled, warmed-up cold-email sender for Track B.

Selects up to the daily throttle of ``status='queued'`` contacts (corporate
domains first), personalizes each with ``personalize.py``, attaches the tailored
CV PDF, sends over SMTP (STARTTLS), logs ``outreach_sends`` idempotently
(ON CONFLICT (contact_id) DO NOTHING) and flips the contact to ``status='sent'``.
A randomized delay is inserted between sends.

----------------------------------------------------------------------------
DELIVERABILITY PREREQUISITES (read before the first real send)
----------------------------------------------------------------------------
Cold mail from a fresh domain is dropped by Gulf corporate filters unless the
sending domain is authenticated and warmed:

  * SPF   — publish a TXT record listing the hosts allowed to send for the
            domain (e.g. ``v=spf1 include:<provider> -all``). Without it,
            receivers can't verify the envelope sender.
  * DKIM  — enable DKIM signing at the provider and publish the public key as a
            ``<selector>._domainkey`` TXT record so bodies are cryptographically
            signed and tamper-evident.
  * DMARC — publish ``_dmarc`` TXT (``v=DMARC1; p=quarantine; rua=...``) so
            receivers know how to treat SPF/DKIM failures and you get reports.
  * Warm-up — do NOT blast all ~109 at once. Start ~10-20/day and ramp; this
            module enforces a warm-up cap (see ``effective_daily_limit``) on top
            of ``DAILY_EMAIL_THROTTLE``, plus randomized inter-send delays.
  * Sender path — Gmail dropped "less secure apps" basic auth, but authenticated
            SMTP still works via an **App Password** (requires 2-Step
            Verification): ``smtp.gmail.com:587`` STARTTLS, 500 msg/day on a
            free account. Do NOT use a bulk-email API (SendGrid / Mailgun /
            Postmark / Brevo) for this list — their acceptable-use policies
            require prior opt-in and suspend accounts for cold outreach. A
            normal mailbox sending ~15 personalized messages a day is ordinary
            mail, not bulk sending.

----------------------------------------------------------------------------
SEND-ONCE CONTRACT (this list is contacted exactly one time, ever)
----------------------------------------------------------------------------
Four independent guards make a second email to the same address impossible:

  1. ``outreach_contacts.email`` is UNIQUE and ``clean_csv.py`` upserts with
     ON CONFLICT DO NOTHING — re-importing the CSV cannot resurrect a contact.
  2. Selection requires ``status='queued'`` AND no existing ``outreach_sends``
     row for that contact (``NOT EXISTS``).
  3. ``outreach_sends.contact_id`` is UNIQUE and is claimed *before* SMTP is
     touched, so a crash mid-send cannot produce a duplicate (at-most-once).
  4. ``OUTREACH_ENABLED`` must be explicitly true, so an accidental run sends
     nothing at all.

The deliberate trade-off: on an *ambiguous* SMTP failure we keep the claim and
never retry. We would rather one recruiter never hear from us than have one
receive the same message twice.

Bounces and unsubscribes are handled out-of-band (WF-B-replies) which move a
contact off ``status='queued'``; this module only ever sends to queued rows, so
suppressed contacts are never re-contacted.

Usage:
    python send.py --dry-run          # personalize + print, no send, no DB writes
    python send.py --limit 5          # cap this run at 5 (still under warm-up)
    # real send additionally requires OUTREACH_ENABLED=true in .env

Plan: ../PRoject-Plans/Arch/20-COLD-EMAIL-OUTREACH.md §2/§4. Env: CONTRACT §3.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import smtplib
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any

from config import Settings, connect, get_settings
from personalize import load_profile, personalize

# Contacts on free-provider domains are lower-trust; send to corporate first.
# The NOT EXISTS clause is the outer guard of the send-once contract: a contact
# that already has ANY outreach_sends row (claimed or delivered) can never be
# selected again, regardless of its status column.
SELECT_QUEUED_SQL = """
SELECT c.id, c.email, c.company_name, c.domain, c.country_guess
FROM outreach_contacts c
WHERE c.status = 'queued'
  AND NOT EXISTS (SELECT 1 FROM outreach_sends s WHERE s.contact_id = c.id)
ORDER BY (c.domain = ANY($1::text[])) ASC, c.created_at ASC
LIMIT $2
"""

# CLAIM-BEFORE-SEND (at-most-once delivery).
# We insert the outreach_sends row with sent_at = NULL *before* touching SMTP.
# The UNIQUE constraint on contact_id makes this an atomic claim: if the row
# already exists the insert conflicts, RETURNING yields nothing, and we skip the
# contact. This is what guarantees a crash between "SMTP accepted the message"
# and "DB recorded it" can never produce a duplicate email -- the claim is
# already durable, so the next run will not re-select this contact.
CLAIM_SEND_SQL = """
INSERT INTO outreach_sends (contact_id, subject, body, message_id, sent_at)
VALUES ($1, $2, $3, $4, NULL)
ON CONFLICT (contact_id) DO NOTHING
RETURNING id
"""

# Stamp delivery once SMTP has accepted the message.
MARK_DELIVERED_SQL = "UPDATE outreach_sends SET sent_at = now() WHERE id = $1"

# Release a claim ONLY for failures that provably happened before the message
# was handed to the server (auth/connect/refused). Ambiguous failures keep the
# claim so we err toward never-sent rather than sent-twice.
RELEASE_CLAIM_SQL = "DELETE FROM outreach_sends WHERE id = $1 AND sent_at IS NULL"

MARK_SENT_SQL = "UPDATE outreach_contacts SET status = 'sent' WHERE id = $1"

# Errors that mean the message definitively never reached the server, so the
# contact can safely go back in the queue for a later attempt.
SAFE_TO_RETRY_ERRORS = (
    smtplib.SMTPAuthenticationError,
    smtplib.SMTPConnectError,
    smtplib.SMTPServerDisconnected,
    smtplib.SMTPHeloError,
    smtplib.SMTPRecipientsRefused,
    smtplib.SMTPSenderRefused,
    ConnectionError,
    TimeoutError,
    OSError,
)

# Kept in sync with clean_csv.FREE_PROVIDERS for the corporate-first ordering.
from clean_csv import FREE_PROVIDERS  # noqa: E402  (local module, safe import)


async def effective_daily_limit(conn: Any, settings: Settings) -> int:
    """Warm-up-aware daily cap.

    The cap ramps from ``OUTREACH_WARMUP_INITIAL`` by ``OUTREACH_WARMUP_DAILY_STEP``
    per day of sending history, never exceeding ``DAILY_EMAIL_THROTTLE``. We then
    subtract whatever was already sent in the last 24h so repeated runs in a day
    don't blow past the cap.
    """
    first_sent = await conn.fetchval("SELECT min(sent_at) FROM outreach_sends")
    if first_sent is None:
        days_active = 0
    else:
        days_active = max(days_since(first_sent), 0)
    warmup_cap = settings.outreach_warmup_initial + settings.outreach_warmup_daily_step * days_active
    cap = min(settings.daily_email_throttle, warmup_cap)

    sent_last_24h = await conn.fetchval(
        "SELECT count(*) FROM outreach_sends WHERE sent_at > now() - interval '24 hours'"
    )
    return max(cap - int(sent_last_24h or 0), 0)


def days_since(ts: Any) -> int:
    """Whole days between ``ts`` (a timezone-aware datetime) and now."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    return (now - ts).days


def build_message(
    settings: Settings,
    to_email: str,
    subject: str,
    body: str,
    cv_path: Path,
    attach: bool,
) -> EmailMessage:
    """Assemble a plain-text ``EmailMessage`` with the CV PDF attached."""
    msg = EmailMessage()
    msg["From"] = settings.mail_from
    msg["To"] = to_email
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.set_content(body)

    if attach and cv_path.is_file():
        msg.add_attachment(
            cv_path.read_bytes(),
            maintype="application",
            subtype="pdf",
            filename=cv_path.name,
        )
    return msg


def send_via_smtp(settings: Settings, msg: EmailMessage) -> None:
    """Send one message over SMTP with STARTTLS and auth (raises on failure)."""
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
        smtp.ehlo()
        smtp.starttls()
        smtp.ehlo()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(msg)


async def run(limit: int | None, dry_run: bool) -> None:
    """Main send loop: select -> personalize -> (send) -> log -> throttle."""
    settings = get_settings()
    profile = load_profile()  # fail fast if the true profile is missing
    cv_path = Path(settings.cv_path())

    if not dry_run and not cv_path.is_file():
        raise SystemExit(
            f"CV PDF not found at {cv_path}. Render it first (see README) or set "
            "OUTREACH_CV_PATH. Refusing to send without an attachment."
        )
    if not dry_run and not settings.smtp_host:
        raise SystemExit("SMTP_HOST is not set; refusing to send. Use --dry-run to preview.")

    # Explicit arm switch. This is a ONE-SHOT campaign to a list that is only
    # ever contacted once, so a real send must be deliberately armed -- an
    # accidental `python send.py` can never put mail on the wire.
    if not dry_run and not settings.outreach_enabled:
        raise SystemExit(
            "OUTREACH_ENABLED is not true — refusing to send.\n"
            "This campaign contacts each address exactly once. Set OUTREACH_ENABLED=true "
            "in .env only when you are ready to send for real, and unset it afterwards."
        )

    conn = await connect(settings)
    sent = 0
    try:
        cap = await effective_daily_limit(conn, settings)
        if limit is not None:
            cap = min(cap, limit)
        if cap <= 0:
            print("Daily warm-up/throttle cap reached — nothing to send right now.")
            return

        rows = await conn.fetch(SELECT_QUEUED_SQL, list(FREE_PROVIDERS), cap)
        if not rows:
            print("No queued contacts. Run clean_csv.py first, or all are sent.")
            return

        print(f"Selected {len(rows)} contact(s); cap={cap}; dry_run={dry_run}.")
        for row in rows:
            contact = dict(row)
            draft = personalize(contact, profile=profile, settings=settings)
            to_email = contact["email"]

            if dry_run:
                print("\n--- DRY RUN ---------------------------------------------")
                print(f"To      : {to_email}")
                print(f"Company : {contact.get('company_name')}  Sector: {draft['sector']}")
                print(f"Source  : {draft['source']}")
                print(f"Subject : {draft['subject']}")
                print(draft["body"])
                continue

            msg = build_message(
                settings, to_email, draft["subject"], draft["body"], cv_path, attach=True
            )

            # 1) CLAIM the contact durably BEFORE sending. If another run (or an
            #    earlier crashed run) already claimed it, claim_id is None and we
            #    skip -- this contact is never emailed a second time.
            claim_id = await conn.fetchval(
                CLAIM_SEND_SQL,
                contact["id"],
                draft["subject"],
                draft["body"],
                msg["Message-ID"],
            )
            if claim_id is None:
                print(f"[skip] {to_email} — already contacted (claim exists).")
                continue
            await conn.execute(MARK_SENT_SQL, contact["id"])

            # 2) Now send. The claim is already durable, so a crash here loses an
            #    email rather than duplicating one.
            try:
                send_via_smtp(settings, msg)
            except SAFE_TO_RETRY_ERRORS as exc:
                # Provably never left our side — safe to put back in the queue.
                await conn.execute(RELEASE_CLAIM_SQL, claim_id)
                await conn.execute(
                    "UPDATE outreach_contacts SET status = 'queued' WHERE id = $1", contact["id"]
                )
                print(f"[error] {to_email}: {exc!r} — claim released, back in queue.")
                continue
            except Exception as exc:  # noqa: BLE001 — ambiguous: keep claim, never retry
                print(
                    f"[error] {to_email}: {exc!r} — AMBIGUOUS delivery; claim kept so it "
                    "is never re-sent. Verify manually if needed."
                )
                continue

            # 3) Delivery confirmed — stamp it.
            await conn.execute(MARK_DELIVERED_SQL, claim_id)
            sent += 1
            print(f"[sent] {to_email}  ({sent}/{len(rows)})")

            if sent < len(rows):
                delay = random.uniform(settings.outreach_min_delay_sec, settings.outreach_max_delay_sec)
                time.sleep(delay)
        # Campaign progress: what is left, and whether we are finished for good.
        remaining = await conn.fetchval(
            """
            SELECT count(*) FROM outreach_contacts c
            WHERE c.status = 'queued'
              AND NOT EXISTS (SELECT 1 FROM outreach_sends s WHERE s.contact_id = c.id)
            """
        )
        contacted = await conn.fetchval("SELECT count(*) FROM outreach_sends")
    finally:
        await conn.close()

    if not dry_run:
        print(f"\nDone. Sent {sent} email(s) this run.")
        print(f"Contacted so far: {contacted}. Never-contacted remaining: {remaining}.")
        if not remaining:
            print(
                "\n*** CAMPAIGN COMPLETE — every contact has been emailed exactly once. ***\n"
                "Re-running this script is now a no-op: each address is permanently "
                "recorded in outreach_sends and can never be selected again.\n"
                "Set OUTREACH_ENABLED=false in .env to disarm."
            )


def main() -> None:
    """Entry point: ``python send.py [--limit N] [--dry-run]``."""
    parser = argparse.ArgumentParser(description="Send throttled Track B outreach.")
    parser.add_argument("--limit", type=int, default=None, help="Cap sends this run (under warm-up).")
    parser.add_argument("--dry-run", action="store_true", help="Personalize + print, don't send.")
    args = parser.parse_args()
    asyncio.run(run(limit=args.limit, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
