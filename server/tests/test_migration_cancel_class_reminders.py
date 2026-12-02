"""The migration that cancels the class reminders still queued when the
reminder is retired, run by Alembic on a database of its own the way a deploy
runs it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from server.tests.conftest import _alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

REVISION = "5c1e8a2f7d3b"
BEFORE = "a3d8f2c6e1b7"

_JOB = text(
    "INSERT INTO push_jobs (user_id, dedupe_key, channel, scenario, fire_at, available_at,"
    " payload, status) VALUES (:user_id, :key, :channel, 'x', now(), now(), '{}'::jsonb, :status)"
    " RETURNING id"
)
_DELIVERY = text(
    "INSERT INTO push_deliveries (push_job_id, user_id, provider, token_kind, token_hash, status)"
    " VALUES (:job_id, :user_id, 'apns', 'standard', :key, :status)"
)
_JOBS = text("SELECT dedupe_key, status, last_error FROM push_jobs ORDER BY dedupe_key")
_DELIVERIES = text(
    "SELECT token_hash, status, failure_code FROM push_deliveries ORDER BY token_hash"
)

# (dedupe key, channel, job status, delivery status)
_SEED = [
    ("course:pending", "course", "pending", "pending"),
    ("course:processing", "course", "processing", "pending"),
    ("course:sent", "course", "sent", "sent"),
    ("assignment:pending", "assignment", "pending", "pending"),
]


async def _seed(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        user_id = await conn.scalar(text("INSERT INTO users DEFAULT VALUES RETURNING id"))
        for key, channel, job_status, delivery_status in _SEED:
            job_id = await conn.scalar(
                _JOB, {"user_id": user_id, "key": key, "channel": channel, "status": job_status}
            )
            await conn.execute(
                _DELIVERY,
                {"job_id": job_id, "user_id": user_id, "key": key, "status": delivery_status},
            )


async def _state(engine: AsyncEngine) -> tuple[list[tuple], list[tuple]]:
    async with engine.connect() as conn:
        jobs = [tuple(row) for row in (await conn.execute(_JOBS)).all()]
        deliveries = [tuple(row) for row in (await conn.execute(_DELIVERIES)).all()]
        return jobs, deliveries


async def test_upgrade_cancels_queued_class_reminders_only(migration_db_url: str) -> None:
    _alembic(migration_db_url, "upgrade", BEFORE)
    engine = create_async_engine(migration_db_url)
    try:
        await _seed(engine)
        _alembic(migration_db_url, "upgrade", REVISION)
        after = await _state(engine)
        assert after == (
            [
                ("assignment:pending", "pending", None),
                ("course:pending", "cancelled", "class_reminders_retired"),
                ("course:processing", "cancelled", "class_reminders_retired"),
                ("course:sent", "sent", None),
            ],
            [
                ("assignment:pending", "pending", None),
                ("course:pending", "skipped", "class_reminders_retired"),
                ("course:processing", "skipped", "class_reminders_retired"),
                ("course:sent", "sent", None),
            ],
        )

        _alembic(migration_db_url, "downgrade", BEFORE)
        assert await _state(engine) == after
        _alembic(migration_db_url, "upgrade", REVISION)
        assert await _state(engine) == after
    finally:
        await engine.dispose()
