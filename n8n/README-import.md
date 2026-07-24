# n8n — Import & Setup

Thin scheduler + Telegram human-in-the-loop layer for the AI Recruitment Agent.
All real logic lives in `agent-core` (FastAPI); these workflows only **schedule**, **route**,
and **escalate to a human via Telegram**. They implement the orchestration model in
[`../../PRoject-Plans/Arch/03-N8N-WORKFLOWS.md`](../../PRoject-Plans/Arch/03-N8N-WORKFLOWS.md)
and the Telegram contract in [`../../PRoject-Plans/Arch/04-TELEGRAM-BOT.md`](../../PRoject-Plans/Arch/04-TELEGRAM-BOT.md).

> These two JSON files are **starter scaffolds** — importable and structurally valid, but meant
> to be opened and refined in the n8n UI (credential picks, exact response fields, quiet-hours,
> retry tuning). They are not a substitute for the full WF1–WF8 sub-workflow split described in
> the arch doc; WF0 here inlines the happy path (discovery → score → tailor → apply → approval)
> as direct HTTP calls to `agent-core` so you have a working end-to-end loop on day one.

## Workflows in this folder

| File | Workflow | Trigger | What it does |
|------|----------|---------|--------------|
| `workflows/WF0-orchestrator.json` | Orchestrator | Schedule, every **15 min** | `POST /discovery/run` → split `new_jobs` → loop each → `POST /jobs/:id/score` → **IF** `decision == apply` → `POST /jobs/:id/tailor` → `POST /jobs/:id/apply` → **IF** `needs_human` → Telegram **Send and Wait for Response** (approval) |
| `workflows/WF-B-outreach.json` | Cold-Email Outreach | Schedule, **weekdays 09:00** (`0 9 * * 1-5`) | Trigger the Track-B send runner → Telegram summary card |

All HTTP nodes target the compose service name `http://agent-core:8000` (see CONTRACT §2).
When running n8n **outside** the compose network, change these to your reachable host/port.

## 1. Import each workflow

1. Open n8n → top-right **⋯** menu (or the workflow list **＋**) → **Import from File…**.
2. Select `workflows/WF0-orchestrator.json`. Repeat for `workflows/WF-B-outreach.json`.
3. Each imports as an **inactive** draft. Do not activate yet — set credentials first (step 2).

## 2. Create credentials

### Telegram (required — used by every Telegram node)
1. In Telegram, talk to **@BotFather** → create a bot → copy the **bot token**.
2. Get your **chat id** (message the bot then read `getUpdates`, or ask **@userinfobot**).
3. In n8n → **Credentials → New → Telegram API** → paste the bot token → save
   (name it e.g. `Telegram account`).
4. Open each imported workflow, click every Telegram node, and select this credential from the
   dropdown. The JSON ships a placeholder id `REPLACE_TELEGRAM_CRED_ID`, so n8n will show the
   node as needing a credential until you pick yours.
5. Set env vars so the nodes address the right chat (the workflows read `{{ $env.TELEGRAM_CHAT_ID }}`):
   - `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` — same names as CONTRACT §3.

### HTTP Header Auth (optional)
The scaffolds call `agent-core` unauthenticated over the internal compose network. If you put
`agent-core` behind a token, create a **Header Auth** credential (e.g. header
`Authorization: Bearer <token>`) and set it on each **HTTP Request** node
(*Authentication → Generic → Header Auth*).

## 3. Make "Send and Wait for Response" work (WEBHOOK_URL)

The Telegram **Approval** node in WF0 **pauses** the execution until you tap ✅/❌ in the chat.
For the button tap to resume the paused run, n8n must expose a reachable webhook:

- Set **`WEBHOOK_URL`** (CONTRACT §3) to n8n's **public HTTPS base URL**
  (e.g. `https://n8n.yourhost.com`). Locally, tunnel it (`ngrok`, Cloudflare Tunnel) or run
  `n8n start --tunnel` for testing. `http://localhost:5678` only works if Telegram can reach it.
- In **queue mode** (main + Redis + workers), keep webhooks on the **main** instance and ensure
  it stays running while executions wait.
- Symptom of a wrong value: you get the Telegram card but tapping a button "does nothing" and the
  execution never resumes — fix `WEBHOOK_URL` / your reverse proxy first.

## 4. Env vars used by these workflows

All come from CONTRACT §3 (already in `.env.example`). n8n reads them from its own process env:

| Var | Used by | Purpose |
|-----|---------|---------|
| `TELEGRAM_CHAT_ID` | both workflows | destination chat for approvals / summaries |
| `TELEGRAM_BOT_TOKEN` | Telegram credential | bot auth (entered in the credential, not a node) |
| `WEBHOOK_URL` | WF0 approval, WF-B trigger | resume paused runs; base for the Track-B webhook |
| `DAILY_EMAIL_THROTTLE` | WF-B | daily outreach cap passed to the send runner |

The compose file (infra-builder) already passes these into the `n8n` container. If you run n8n
standalone, export them before `n8n start`.

## 5. Track-B runner note (WF-B)

`WF-B-outreach.json` calls `{{ $env.WEBHOOK_URL }}/webhook/track-b-run`, a placeholder endpoint that
should kick off `track-b-outreach/` (`clean_csv.py` → `personalize.py` → `send.py`, honest &
throttled per CONTRACT §6.6). Two ways to wire it, pick one in the UI:

- **HTTP webhook (default):** add a small n8n Webhook trigger workflow at path `track-b-run`, or a
  tiny Track-B HTTP entrypoint, that runs the send batch and returns `{queued, sent, bounced}`.
- **Execute Command:** replace the `Trigger Track-B Send` node with an **Execute Command** node
  running `python track-b-outreach/send.py --limit $DAILY_EMAIL_THROTTLE` (requires the scripts +
  Python available inside the n8n container).

The Telegram summary reads `queued` / `sent` / `bounced` from the response — adjust field names to
whatever your runner returns.

## 6. Activate & verify

1. Confirm `agent-core` is reachable from the n8n container: an HTTP Request node to
   `http://agent-core:8000/health` should return `{"status":"ok"}`.
2. Open **WF0**, click **Execute Workflow** once for a manual dry run; watch the item flow through
   discovery → score → the IF branches. With `DRY_RUN=true` (CONTRACT §3), `/jobs/:id/apply`
   returns `status="needs_human"` reason `dry_run_review`, so you should receive a Telegram
   approval card — tap **Approve** and confirm the run resumes.
3. When happy, toggle each workflow **Active**. WF0 then ticks every 15 min; WF-B every weekday 09:00.
4. (Recommended) In each workflow's **Settings → Error Workflow**, point at a global error handler
   (WF8 in the arch doc) so failures centralize to Telegram.

## Notes / cross-component TODOs

- **Idempotency** is enforced by `agent-core`/DB (`ON CONFLICT`, CONTRACT §6.2), so re-running a
  tick is safe — the loop may re-score/re-visit a job but writes are conflict-guarded.
- The scaffolds inline WF1–WF6 as HTTP calls. To match the arch doc's sub-workflow split, later
  extract Tailor/Apply/Recovery/Learning into their own workflows called via **Execute Sub-workflow**.
- **Recovery (WF5)** and **Learning (WF6)** are not wired here yet — `agent-core`'s `/jobs/:id/apply`
  is expected to invoke recovery internally; add a Telegram **Free Text** escalation branch for
  `human_reason in (unknown_question, legal)` when you build the answers loop.
