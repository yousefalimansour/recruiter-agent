"""Compose and send the daily Telegram digest.

Run on a timer (see deploy/systemd). This is the agent's heartbeat: if this
message stops arriving, something upstream is broken — which is exactly why it
reports zero-activity days instead of staying silent.

    python scripts/daily_report.py            # send it
    python scripts/daily_report.py --dry-run  # print, send nothing
"""

from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import sys
from datetime import datetime, timezone

# Works both from a repo checkout and from inside the agent-core container
# (where the package lives at /app/app and env comes from --env-file).
if pathlib.Path("/app/app").is_dir():
    sys.path.insert(0, "/app")
else:
    ROOT = pathlib.Path(__file__).resolve().parents[1]
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / "agent-core"))
    _env = ROOT / ".env"
    if _env.is_file():
        for _line in _env.read_text(encoding="utf-8").splitlines():
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _, _v = _line.partition("=")
                os.environ.setdefault(_k.strip(), _v.strip())

from app import telegram  # noqa: E402
from app.db import fetch, fetchval  # noqa: E402

DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "https://recruiter-web-one.vercel.app/dashboard")

TOP_JOBS = """
SELECT title, COALESCE(company_name, 'Unknown') AS company, match_score,
       COALESCE(country, CASE WHEN remote THEN 'Remote' ELSE '-' END) AS where_,
       status, url
FROM jobs
WHERE match_score IS NOT NULL
ORDER BY match_score DESC, priority_rank DESC
LIMIT 5
"""


def esc(text: str) -> str:
    """Escape the three characters Telegram HTML parse_mode reserves."""
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


async def build() -> str:
    today = "date_trunc('day', now())"
    found = await fetchval(f"SELECT count(*) FROM jobs WHERE discovered_at >= {today}")
    scored = await fetchval(f"SELECT count(*) FROM jobs WHERE match_score IS NOT NULL")
    unscored = await fetchval(
        "SELECT count(*) FROM jobs WHERE match_score IS NULL AND status = 'discovered'"
    )
    qualified = await fetchval(
        "SELECT count(*) FROM jobs WHERE status IN ('qualified','ready_to_apply')"
    )
    review = await fetchval("SELECT count(*) FROM jobs WHERE status = 'needs_review'")
    rejected = await fetchval("SELECT count(*) FROM jobs WHERE status = 'rejected'")
    total = await fetchval("SELECT count(*) FROM jobs")
    applied = await fetchval("SELECT count(*) FROM applications")

    stamp = datetime.now(timezone.utc).strftime("%b %d, %H:%M UTC")
    lines = [
        f"<b>🤖 Recruiter Agent — daily digest</b>",
        f"<i>{stamp}</i>",
        "",
        f"📥 Found today: <b>{found}</b>   (total {total})",
        f"🧠 Scored: <b>{scored}</b>   · awaiting scoring: <b>{unscored}</b>",
        f"✅ Qualified: <b>{qualified}</b>   · 👀 needs review: <b>{review}</b>   · ✖️ rejected: <b>{rejected}</b>",
        f"📤 Applications: <b>{applied}</b>",
    ]

    rows = await fetch(TOP_JOBS)
    if rows:
        lines += ["", "<b>Top matches so far</b>"]
        for r in rows:
            title = esc(r["title"])[:58]
            company = esc(r["company"])[:28]
            score = r["match_score"]
            where = esc(r["where_"])[:18]
            url = r["url"]
            head = f"• <b>{score}</b> — {title}"
            lines.append(f'<a href="{esc(url)}">{head}</a>' if url else head)
            lines.append(f"   {company} · {where} · {esc(r['status'])}")
    else:
        lines += ["", "<i>No scored jobs yet — scoring has not run.</i>"]

    lines += ["", f'<a href="{DASHBOARD_URL}">Open the dashboard →</a>']
    return "\n".join(lines)


async def main(dry_run: bool) -> None:
    text = await build()
    if dry_run:
        print(text)
        return
    result = await telegram.send_message(text)
    print("sent" if result else "NOT SENT (Telegram unconfigured or API error)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Send the daily Telegram digest.")
    ap.add_argument("--dry-run", action="store_true", help="Print instead of sending.")
    args = ap.parse_args()
    asyncio.run(main(args.dry_run))
