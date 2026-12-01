"""Shared asyncpg pool for the operator API routes.

The portal joins the `tigerduck-db` network and reads/writes postgres
directly — it never calls the public backend API (40000). This keeps
admin traffic on the Cloudflare-guarded portal (40010) and off the
unauthenticated client surface.

The status page (`status.py`) connects ad-hoc per request; the operator
routes are hotter, so they share one pool created at startup. Both speak
the same database, so they agree on schema — the v3 tables (`users`,
`user_devices`, `device_push_tokens`, `device_lists`, `bulletins`,
`push_jobs`, …) owned by the backend container's Alembic migrations.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, TypeVar

import asyncpg
from asyncpg.exceptions import DeadlockDetectedError
from fastapi import Request

if TYPE_CHECKING:
    from fastapi import FastAPI

# Every portal connection names itself, so a restore can tell the other
# sessions on the database apart (restore.py).
APP_NAME = "tigerduck-portal"


logger = logging.getLogger(__name__)
_T = TypeVar("_T")
_DEADLOCK_ATTEMPTS = 3


def _asyncpg_dsn(database_url: str) -> str:
    """asyncpg wants the bare `postgresql://` scheme, not the SQLAlchemy
    `postgresql+asyncpg://` the rest of the stack configures."""
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def open_pool(app: "FastAPI") -> None:
    """Create the shared pool, or leave it None when no DB is configured.

    A missing `database_url` is the intentional no-DB path (e.g. a portal
    booted only for the static SPA); operator routes raise a clear 503
    rather than crashing the whole app at startup.
    """
    database_url = app.state.settings.database_url
    if not database_url:
        app.state.pool = None
        return
    app.state.pool = await asyncpg.create_pool(
        _asyncpg_dsn(database_url),
        min_size=1,
        max_size=8,
        # Statements are simple and the schema is stable; a modest timeout
        # keeps a wedged query from pinning a connection forever.
        command_timeout=15.0,
        server_settings={"application_name": APP_NAME},
    )


async def close_pool(app: "FastAPI") -> None:
    pool = getattr(app.state, "pool", None)
    if pool is not None:
        await pool.close()


def get_pool(request: Request) -> asyncpg.Pool:
    """FastAPI dependency: the live pool, or 503 if the DB isn't wired."""
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=503,
            detail="portal database not configured (TIGERDUCK_DATABASE_URL unset)",
        )
    return pool


async def transaction_retrying_deadlocks(
    conn, body: Callable[[], Awaitable[_T]], *, what: str
) -> _T:
    """`body()` in a transaction of its own on `conn`, run again when Postgres
    aborts it as a deadlock, up to three tries. For a transaction that locks
    rows another, such as the sync executor's, locks the other way round
    (server/AGENTS.md)."""
    for attempt in range(1, _DEADLOCK_ATTEMPTS + 1):
        try:
            async with conn.transaction():
                return await body()
        except DeadlockDetectedError:
            if attempt == _DEADLOCK_ATTEMPTS:
                raise
            logger.warning("%s aborted as a deadlock, attempt %d", what, attempt)
            # Jittered, so the transaction it lost to can finish first.
            await asyncio.sleep(random.uniform(0.1, 0.5))
    raise AssertionError("unreachable")


@asynccontextmanager
async def own_transaction(database_url: str, command_timeout: float) -> AsyncIterator[asyncpg.Connection]:
    """A transaction on a connection outside the pool, for statements that
    may outlast the pool's timeout."""
    conn = await asyncpg.connect(
        _asyncpg_dsn(database_url),
        command_timeout=command_timeout,
        server_settings={"application_name": APP_NAME},
    )
    try:
        async with conn.transaction():
            yield conn
    finally:
        await conn.close()


def jsonb(raw):
    """A JSONB value, which asyncpg hands back as text: the pool has no codec."""
    return json.loads(raw) if isinstance(raw, str) else raw


def json_list(raw) -> list:
    """A JSONB list of objects; a malformed value or entry is left out, as an
    upload's meeting the page cannot show."""
    value = jsonb(raw)
    return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []
