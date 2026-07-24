# BUILD CONTRACT — single source of truth for all builders

> Every builder MUST follow this file exactly: same folder paths, same env var names, same
> table/column names, same HTTP request/response shapes, same shared schemas. If something is
> ambiguous, prefer what is written here. Do not invent alternative names.

Project root (all paths below are relative to this):
`c:/Users/morad/OneDrive/Desktop/portfolio/pleass-hire-me/recruiter-agent/`

This is a **separate project** from the portfolio (its own git repo, deployed to Render). It must not import from or touch the portfolio code.

---

## 0. Tech decisions (fixed)

- **Backend language: Python 3.12** for both services (`agent-core` and `playwright-svc`). One language, less sprawl.
- **Web framework: FastAPI** (async) + **uvicorn**.
- **DB access: `asyncpg`** (raw SQL, no heavy ORM) via a thin `db.py` pool helper.
- **LLM: Google Gemini** via the official `google-genai` Python SDK. Model from env `GEMINI_MODEL` (default `gemini-flash-latest` — a stable alias to the current flash model; `gemini-2.5-flash` is deprecated for new API keys). Always use **structured output** (`response_mime_type=application/json` + a `response_schema`) for anything parsed.
- **Browser: Playwright for Python** (`playwright`), Chromium, headful under Xvfb in Docker.
- **PDF render: Playwright `page.pdf()`** from an HTML template.
- **Orchestration: n8n** is a thin scheduler + Telegram human-in-the-loop layer that calls `agent-core` HTTP endpoints. All real logic lives in `agent-core`. `agent-core` calls `playwright-svc`.
- **Config: pydantic-settings** (`Settings` class reads env). No secrets in code. `.env` is git-ignored; only `.env.example` is committed.
- All services expose `GET /health` → `{"status":"ok"}`.

---

## 1. Repository layout (authoritative)

```
recruiter-agent/
├── README.md                     # top-level run guide (infra-builder)
├── CONTRACT.md                   # this file (already exists)
├── .gitignore                    # (infra-builder) — MUST ignore .env, *.pdf, sessions/, __pycache__, data/private
├── .env.example                  # (infra-builder) — every var from §3, placeholder values only
├── docker-compose.yml            # (infra-builder) — postgres, agent-core, playwright-svc, n8n
├── render.yaml                   # (infra-builder) — Render Blueprint
├── db/
│   ├── schema.sql                # (db-builder) — full DDL from §4
│   ├── seed.sql                  # (db-builder) — user_preferences row + a few sample companies
│   └── README.md                 # (db-builder)
├── agent-core/
│   ├── Dockerfile                # (core-foundation)
│   ├── requirements.txt          # (core-foundation)
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py               # (core-foundation) FastAPI app, includes all routers, /health
│   │   ├── config.py             # (core-foundation) Settings via pydantic-settings
│   │   ├── db.py                 # (core-foundation) asyncpg pool: fetch/fetchrow/execute helpers
│   │   ├── gemini.py             # (core-foundation) generate_json(schema, prompt, system) + embed(text)
│   │   ├── telegram.py           # (core-foundation) send_message(text), send_approval(text, ...) helpers
│   │   ├── schemas.py            # (core-foundation) all pydantic models from §5
│   │   ├── discovery.py          # (core-logic) ATS/board pulls + normalize + dedup + upsert
│   │   ├── scoring.py            # (core-logic) Gemini match scoring + decision
│   │   ├── tailoring.py          # (core-logic) resume tailoring + validation gate + call /render
│   │   ├── coverletter.py        # (core-logic) cover letter generation
│   │   ├── learning.py           # (core-logic) embed question, nearest-neighbor answer, store answer
│   │   ├── apply.py              # (core-logic) orchestrate playwright-svc /apply + recovery
│   │   └── routers/
│   │       ├── __init__.py
│   │       ├── discovery.py      # (core-logic) POST /discovery/run
│   │       ├── jobs.py           # (core-logic) POST /jobs/{id}/score|tailor|coverletter|apply
│   │       ├── answers.py        # (core-logic) POST /answers/resolve|learn
│   │       └── reports.py        # (core-logic) GET /report/daily
│   └── tests/                    # (core-logic) pytest: schema validation, dedup key, scoring prompt shape
├── playwright-svc/
│   ├── Dockerfile                # (playwright-builder) FROM mcr.microsoft.com/playwright/python
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py               # FastAPI: /health, /apply, /render, /session/refresh, /convert, /compress
│   │   ├── config.py
│   │   ├── browser.py            # persistent context, storageState per ATS, headful+xvfb
│   │   ├── render.py             # HTML(resume template) -> PDF via page.pdf()
│   │   ├── blockers.py           # detect captcha/otp/assessment/signature in DOM -> needs_human
│   │   ├── playbooks/
│   │   │   ├── __init__.py       # registry: pick playbook by ats_type
│   │   │   ├── greenhouse.py
│   │   │   ├── lever.py
│   │   │   ├── ashby.py
│   │   │   └── ai_fallback.py    # stub: LLM-driven fill for unknown ATS (documented TODO)
│   │   └── sessions/             # storageState json files (gitignored, created at runtime)
│   └── README.md
├── track-b-outreach/
│   ├── clean_csv.py              # (track-b) parse the recruiter CSV, fix/flag invalids, upsert outreach_contacts
│   ├── personalize.py            # (track-b) Gemini per-company subject+body (honest, short)
│   ├── send.py                   # (track-b) throttled send via SMTP/Gmail, log outreach_sends
│   ├── requirements.txt
│   └── README.md                 # (track-b) incl. SPF/DKIM/DMARC + warm-up notes, references ../../PRoject-Plans/Arch/20-...
├── resume/
│   ├── master_profile.json       # (resume-builder) structured profile TEMPLATE (placeholders, TRUE-fields only)
│   ├── template.html             # (resume-builder) single-column ATS-friendly, Jinja2-style {{ }} placeholders
│   └── template.css              # (resume-builder) fonts/colors/layout (the "locked design")
└── n8n/
    ├── workflows/
    │   ├── WF0-orchestrator.json # (n8n-builder) schedule -> call agent-core endpoints
    │   └── WF-B-outreach.json    # (n8n-builder) schedule -> run track-b send (or call a webhook)
    └── README-import.md          # (n8n-builder) how to import + set credentials
```

