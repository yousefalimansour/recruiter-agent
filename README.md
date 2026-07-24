# AI Recruitment Agent

An autonomous, 24/7 job-hunting system. It discovers roles from public ATS APIs,
scores them against your profile with Gemini, tailors an ATS-friendly resume and
cover letter, applies through the browser (deterministic-first, AI-fallback), and
escalates only the hard parts to you over Telegram. A parallel **Track B** runs a
throttled, personalized cold-email outreach campaign.

> **Full architecture & phase plans:** [`../PRoject-Plans/Arch/README.md`](../PRoject-Plans/Arch/README.md)
> **Build contract (single source of truth):** [`CONTRACT.md`](CONTRACT.md)

This is a **separate git repository** from the portfolio site. It does not import
from or depend on the portfolio, and it deploys independently (Docker → Render).
Keep it in its own repo so infra, secrets, and deploys stay isolated.

---

## Components

| Service          | Port | What it does                                                        |
|------------------|------|---------------------------------------------------------------------|
| `postgres`       | 5432 | Postgres 16 + pgvector — the brain / memory / audit store           |
| `agent-core`     | 8000 | FastAPI: discovery, scoring, tailoring, cover letters, apply, reports |
| `playwright-svc` | 8080 | Headful Chromium under Xvfb: browser apply + `page.pdf()` render     |
| `n8n`            | 5678 | Thin scheduler + Telegram human-in-the-loop; calls `agent-core`     |

All services expose `GET /health` → `{"status":"ok"}`.

---

## Run locally (Docker Compose)

Prereqs: Docker + Docker Compose, and ~4 GB free RAM (Chromium is hungry).

```bash
# 1. Configure environment
cp .env.example .env          # then fill in secrets (see "Adding keys" below)

# 2. Build and start the full stack
docker compose up --build
```

On first boot the Postgres container runs `db/schema.sql` then `db/seed.sql`
automatically (mounted into `/docker-entrypoint-initdb.d`). This happens **only
when the data volume is empty** — to re-init after schema changes:

```bash
docker compose down -v        # drops the pgdata volume, wipes the DB
docker compose up --build
```

Verify it's alive:

```bash
curl http://localhost:8000/health     # agent-core   -> {"status":"ok"}
curl http://localhost:8080/health     # playwright-svc-> {"status":"ok"}
# n8n UI:  http://localhost:5678  (basic auth from N8N_BASIC_AUTH_USER/PASSWORD)
```

Smoke test the pipeline in **dry-run** mode (default): trigger one discovery run,
then score/tailor a job — nothing is submitted to a real ATS while `DRY_RUN=true`.

Shared rendered artifacts (resumes, screenshots) live on the `data` volume mounted
at `/data` in both `agent-core` and `playwright-svc`.

---

## Deploy to Render

Deployment is defined as a Blueprint in [`render.yaml`](render.yaml).

1. **Connect the GitHub repo.** Push this repo to GitHub, then in Render choose
   **New → Blueprint** and point it at the repo. Render reads `render.yaml` and
   provisions the services.
2. **`agent-core`** deploys as a public **web service** on the **Starter** plan.
   Keep it on **Starter (always-on)** — free-tier web services spin down when idle,
   which would silently drop the scheduler's timed discovery/apply calls.
3. **`playwright-svc`** deploys as a **private service**. It runs headful Chromium,
   so it needs a **paid plan with >= 2 GB RAM** (the Blueprint uses `standard`);
   512 MB Starter is not enough and Chromium will crash.
4. **Postgres:** Render's bundled Postgres lacks pgvector, which this app requires.
   Use an **external managed Postgres with pgvector — [Neon](https://neon.tech)** is
   the reference — and set `DATABASE_URL` to its connection string. Run
   `db/schema.sql` and `db/seed.sql` against it once after provisioning.
5. **n8n** is **not** deployed by the Blueprint. Self-host it (see the compose file)
   or use n8n Cloud, and point its HTTP nodes at the `agent-core` public URL. Set
   `WEBHOOK_URL` to a public HTTPS URL so Telegram Send-and-Wait button taps can
   resume paused workflows.

**Track A vs Track B on Render:**
- **Track A** (autonomous apply) needs the browser → deploy `playwright-svc` on a
  paid ≥2 GB plan.
- **Track B** (cold-email outreach) needs **no browser** — it's pure Python/SMTP
  (`track-b-outreach/`). It can run from `agent-core` or a scheduled job alone,
  so you can ship Track B first without paying for browser RAM.

---

## Adding keys later (`.env`)

Secrets are never committed — only [`.env.example`](.env.example) is. Copy it to
`.env` (git-ignored) and fill values as you get them. The canonical variable names
are fixed in [`CONTRACT.md`](CONTRACT.md) §3; the essentials:

| Variable                         | Purpose                                          |
|----------------------------------|--------------------------------------------------|
| `GEMINI_API_KEY`                 | Google AI Studio key (scoring, tailoring, embeds)|
| `DATABASE_URL`                   | Postgres+pgvector DSN (local compose or Neon)    |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | Human-in-the-loop approvals & alerts    |
| `SMTP_HOST` / `SMTP_USER` / `SMTP_PASSWORD` / `MAIL_FROM` | Track B email sending    |
| `N8N_ENCRYPTION_KEY`             | Encrypts n8n stored credentials — **back it up** |
| `N8N_BASIC_AUTH_USER` / `..._PASSWORD` | n8n UI login                               |
| `DRY_RUN`                        | Keep `true` until you trust the apply flow       |

Locally, Compose reads `.env` automatically. On Render, set the `sync: false`
variables from `render.yaml` in the dashboard (they are intentionally not stored
in the Blueprint).

---

## Repository layout

See [`CONTRACT.md`](CONTRACT.md) §1 for the authoritative tree. Top level:

```
recruiter-agent/
├── docker-compose.yml   # local stack (this guide)
├── render.yaml          # Render Blueprint (deploy)
├── .env.example         # env template — copy to .env
├── db/                  # schema.sql + seed.sql
├── agent-core/          # FastAPI brain (:8000)
├── playwright-svc/      # browser apply + PDF render (:8080)
├── track-b-outreach/    # cold-email campaign (no browser)
├── resume/              # master profile + locked resume template
└── n8n/                 # orchestration workflows
```
# recruiter-agent
