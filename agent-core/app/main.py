"""FastAPI application entrypoint for agent-core.

Wires the four router groups from CONTRACT.md §2 and exposes ``GET /health``.
The asyncpg pool is initialized on startup (lifespan hook); the pool itself is
lazy (see ``app.db``), so *importing this module never requires a live DB or API
keys* (CONTRACT.md §7). If the DB is unreachable at boot the app still starts —
the pool is retried on first query — so a stubbed/absent DB does not block boot.

Routers (owned by the core-logic builder) live in ``app.routers``:
- ``discovery`` — POST /discovery/run
- ``jobs``      — POST /jobs/{job_id}/score|tailor|coverletter|apply
- ``answers``   — POST /answers/resolve|learn
- ``reports``   — GET /report/daily
- ``dashboard`` — GET /dashboard/overview|recent (read-only, for recruiter-web)

CORS is enabled for the frontend origin (env ``FRONTEND_ORIGIN``, default ``*``)
so a browser dashboard can hit these endpoints directly if it bypasses the Next
server-side proxy (recruiter-web/FRONTEND-CONTRACT.md).

See ../PRoject-Plans/Arch/01-SYSTEM-ARCHITECTURE.md and 03-N8N-WORKFLOWS.md.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import db
from app.config import get_settings
from app.routers import answers, dashboard, discovery, jobs, reports

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Startup/shutdown hook.

    On startup, initialize the shared connection pool. Failure to connect is
    logged, not fatal: the lazy pool will be retried on the first query so the
    service can boot without a live database (CONTRACT.md §7).
    """

    try:
        await db.init_pool()
        logger.info("Database pool initialized.")
    except Exception as exc:  # noqa: BLE001 - boot must not hard-fail on DB
        logger.warning("Database pool not ready at startup (%s); will retry lazily.", exc)

    yield

    await db.close_pool()


app = FastAPI(title="agent-core", version="0.1.0", lifespan=lifespan)

# CORS: allow the recruiter-web origin (``FRONTEND_ORIGIN``, default ``*`` for
# dev). ``*`` cannot be combined with credentialed requests, but these endpoints
# are read-only and unauthenticated, so credentials are not needed.
_frontend_origin = get_settings().frontend_origin
app.add_middleware(
    CORSMiddleware,
    allow_origins=[_frontend_origin],
    allow_credentials=_frontend_origin != "*",
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness probe. Every service exposes this (CONTRACT.md §0/§2)."""

    return {"status": "ok"}


# Route surface from CONTRACT.md §2. Each module exposes an ``APIRouter`` named
# ``router``; prefixes/tags are declared inside those modules.
app.include_router(discovery.router)
app.include_router(jobs.router)
app.include_router(answers.router)
app.include_router(reports.router)
app.include_router(dashboard.router)