---

## 2. Inter-service API contracts (authoritative)

### agent-core (base `http://agent-core:8000`)
| Method | Path | Request JSON | Response JSON |
|--------|------|--------------|---------------|
| GET | `/health` | — | `{"status":"ok"}` |
| POST | `/discovery/run` | `{"sources":["greenhouse","lever","ashby","remoteok"],"limit":200}` | `{"new_jobs":["<uuid>"],"counts":{"fetched":N,"new":N,"duplicates":N}}` |
| POST | `/jobs/{job_id}/score` | — | `JobScore` (see §5) |
| POST | `/jobs/{job_id}/tailor` | — | `{"resume_version_id":"<uuid>","pdf_path":"...","ats_score_est":NN}` |
| POST | `/jobs/{job_id}/coverletter` | — | `{"cover_letter_id":"<uuid>"}` |
| POST | `/jobs/{job_id}/apply` | `{"dry_run":true}` | `ApplyResult` (see §5) |
| POST | `/answers/resolve` | `AnswerQuery` | `AnswerResult` |
| POST | `/answers/learn` | `{"question":"...","field_type":"text","answer":"...","company_id":null}` | `{"stored":true,"question_id":"<uuid>"}` |
| GET | `/report/daily` | — | `DailyReport` |

### playwright-svc (base `http://playwright-svc:8080`)
| Method | Path | Request JSON | Response JSON |
|--------|------|--------------|---------------|
| GET | `/health` | — | `{"status":"ok"}` |
| POST | `/apply` | `ApplyRequest` (see §5) | `ApplyResult` |
| POST | `/render` | `{"profile":{...master_profile...},"label":"backend_v1"}` | `{"pdf_path":"/data/resumes/<label>.pdf"}` |
| POST | `/session/refresh` | `{"ats_type":"greenhouse"}` | `{"ok":true}` |
| POST | `/convert` | `{"path":"...","target":"docx"}` | `{"path":"..."}` |
| POST | `/compress` | `{"path":"...","max_kb":2000}` | `{"path":"..."}` |

- `agent-core` reads `PLAYWRIGHT_SVC_URL` from env to reach playwright-svc.
- Shared artifacts (rendered PDFs) live under a shared `/data` volume mounted in both services (see compose).

---

## 3. Environment variables (CANONICAL — use these exact names everywhere)

