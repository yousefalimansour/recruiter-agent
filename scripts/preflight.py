"""Preflight: prove every external dependency actually works.

Run this whenever you change credentials or before a deploy. It checks each
service end to end and prints a PASS/FAIL table. Secrets are never printed --
only whether they are present and whether the service accepted them.

    python scripts/preflight.py              # all checks, sends nothing
    python scripts/preflight.py --telegram-ping   # also send a real Telegram message

Checks:
  1. .env loaded and required variables present
  2. Postgres (Neon) reachable, schema present, pgvector installed
  3. Gemini API key valid and returning structured JSON
  4. Telegram bot token valid; chat id resolvable; optional live ping
  5. SMTP credentials accepted by Gmail (login only -- no mail is sent)
  6. master_profile.json loads with real data (no leftover placeholders)
  7. user_preferences row present and targeting the right seniority
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import smtplib
import ssl
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))
    return ok


def load_env() -> dict[str, str]:
    """Parse .env into a dict (no external dependency)."""
    path = ROOT / ".env"
    if not path.is_file():
        print(f"FATAL: {path} not found. Copy .env.example to .env and fill it in.")
        sys.exit(1)
    env: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        env[k.strip()] = v.strip()
    return env


# --------------------------------------------------------------------------- #
def check_env(env: dict[str, str]) -> None:
    print("\n[1] Environment")
    required = ["DATABASE_URL", "GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN"]
    optional = ["TELEGRAM_CHAT_ID", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM"]
    for k in required:
        record(f"{k} present", bool(env.get(k)), "" if env.get(k) else "missing (required)")
    for k in optional:
        v = env.get(k)
        record(f"{k} present", bool(v), "" if v else "empty (needed for that feature)")

    mail_from = env.get("MAIL_FROM", "")
    user = env.get("SMTP_USER", "")
    if mail_from and user:
        record(
            "MAIL_FROM matches SMTP_USER",
            user.lower() in mail_from.lower(),
            "" if user.lower() in mail_from.lower() else f"Gmail will reject: {mail_from!r}",
        )


def check_db(env: dict[str, str]) -> None:
    print("\n[2] Database (Neon + pgvector)")
    try:
        import asyncio

        import asyncpg
    except ImportError:
        record("asyncpg importable", False, "pip install asyncpg")
        return

    dsn = re.sub(r"[?&]channel_binding=[^&]*", "", env.get("DATABASE_URL", ""))

    async def go():
        conn = await asyncio.wait_for(asyncpg.connect(dsn), timeout=45)
        try:
            record("connection", True, (await conn.fetchval("SELECT version()"))[:40])
            tables = await conn.fetchval(
                "SELECT count(*) FROM pg_tables WHERE schemaname='public'"
            )
            record("schema deployed", tables >= 12, f"{tables} tables")
            vec = await conn.fetchval(
                "SELECT count(*) FROM pg_extension WHERE extname='vector'"
            )
            record("pgvector installed", bool(vec))
            jobs = await conn.fetchval("SELECT count(*) FROM jobs")
            apps = await conn.fetchval("SELECT count(*) FROM applications")
            sends = await conn.fetchval("SELECT count(*) FROM outreach_sends")
            record(
                "pipeline tables readable",
                True,
                f"jobs={jobs} applications={apps} outreach_sends={sends}",
            )
        finally:
            await conn.close()

    try:
        asyncio.run(go())
    except Exception as exc:  # noqa: BLE001
        record("connection", False, f"{type(exc).__name__}: {str(exc)[:120]}")


def check_gemini(env: dict[str, str]) -> None:
    print("\n[3] Gemini")
    key = env.get("GEMINI_API_KEY", "")
    model = env.get("GEMINI_MODEL", "gemini-flash-latest")
    if not key:
        record("api key", False, "GEMINI_API_KEY empty")
        return
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={key}"
    )
    payload = {
        "contents": [{"parts": [{"text": "Return JSON {\"ok\": true} and nothing else."}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read())
        text = body["candidates"][0]["content"]["parts"][0]["text"]
        json.loads(text)  # must be valid JSON
        record(f"model {model} responds", True, "structured JSON OK")
    except Exception as exc:  # noqa: BLE001
        detail = str(exc)[:160]
        record(f"model {model} responds", False, detail)


def check_telegram(env: dict[str, str], ping: bool) -> None:
    print("\n[4] Telegram")
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        record("bot token", False, "TELEGRAM_BOT_TOKEN empty")
        return

    def api(method: str, params: str = "") -> dict:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/{method}{params}", timeout=30
        ) as r:
            return json.loads(r.read())

    try:
        me = api("getMe")["result"]
        record("bot token valid", True, f"@{me['username']}")
    except Exception as exc:  # noqa: BLE001
        record("bot token valid", False, str(exc)[:120])
        return

    chat_id = env.get("TELEGRAM_CHAT_ID", "")
    if not chat_id:
        try:
            updates = api("getUpdates")["result"]
        except Exception:  # noqa: BLE001
            updates = []
        if updates:
            found = updates[-1]["message"]["chat"]["id"]
            record("chat id", False, f"not in .env, but discovered {found} — add it")
        else:
            record(
                "chat id",
                False,
                "empty; open Telegram, send the bot any message, then re-run",
            )
        return

    record("chat id set", True, chat_id)
    if ping:
        try:
            api("sendMessage", f"?chat_id={chat_id}&text=Preflight+OK+%E2%80%94+agent+can+reach+you")
            record("live message delivered", True, "check your Telegram")
        except Exception as exc:  # noqa: BLE001
            record("live message delivered", False, str(exc)[:120])


def check_smtp(env: dict[str, str]) -> None:
    print("\n[5] SMTP (login only — no mail sent)")
    host, user = env.get("SMTP_HOST", ""), env.get("SMTP_USER", "")
    pw, port = env.get("SMTP_PASSWORD", ""), int(env.get("SMTP_PORT", "587") or 587)
    if not (host and user and pw):
        record("credentials present", False, "SMTP_HOST/USER/PASSWORD incomplete")
        return
    try:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.ehlo()
            s.starttls(context=ssl.create_default_context())
            s.ehlo()
            s.login(user, pw.replace(" ", ""))  # Google shows the app password spaced
        record("Gmail accepted app password", True, user)
    except smtplib.SMTPAuthenticationError as exc:
        record(
            "Gmail accepted app password",
            False,
            f"auth rejected ({exc.smtp_code}) — regenerate the App Password",
        )
    except Exception as exc:  # noqa: BLE001
        record("Gmail accepted app password", False, f"{type(exc).__name__}: {str(exc)[:100]}")


def check_profile() -> None:
    print("\n[6] Candidate profile")
    sys.path.insert(0, str(ROOT / "track-b-outreach"))
    try:
        import personalize as p
    except Exception as exc:  # noqa: BLE001
        record("personalize importable", False, str(exc)[:120])
        return
    try:
        profile = p.load_profile()
        facts = p._profile_facts(profile)
    except Exception as exc:  # noqa: BLE001
        record("master_profile.json loads", False, str(exc)[:120])
        return

    record("master_profile.json loads", True, f"{len(profile.get('projects', []))} projects")
    blob = json.dumps(profile)
    record(
        "no template placeholders left",
        "<<" not in blob,
        "" if "<<" not in blob else "still contains '<< ... >>' placeholders",
    )
    for field in ("name", "email", "portfolio", "github"):
        record(f"resolves {field}", bool(facts.get(field)), str(facts.get(field) or "")[:48])


def check_preferences(env: dict[str, str]) -> None:
    print("\n[7] Targeting preferences")
    try:
        import asyncio

        import asyncpg
    except ImportError:
        return
    dsn = re.sub(r"[?&]channel_binding=[^&]*", "", env.get("DATABASE_URL", ""))

    async def go():
        conn = await asyncio.wait_for(asyncpg.connect(dsn), timeout=45)
        try:
            raw = await conn.fetchval("SELECT prefs FROM user_preferences WHERE id = 1")
        finally:
            await conn.close()
        if not raw:
            record("user_preferences row", False, "missing — run db/seed.sql")
            return
        prefs = json.loads(raw) if isinstance(raw, str) else raw
        record("user_preferences row", True, prefs.get("candidate_name", "?"))
        exp = prefs.get("experience") or {}
        record(
            "entry-level targeting",
            exp.get("max_required_years_accepted") is not None,
            f"max {exp.get('max_required_years_accepted')} yrs required, "
            f"{exp.get('professional_years')} yr professional",
        )
        record("hard rules loaded", bool(prefs.get("hard_rules")), f"{len(prefs.get('hard_rules', []))} rules")

    try:
        asyncio.run(go())
    except Exception as exc:  # noqa: BLE001
        record("user_preferences row", False, str(exc)[:120])


def main() -> None:
    ap = argparse.ArgumentParser(description="Verify every external dependency works.")
    ap.add_argument(
        "--telegram-ping", action="store_true", help="send a real Telegram test message"
    )
    args = ap.parse_args()

    print("=" * 66)
    print("recruiter-agent preflight")
    print("=" * 66)

    env = load_env()
    check_env(env)
    check_db(env)
    check_gemini(env)
    check_telegram(env, args.telegram_ping)
    check_smtp(env)
    check_profile()
    check_preferences(env)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [n for n, ok, _ in RESULTS if not ok]
    print("\n" + "=" * 66)
    print(f"{passed}/{len(RESULTS)} checks passed")
    if failed:
        print("\nStill to fix:")
        for name in failed:
            print(f"  - {name}")
        sys.exit(1)
    print("\nAll green — the project is wired correctly.")


if __name__ == "__main__":
    main()
