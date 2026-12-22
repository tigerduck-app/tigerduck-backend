"""The counts the portal's Moodle sync page draws. In the server suite for
the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import _asyncpg_dsn  # noqa: E402
from portal.app.routes.moodle.status import moodle_stats, moodle_status  # noqa: E402
from server.auth.models import (  # noqa: E402
    ExternalAccount,
    User,
    UserDevice,
)
from server.syncjobs.models import SyncJob, SyncPolicy, SyncRun  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _request(path: str = "/api/moodle") -> SimpleNamespace:
    return SimpleNamespace(
        state=SimpleNamespace(actor="ops@example.com"), url=SimpleNamespace(path=path)
    )


@pytest_asyncio.fixture(loop_scope="session")
async def pool(test_settings, db_session):
    p = await asyncpg.create_pool(
        _asyncpg_dsn(test_settings.database_url), min_size=1, max_size=2
    )
    yield p
    await p.close()


async def _user(db_session, student_id: str, name: str | None = None, **fields) -> User:
    user = User(student_id=student_id, display_name=name, **fields)
    db_session.add(user)
    await db_session.flush()
    return user


async def _device(db_session, user: User, platform: str = "ios", **fields) -> UserDevice:
    device = UserDevice(
        user_id=user.id,
        client_device_id=f"{user.student_id}-{platform}",
        platform=platform,
        **fields,
    )
    db_session.add(device)
    await db_session.flush()
    return device


async def _job(db_session, user: User, **fields) -> SyncJob:
    account = ExternalAccount(
        user_id=user.id, provider="ntust_sso", external_user_id=user.student_id
    )
    db_session.add(account)
    await db_session.flush()
    job = SyncJob(
        user_id=user.id,
        external_account_id=account.id,
        job_type="moodle_assignments",
        **fields,
    )
    db_session.add(job)
    await db_session.flush()
    return job


async def test_status_counts_what_the_retry_dialog_offers(db_session, pool):
    """Retry failed also takes a pending job that keeps its last error, and
    the notice goes to students waiting to sign in with an iPhone syncing."""
    later = datetime.now(UTC) + timedelta(hours=8)
    waiting = await _user(db_session, "b1")
    await _job(db_session, waiting, status="disabled", run_after=later)
    await _device(db_session, waiting)
    await _job(db_session, await _user(db_session, "b2"), status="disabled", run_after=later)
    await _job(
        db_session, await _user(db_session, "b3"), status="pending",
        last_error="sync_failed:http_503", run_after=later,
    )
    await _job(db_session, await _user(db_session, "b4"), status="pending", run_after=later)
    db_session.add(
        SyncPolicy(job_type="moodle_assignments", enabled=True, default_interval_seconds=28800)
    )
    await db_session.commit()

    status = await moodle_status(pool=pool)

    assert status["job_counts"] == {
        "active": 2, "running": 0, "failed": 0, "disabled": 2,
        "pending_with_error": 1, "waiting_to_sign_in": 1,
    }
    assert status["interval_seconds"] == 28800


async def test_stats_count_runs_per_hour_for_the_last_day(db_session, pool):
    user = await _user(db_session, "b1")
    job = await _job(db_session, user, status="pending")
    now = datetime.now(UTC)

    def run(ago: timedelta, status: str) -> SyncRun:
        return SyncRun(
            sync_job_id=job.id, user_id=user.id, started_at=now - ago,
            finished_at=now - ago + timedelta(seconds=3), status=status,
        )

    db_session.add_all([
        run(timedelta(minutes=1), "succeeded"),
        run(timedelta(minutes=2), "succeeded"),
        run(timedelta(hours=3), "failed"),
        run(timedelta(hours=25), "succeeded"),
    ])
    await db_session.commit()

    stats = await moodle_stats(_request(), pool=pool)

    hourly = {datetime.fromisoformat(h["hour"]): h for h in stats["hourly"]}
    hours = sorted(hourly)
    assert len(hours) == 24
    assert all(b - a == timedelta(hours=1) for a, b in zip(hours, hours[1:]))
    assert hours[-1] <= now < hours[-1] + timedelta(hours=1)
    failed_at = (now - timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    assert hourly[failed_at]["failed"] == 1
    assert sum(h["succeeded"] for h in hourly.values()) == 2
    assert sum(h["failed"] for h in hourly.values()) == 1
