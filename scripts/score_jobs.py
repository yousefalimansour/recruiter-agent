"""Score discovered jobs with the configured LLM, respecting free-tier limits.

Pacing and provider failover are handled by app.llm, so this just picks the
highest-priority unscored jobs and reports what happened. Both free tiers are
request-limited, so the default batch is deliberately small: score the top of
the queue, look at the decisions, then run again.

    python scripts/score_jobs.py               # top 20 unscored
    python scripts/score_jobs.py --limit 50
    python scripts/score_jobs.py --dry-run     # show what would be scored
"""

from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import sys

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

from app import llm, scoring  # noqa: E402
from app.db import fetch  # noqa: E402

SELECT = """
SELECT id, title, company_name, country, remote, priority_rank
FROM jobs
WHERE status = 'discovered' AND match_score IS NULL
ORDER BY priority_rank DESC, discovered_at DESC
LIMIT $1
"""


async def main(limit: int, dry_run: bool) -> None:
    usage = llm.usage_snapshot()
    print(f"Provider order: {' -> '.join(usage['order']) or '(none configured)'}")
    print(f"  openrouter: {usage['openrouter']['model']} "
          f"(cap {usage['openrouter']['daily_cap']}/day)")
    print(f"  gemini    : {usage['gemini']['model']}\n")

    rows = await fetch(SELECT, limit)
    if not rows:
        print("Nothing to score — every discovered job already has a match score.")
        return

    if dry_run:
        print(f"Would score {len(rows)} job(s):")
        for i, r in enumerate(rows, 1):
            print(f"{i:>3}. [{r['priority_rank']:>4}] {(r['title'] or '')[:52]}"
                  f"  @ {r['company_name'] or '-'}")
        return

    print(f"Scoring {len(rows)} job(s)...\n")
    counts: dict[str, int] = {}
    failures = 0

    for i, r in enumerate(rows, 1):
        try:
            s = await scoring.score_job(str(r["id"]))
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"{i:>3}. FAILED {type(exc).__name__}: {str(exc)[:120]}")
            # A quota wall means every later call fails too — stop early rather
            # than burning the remaining allowance on certain failures.
            if "AllProvidersFailed" in type(exc).__name__:
                print("\nAll providers exhausted — stopping. Try again later or "
                      "raise OPENROUTER_DAILY_CAP if your account tier allows.")
                break
            continue

        counts[s.decision] = counts.get(s.decision, 0) + 1
        why = (s.reasons[0] if s.reasons else "")[:62]
        print(f"{i:>3}. [{s.match_score:>3}] {s.decision:<12} "
              f"{(r['title'] or '')[:40]:<40} | {why}")

    print(f"\nDecisions: {counts}" + (f"  ({failures} failed)" if failures else ""))
    after = llm.usage_snapshot()
    print(f"Requests used this run — openrouter: {after['openrouter']['used_today']}"
          f"/{after['openrouter']['daily_cap']}, gemini: {after['gemini']['used_today']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Score discovered jobs.")
    ap.add_argument("--limit", type=int, default=20, help="How many to score (default 20).")
    ap.add_argument("--dry-run", action="store_true", help="List targets, call nothing.")
    args = ap.parse_args()
    asyncio.run(main(args.limit, args.dry_run))
