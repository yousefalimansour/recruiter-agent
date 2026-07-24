# Track B — Cold-Email Outreach

Turns the ~109-recruiter CSV (`sheet_20260720_171706_generated_by_Kimi_AI.csv`,
mostly Saudi/Gulf HR inboxes) into a personalized, throttled, honest email
campaign that attaches the tailored CV. This is the fast-win track and it shares
the same Postgres, Gemini and profile that Track A uses.

Full design + rationale: [`../../PRoject-Plans/Arch/20-COLD-EMAIL-OUTREACH.md`](../../PRoject-Plans/Arch/20-COLD-EMAIL-OUTREACH.md).
Env vars, tables and columns are defined in [`../CONTRACT.md`](../CONTRACT.md) §3/§4.

## Files

| File | Purpose |
|------|---------|
| `config.py` | Shared `Settings` (pydantic-settings, CONTRACT §3 env names) + asyncpg `connect()` helper. |
| `clean_csv.py` | Parse both CSV columns, dedupe, validate (syntax + MX), repair/flag malformed, derive company/domain/country, upsert `outreach_contacts`. |
| `personalize.py` | Gemini structured-output subject+body grounded only in `../resume/master_profile.json`; honest offline fallback. |
| `send.py` | Select queued contacts, personalize, attach CV, SMTP send (STARTTLS), log `outreach_sends`, mark `sent`; warm-up + throttle. |
| `requirements.txt` | asyncpg, google-genai, httpx, dnspython, email-validator, pydantic, pydantic-settings. |

## Run order

```bash
# 0. Install deps (Python 3.12)
pip install -r requirements.txt

# 0b. Ensure the DB schema exists (db-builder): psql < ../db/schema.sql
#     and set env vars (copy ../.env.example -> ../.env, fill secrets).

# 1. CLEAN + IMPORT the CSV into outreach_contacts
python clean_csv.py --csv ../../sheet_20260720_171706_generated_by_Kimi_AI.csv
#   -> prints total / valid(queued) / invalid / free-provider / inserted
#   Add --no-mx to skip the DNS check (offline / faster).

# 2. RENDER the CV to attach (produced by playwright-svc /render, or resume-builder)
#    Place/point the PDF at OUTREACH_CV_PATH (default: $DATA_DIR/resumes/backend_v1.pdf).

# 3. SEND (preview first!)
python send.py --dry-run          # personalize + print, no send, no DB writes
python send.py --limit 5          # real send, capped (still under warm-up)
python send.py                    # real send, up to the warm-up/throttle cap
```

`clean_csv.py` is idempotent (`ON CONFLICT (email) DO NOTHING`) so re-running it
is safe. `send.py` is idempotent per contact (`outreach_sends.contact_id` UNIQUE
+ status flip to `sent`) so a contact is never emailed twice by this script.

## Deliverability prerequisites (do these BEFORE the first real send)

Gulf corporate mail filters drop unauthenticated cold mail. On the sending
domain (ideally a subdomain like `jobs.yourdomain.com` to protect the primary):

- **SPF** — TXT record listing allowed senders, e.g. `v=spf1 include:<provider> -all`.
- **DKIM** — enable signing at the provider; publish the public key at
  `<selector>._domainkey`.
- **DMARC** — TXT at `_dmarc`, e.g. `v=DMARC1; p=quarantine; rua=mailto:you@domain`.
- **Warm-up** — start ~10–20/day and ramp. `send.py` enforces a warm-up cap
  (`OUTREACH_WARMUP_INITIAL` + `OUTREACH_WARMUP_DAILY_STEP` × days) on top of
  `DAILY_EMAIL_THROTTLE`, plus randomized inter-send delays.
- **Sender path** — Gmail removed basic-auth SMTP in 2023; use a provider that
  supports authenticated SMTP, or the Gmail OAuth2 node in n8n for volume.

## Honest expectations

- **Bounces are normal.** The list looks aggregated/older; several addresses are
  stale. One malformed row (`Humanresource@@sro.org.sa`) is auto-repaired; truly
  broken rows are stored `status='invalid'` and never sent.
- **Low response rate.** These are generic, cold `hr@ / jobs@ / careers@` inboxes,
  many Saudi/Gulf, several free-provider (`yahoo/hotmail/gmail`) — lower trust.
  Corporate domains are sent first; free-provider rows are lowest priority.
- **This is not a spam cannon.** One initial email per contact, personalized,
  throttled, suppressible. Bounces/unsubscribes are handled by the reply workflow
  (WF-B-replies) which moves the contact off `queued` so it's never re-contacted.
- **No fabrication.** Every email is grounded solely in `master_profile.json`; if
  Gemini is unavailable the deterministic fallback still only uses true facts.

## Relevant env vars (CONTRACT §3)

`GEMINI_API_KEY`, `GEMINI_MODEL`, `DATABASE_URL`, `SMTP_HOST`, `SMTP_PORT`,
`SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `DAILY_EMAIL_THROTTLE`,
`OUTREACH_CSV_PATH`, `DATA_DIR`. Track-B-local knobs (safe defaults):
`OUTREACH_CV_PATH`, `OUTREACH_WARMUP_INITIAL`, `OUTREACH_WARMUP_DAILY_STEP`,
`OUTREACH_MIN_DELAY_SEC`, `OUTREACH_MAX_DELAY_SEC`.