```
# --- LLM ---
GEMINI_API_KEY=                       # placeholder in .env.example
GEMINI_MODEL=gemini-2.5-flash
GEMINI_EMBED_MODEL=text-embedding-004

# --- Database ---
DATABASE_URL=postgresql://recruiter:recruiter@postgres:5432/recruiter

# --- Telegram ---
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=

# --- Services ---
AGENT_CORE_URL=http://agent-core:8000
PLAYWRIGHT_SVC_URL=http://playwright-svc:8080
DATA_DIR=/data                        # shared volume for resumes/screenshots

# --- Apply behavior ---
DRY_RUN=true                          # fill-but-don't-submit until trusted
DAILY_APPLICATION_CAP=50
SCORE_APPLY_THRESHOLD=80
SCORE_REVIEW_THRESHOLD=65

# --- Track B email ---
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
MAIL_FROM=
DAILY_EMAIL_THROTTLE=15
OUTREACH_CSV_PATH=../sheet_20260720_171706_generated_by_Kimi_AI.csv

# --- n8n (compose only) ---
N8N_ENCRYPTION_KEY=
N8N_BASIC_AUTH_USER=admin
N8N_BASIC_AUTH_PASSWORD=changeme
WEBHOOK_URL=http://localhost:5678
```

`.env.example` must contain **every** key above with safe placeholder values (empty for secrets). Real `.env` is git-ignored.

---

## 4. Database schema (DDL — db-builder emits this verbatim into `db/schema.sql`)

Extensions first, then tables. Use these EXACT table/column names (other builders reference them).

```sql
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "vector";

CREATE TABLE companies (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name TEXT NOT NULL, domain TEXT UNIQUE, ats_type TEXT, ats_slug TEXT,
  careers_url TEXT, hq_country TEXT, metadata JSONB DEFAULT '{}', created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE jobs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID REFERENCES companies(id),
  source TEXT NOT NULL, external_id TEXT, dedup_key TEXT NOT NULL UNIQUE,
  url TEXT, title TEXT NOT NULL, location TEXT, remote BOOLEAN, country TEXT, seniority TEXT,
  salary_min NUMERIC, salary_max NUMERIC, salary_currency TEXT,
  description TEXT, tech_stack TEXT[], posted_at TIMESTAMPTZ, discovered_at TIMESTAMPTZ DEFAULT now(),
  status TEXT NOT NULL DEFAULT 'discovered', match_score INT, priority_rank INT
);
CREATE INDEX ON jobs (status);
CREATE INDEX ON jobs (priority_rank DESC);

CREATE TABLE resume_versions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID REFERENCES jobs(id), label TEXT, profile_json JSONB NOT NULL,
  keywords_used TEXT[], pdf_path TEXT, ats_score_est INT, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE cover_letters (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID REFERENCES jobs(id), body TEXT NOT NULL, model TEXT, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE applications (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID REFERENCES jobs(id) UNIQUE,
  resume_version_id UUID REFERENCES resume_versions(id),
  cover_letter_id UUID REFERENCES cover_letters(id),
  ats_type TEXT, status TEXT NOT NULL DEFAULT 'pending',
  needs_human BOOLEAN DEFAULT false, human_reason TEXT, attempt_count INT DEFAULT 0,
  submitted_at TIMESTAMPTZ, confirmation_ref TEXT, screenshot_path TEXT, error TEXT,
  created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE ai_decisions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID REFERENCES jobs(id), stage TEXT, decision TEXT, score INT, reasons JSONB,
  model TEXT, prompt_hash TEXT, tokens_in INT, tokens_out INT, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE recovery_logs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  application_id UUID REFERENCES applications(id), problem TEXT, action_taken TEXT,
  outcome TEXT, detail JSONB, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE questions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  raw_text TEXT NOT NULL, normalized TEXT, embedding VECTOR(768),
  field_type TEXT, created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX ON questions USING ivfflat (embedding vector_cosine_ops);

CREATE TABLE answers (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  question_id UUID REFERENCES questions(id), answer_value TEXT NOT NULL,
  source TEXT, company_id UUID REFERENCES companies(id), confidence NUMERIC,
  times_used INT DEFAULT 0, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE user_preferences ( id INT PRIMARY KEY DEFAULT 1, prefs JSONB NOT NULL, updated_at TIMESTAMPTZ DEFAULT now() );

CREATE TABLE outreach_contacts (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  email TEXT UNIQUE NOT NULL, email_valid BOOLEAN, company_name TEXT, domain TEXT,
  country_guess TEXT, source_row INT, status TEXT DEFAULT 'new', created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE outreach_sends (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  contact_id UUID REFERENCES outreach_contacts(id) UNIQUE,
  subject TEXT, body TEXT, message_id TEXT, sent_at TIMESTAMPTZ, opened_at TIMESTAMPTZ,
  replied_at TIMESTAMPTZ, bounced BOOLEAN DEFAULT false
);
```

