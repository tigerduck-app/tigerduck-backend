"""Data inspection's Clear queue: it cancels the pushes the operator ticked
in the list the dialog showed, and says which a tick was already sending.
In the server suite for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import _asyncpg_dsn  # noqa: E402
from portal.app.routes.moodle.push import ClearRequest, clear_push_queue  # noqa: E402
from server.auth.models import PushJob, User  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

_REQUEST = SimpleNamespace(state=SimpleNamespace(actor="ops@example.com"))


@pytest_asyncio.fixture(loop_scope="session")
async def pool(test_settings, db_session):
    p = await asyncpg.create_pool(
        _asyncpg_dsn(test_settings.database_url), min_size=1, max_size=3
    )
    yield p
    await p.close()


async def _queue(db_session) -> tuple[User, dict[str, PushJob]]:
    user = User(student_id="B99915023")
    db_session.add(user)
    await db_session.flush()
    now = datetime.now(UTC)

    def job(key: str, channel: str, scenario: str, kind: str | None = None, **fields):
        return PushJob(
            user_id=user.id, dedupe_key=key, channel=channel, scenario=scenario,
            fire_at=now + timedelta(minutes=5), available_at=now,
            payload={"kind": kind} if kind else {}, **fields,
        )

    jobs = {
        "reminder": job("r", "course", "course_reminder"),
        "end": job("e", "schedule", "classPreparing", "live_activity_end", priority=10),
        "sending": job("s", "system", "sync_trigger", status="processing"),
        "sent": job("d", "system", "sync_trigger", status="sent"),
    }
    db_session.add_all(jobs.values())
    await db_session.commit()
    return user, jobs


async def _statuses(pool, jobs: dict[str, PushJob]) -> dict[str, str]:
    rows = await pool.fetch(
        "SELECT id, status FROM push_jobs WHERE id = ANY($1::bigint[])",
        [job.id for job in jobs.values()],
    )
    by_id = {r["id"]: r["status"] for r in rows}
    return {name: by_id[job.id] for name, job in jobs.items()}


def _ask(*jobs: PushJob) -> ClearRequest:
    return ClearRequest(job_ids=[job.id for job in jobs], reason="Duplicate reminders")


async def _clear(pool, body: ClearRequest) -> dict:
    resp = await clear_push_queue(_REQUEST, body, student_id="B99915023", pool=pool)
    return json.loads(resp.body)


async def test_a_clear_cancels_only_the_pushes_it_lists(db_session, pool):
    """A Live Activity end left out of the list keeps its activity from
    staying on the lock screen."""
    _, jobs = await _queue(db_session)

    result = await _clear(pool, _ask(jobs["reminder"], jobs["sending"]))

    assert result == {
        "ok": True, "cancelled": 2, "in_flight": 0, "busy": 0, "settled": 0, "not_found": 0,
    }
    assert await _statuses(pool, jobs) == {
        "reminder": "cancelled", "end": "pending", "sending": "cancelled", "sent": "sent",
    }


async def test_a_push_a_tick_is_sending_is_reported_not_waited_for(db_session, pool):
    """The pipeline holds a job's row lock while it sends it
    (server/push/pipeline.py, `_process_job`)."""
    _, jobs = await _queue(db_session)

    async with pool.acquire() as tick, tick.transaction():
        await tick.execute(
            "SELECT 1 FROM push_jobs WHERE id = $1 FOR UPDATE", jobs["sending"].id
        )
        result = await _clear(pool, _ask(jobs["reminder"], jobs["sending"], jobs["sent"]))

    assert result == {
        "ok": True, "cancelled": 1, "in_flight": 1, "busy": 0, "settled": 1, "not_found": 0,
    }
    assert await _statuses(pool, jobs) == {
        "reminder": "cancelled", "end": "pending", "sending": "processing", "sent": "sent",
    }


async def test_another_students_push_is_left_alone(db_session, pool):
    _, jobs = await _queue(db_session)
    other = User(student_id="B99915024")
    db_session.add(other)
    await db_session.flush()
    theirs = PushJob(
        user_id=other.id, dedupe_key="o", channel="course", scenario="course_reminder",
        fire_at=datetime.now(UTC), available_at=datetime.now(UTC), payload={},
    )
    db_session.add(theirs)
    await db_session.commit()

    result = await _clear(pool, _ask(theirs))

    assert result == {
        "ok": True, "cancelled": 0, "in_flight": 0, "busy": 0, "settled": 0, "not_found": 1,
    }
    assert await _statuses(pool, {"theirs": theirs}) == {"theirs": "pending"}


async def test_the_clear_is_audited_with_each_push_and_the_reason(db_session, pool):
    user, jobs = await _queue(db_session)

    async with pool.acquire() as tick, tick.transaction():
        await tick.execute(
            "SELECT 1 FROM push_jobs WHERE id = $1 FOR UPDATE", jobs["sending"].id
        )
        await _clear(pool, _ask(jobs["end"], jobs["sending"]))

    row = await pool.fetchrow(
        "SELECT actor, action, target_user_id, detail FROM admin_audit_log"
    )
    assert (row["actor"], row["action"], row["target_user_id"]) == (
        "ops@example.com", "push.clear", user.id,
    )
    assert json.loads(row["detail"]) == {
        "reason": "Duplicate reminders",
        "cancelled": [
            {
                "id": jobs["end"].id, "status": "pending", "channel": "schedule",
                "scenario": "classPreparing", "kind": "live_activity_end",
            },
        ],
        "in_flight": [jobs["sending"].id],
        "busy": [],
        "settled": [],
        "not_found": [],
    }


async def test_a_push_held_while_a_tick_claims_it_is_reported_busy(db_session, pool):
    """A claim holds its pushes' rows only until it marks them processing
    (`_claim_due_jobs`); a pending push held then is not being sent yet."""
    _, jobs = await _queue(db_session)

    async with pool.acquire() as tick, tick.transaction():
        await tick.execute(
            "SELECT 1 FROM push_jobs WHERE id = $1 FOR UPDATE", jobs["reminder"].id
        )
        result = await _clear(pool, _ask(jobs["reminder"], jobs["end"]))

    assert result == {
        "ok": True, "cancelled": 1, "in_flight": 0, "busy": 1, "settled": 0, "not_found": 0,
    }
    assert await _statuses(pool, jobs) == {
        "reminder": "pending", "end": "cancelled", "sending": "processing", "sent": "sent",
    }


async def test_a_clear_that_cancels_nothing_is_audited_too(db_session, pool):
    user, jobs = await _queue(db_session)

    result = await _clear(pool, _ask(jobs["sent"]))

    assert result["cancelled"] == 0
    row = await pool.fetchrow("SELECT action, target_user_id, detail FROM admin_audit_log")
    assert (row["action"], row["target_user_id"]) == ("push.clear", user.id)
    assert json.loads(row["detail"])["settled"] == [jobs["sent"].id]
