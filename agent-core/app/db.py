"""Async Postgres access via a lazily-created asyncpg pool.

A single module-level pool is shared across the process. The pool is created
lazily on first use (``init_pool`` / any query helper) so that *importing this
module never opens a connection* — that keeps ``app.main`` importable without a
live database (CONTRACT.md §7, and §0: raw SQL via a thin pool helper).

See ../PRoject-Plans/Arch/01-SYSTEM-ARCHITECTURE.md §5 (Postgres owns job/app state).
"""

from __future__ import annotations

import asyncio
from typing import Any

import asyncpg

from app.config import get_settings

# Process-wide pool. ``None`` until first initialized. Guarded by ``_lock`` so
# concurrent startup coroutines create exactly one pool.
_pool: asyncpg.Pool | None = None
_lock: asyncio.Lock = asyncio.Lock()


async def init_pool() -> asyncpg.Pool:
    """Create (once) and return the shared connection pool.

    Safe to call multiple times and from concurrent coroutines; only the first
    call opens connections. Subsequent calls return the existing pool.
    """

    global _pool
    if _pool is not None:
        return _pool

    async with _lock:
        # Re-check inside the lock in case another coroutine won the race.
        if _pool is None:
            settings = get_settings()
            _pool = await asyncpg.create_pool(
                dsn=settings.database_url,
                min_size=1,
                max_size=10,
                command_timeout=60,
            )
    return _pool


async def get_pool() -> asyncpg.Pool:
    """Return the shared pool, initializing it lazily if needed."""

    if _pool is not None:
        return _pool
    return await init_pool()


async def close_pool() -> None:
    """Close the shared pool and reset module state (used on shutdown/tests)."""

    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def fetch(query: str, *args: Any) -> list[asyncpg.Record]:
    """Run ``query`` and return all rows as a list of records."""

    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(query, *args)


async def fetchrow(query: str, *args: Any) -> asyncpg.Record | None:
    """Run ``query`` and return the first row, or ``None`` if empty."""

    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(query, *args)


async def fetchval(query: str, *args: Any) -> Any:
    """Run ``query`` and return the first column of the first row."""

    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(query, *args)


async def execute(query: str, *args: Any) -> str:
    """Run a write/DDL ``query`` and return asyncpg's status string."""

    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.execute(query, *args)