`seed.sql` inserts the single `user_preferences` row using the JSON from `../PRoject-Plans/Arch/00-OVERVIEW.md` / `knowlage.md`:
```
country=Egypt, preferred_locations=[USA,Europe,Canada,UAE,Saudi Arabia], visa_sponsorship=true,
authorized_US=false, authorized_EU=false, authorized_UK=false, relocate=true,
employment_type=Full-time, minimum_salary="3500 USD",
preferred_roles=[Backend Engineer, Software Engineer, Python Developer]
```

---

## 5. Shared pydantic schemas (`agent-core/app/schemas.py` — reference names elsewhere)

```python
# Scoring
class ScoreDimensions(BaseModel):
    skills_overlap: int; seniority_fit: int; location_visa_fit: int; remote_fit: int; recency: int
class JobScore(BaseModel):
    job_id: str
    match_score: int                      # 0..100
    dimensions: ScoreDimensions
    required_skills: list[str]; missing_skills: list[str]
    salary_meets_minimum: bool | None = None
    red_flags: list[str] = []
    decision: Literal["apply","human_review","reject"]
    reasons: list[str] = []

# Tailoring output MUST match the master_profile schema (see resume/master_profile.json)

# Apply
class ApplyRequest(BaseModel):
    ats_type: str; url: str
    resume_path: str; cover_letter_path: str | None = None
    profile: dict; answers: dict = {}; dry_run: bool = True
class ApplyResult(BaseModel):
    status: Literal["submitted","needs_human","failed","skipped"]
    needs_human: bool = False
    human_reason: str | None = None       # otp|captcha|assessment|signature|unknown_question|...
    confirmation_ref: str | None = None
    screenshot_path: str | None = None
    error: str | None = None

# Answering / learning
class AnswerQuery(BaseModel):
    question: str; field_type: str = "text"; company_id: str | None = None
class AnswerResult(BaseModel):
    answer: str | None; source: Literal["stored","preferences","profile","generated","none"]
    confidence: float; needs_human: bool

class DailyReport(BaseModel):
    jobs_found: int; qualified: int; applied: int; need_manual_review: int; rejected: int
    top_blockers: list[str] = []
```

Gemini structured-output schemas must mirror these (JSON Schema). `scoring.py` uses a schema equal to `JobScore` minus `job_id`.

---

## 6. Hard rules (enforced by code, not just prompts)

1. **Never fabricate.** `tailoring.py` has a validation gate: `set(tailored.skills) ⊆ set(master.skills)`, employers/titles/dates unchanged, `design` block byte-identical. On violation → retry once stricter, else raise.
2. **Idempotent.** All inserts use `ON CONFLICT` on the unique keys (`jobs.dedup_key`, `applications.job_id`, `outreach_contacts.email`, `outreach_sends.contact_id`).
3. **Escalate, don't guess.** `answers.resolve` returns `needs_human=true` for legal/unknown/low-confidence; apply returns `needs_human` for otp/captcha/assessment/signature.
4. **Dry-run default.** `DRY_RUN=true` → fill + screenshot, do NOT click final submit; return `needs_human=false, status="needs_human"` with reason `dry_run_review` so n8n can send a Telegram approval. Real submit only when `dry_run=false`.
5. **No secrets committed.** Only `.env.example`. `.gitignore` covers `.env`, `sessions/`, `*.pdf`, `/data`, `__pycache__`, private data.
6. **Honest & throttled outreach** (Track B): personalized, one initial email per contact, suppress bounces/unsub, warm-up throttle via `DAILY_EMAIL_THROTTLE`.

---

## 7. Quality bar

- Every Python module imports cleanly (no undefined names); `python -m py_compile` clean.
- FastAPI apps boot with a stubbed DB (lazy pool) — importing `main.py` must not require a live DB.
- Where an external call can't be tested without keys, provide a clear function + a TODO + a unit test that mocks it.
- Each builder writes a short module-level docstring pointing to the relevant `../PRoject-Plans/Arch/*.md` plan.
- Code reads like production: type hints, docstrings, small functions, no dead code.
