# playwright-svc

Browser-apply + résumé-render microservice for the AI Recruitment Agent.
Implements the **playwright-svc** rows of [`../CONTRACT.md`](../CONTRACT.md) §2 and the
design in [`../../PRoject-Plans/Arch/12-PHASE-3-browser-apply.md`](../../PRoject-Plans/Arch/12-PHASE-3-browser-apply.md)
and [`13-PHASE-4-recovery.md`](../../PRoject-Plans/Arch/13-PHASE-4-recovery.md).

It is a **standalone** service (its own container). `agent-core` calls it over HTTP
via `PLAYWRIGHT_SVC_URL`; the two only share the `/data` volume and the JSON API
shapes in the CONTRACT. This service never imports `agent-core`.

## Endpoints (CONTRACT §2)

| Method | Path | Request | Response |
|--------|------|---------|----------|
| GET  | `/health`          | — | `{"status":"ok"}` |
| POST | `/apply`           | `ApplyRequest` | `ApplyResult` |
| POST | `/render`          | `{"profile":{…}, "label":"backend_v1"}` | `{"pdf_path":"/data/resumes/backend_v1.pdf"}` |
| POST | `/session/refresh` | `{"ats_type":"greenhouse"}` | `{"ok":true}` |
| POST | `/convert`         | `{"path":"…", "target":"docx"}` | `{"path":"…"}` |
| POST | `/compress`        | `{"path":"…", "max_kb":2000}` | `{"path":"…"}` |

`ApplyRequest` / `ApplyResult` are byte-compatible with `agent-core/app/schemas.py`
(CONTRACT §5); the local copy lives in [`app/schemas.py`](app/schemas.py).

## How `/apply` works (Phase 3 §4)

```
detect ats_type → get_playbook()      # greenhouse | lever | ashby | ai_fallback
  → open per-ATS session (storageState)
  → navigate + INITIAL blocker check   # captcha/otp wall on load → needs_human
  → playbook.apply(): fill identity + links, upload résumé/cover letter,
                      place pre-resolved screening answers
  → finalize():
        tick routine consent boxes
        blocker recheck                 # captcha/otp/assessment/video/signature → needs_human
        required-field gate             # anything mandatory still empty → unknown_question
        if dry_run → screenshot + status="needs_human", reason="dry_run_review", STOP
        else submit → parse confirmation → status="submitted"
  → ALWAYS screenshot the terminal state → /data/screenshots
```

- **Deterministic-first:** hand-written playbooks cover Greenhouse/Lever/Ashby (the ~80%).
- **AI fallback** ([`app/playbooks/ai_fallback.py`](app/playbooks/ai_fallback.py)) is a documented
  stub for the long-tail (Workday, custom pages) — it fails **safe** (`needs_human`,
  reason `unsupported_ats`) until the Gemini-driven loop is wired.

## Dry-run default (CONTRACT §6 rule 4)

`ApplyRequest.dry_run` defaults to **`true`**. In dry-run the service fills everything
and screenshots the completed form but **does not click submit**, returning:

```json
{ "status": "needs_human", "needs_human": false, "human_reason": "dry_run_review",
  "screenshot_path": "/data/screenshots/…png" }
```

so n8n can send a one-tap Telegram approval. Real submission happens **only** when the
caller passes `dry_run=false`.

## Anti-bot honesty note (Phase 3 §3)

Stealth is **necessary but not sufficient**. We use headful Chromium under Xvfb, a
realistic UA/viewport/timezone, and human-paced typing/scrolling/delays — this matters
more than any single stealth patch. But modern anti-bot (Cloudflare/DataDome/PerimeterX)
fingerprints dozens of signals, and Playwright's Chromium JA3 TLS fingerprint doesn't
match real Chrome, which alone can trip blocks before any JS runs.

Therefore we **prefer ATS with simple public forms** (Greenhouse/Lever/Ashby, where
anti-bot is light or absent) and, crucially, **never solve CAPTCHAs/OTPs/assessments** —
we **detect and escalate** them to the human by design ([`app/blockers.py`](app/blockers.py)).
For genuinely hard sites, route through a managed stealth browser (Browserbase/Browserless)
or hand to the human. Residential proxies only if IP reputation becomes a problem.

## Running

### Docker (production — headful under Xvfb)

```bash
docker build -t playwright-svc .
docker run --rm -p 8080:8080 \
  -e DATA_DIR=/data \
  -e RESUME_TEMPLATE_DIR=/app/resume \
  -v "$PWD/../resume:/app/resume:ro" \      # locked résumé template (resume-builder)
  -v recruiter_data:/data \                 # shared with agent-core
  playwright-svc
```

Normally you run it via the top-level `docker-compose.yml` (infra-builder), which wires
the shared `/data` volume, mounts `resume/`, and sets env from `.env`.

Set `HEADLESS=true` to run Chromium headless without Xvfb (CI/local debugging).

### Local (dev)

```bash
pip install -r requirements.txt
python -m playwright install chromium
HEADLESS=true DATA_DIR=./data uvicorn app.main:app --reload --port 8080
```

On a Linux host you can run headful under a virtual display:
`xvfb-run -a uvicorn app.main:app --port 8080`.

## Configuration (env — CONTRACT §3 + service-local)

| Var | Default | Meaning |
|-----|---------|---------|
| `DATA_DIR` | `/data` | Shared volume for `resumes/` + `screenshots/`. |
| `HEADLESS` | `false` | `true` → headless Chromium (no Xvfb). |
| `RESUME_TEMPLATE_DIR` | `<repo>/resume` (host) / `/app/resume` (image) | Where `template.html` + `template.css` live. |
| `NAV_TIMEOUT_MS` | `45000` | Navigation/selector timeout. |
| `PORT` | `8080` | Uvicorn port. |
| `MIN/MAX_ACTION_DELAY_MS`, `MIN/MAX_KEYSTROKE_DELAY_MS` | see [`app/config.py`](app/config.py) | Human-pacing knobs. |

## Artifacts & git hygiene (CONTRACT §6 rule 5)

- `app/sessions/` — per-ATS `storageState` JSON (cookies/localStorage). **Gitignored**;
  created at runtime. Treat as secret.
- `/data` (`resumes/`, `screenshots/`) — rendered PDFs and proof-of-submission screenshots.
  Lives on the shared volume; **not** committed.

## Cross-component dependencies

- **`resume/template.html` + `resume/template.css`** (resume-builder) must exist and be
  reachable at `RESUME_TEMPLATE_DIR` for `/render`; until then `/render` returns HTTP 503.
- **`/convert` to DOCX** requires LibreOffice (`soffice`) in the image — **not** installed
  by default (keeps the image lean). Add `apt-get install -y libreoffice` to the Dockerfile
  if DOCX conversion becomes common (Phase 4 §2).
- **`/compress`** uses `pikepdf`; if Ghostscript (`gs`) is present it is used as a second
  pass for image-heavy PDFs. Text-only résumés rarely need it.
```
