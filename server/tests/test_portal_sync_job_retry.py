"""The portal's sync-job retry, run against the database the executor
leaves behind: the preview of the jobs each scope takes, and the retry of
the jobs an operator confirmed from it.

A job whose last run failed on the school's side stays pending and waits
for its policy interval (server/syncjobs/executor.py), so a retry that
picks jobs by status alone would pass over it. Lives in the server suite,
the only one with the server code and a database.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import _asyncpg_dsn  # noqa: E402
from portal.app.routes.moodle.jobs import (  # noqa: E402
    RETRY_SPACING_SECONDS,
    RetryRequest,
    list_moodle_jobs,
    retry_jobs,
    retry_preview,
)
from server.auth.models import ExternalAccount, User, UserDevice  # noqa: E402
from server.syncjobs.models import SyncJob  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

_LATER = timedelta(hours=8)
_REQUEST = SimpleNamespace(
    state=SimpleNamespace(actor="ops@example.com"),
    url=SimpleNamespace(path="/api/moodle/retry-preview"),
)


@pytest_asyncio.fixture(loop_scope="session")
async def portal_pool(test_settings, db_session):
    pool = await asyncpg.create_pool(
        _asyncpg_dsn(test_settings.database_url), min_size=1, max_size=2
    )
    yield pool
    await pool.close()


@pytest_asyncio.fixture(loop_scope="session")
async def make_job(db_session, store_moodle_token):
    async def _make(student_id: str, *, credential: str | None = "active", **fields):
        user = User(student_id=student_id)
        db_session.add(user)
        await db_session.flush()
        if credential is None:
            account = ExternalAccount(
                user_id=user.id, provider="ntust_sso", external_user_id=student_id
            )
            db_session.add(account)
            await db_session.flush()
        else:
            account = await store_moodle_token(user.id, status=credential)
        job = SyncJob(
            user_id=user.id,
            external_account_id=account.id,
            job_type="moodle_assignments",
            **{"run_after": datetime.now(UTC) + _LATER, **fields},
        )
        db_session.add(job)
        await db_session.commit()
        return job

    return _make


async def _queue(make_job) -> dict[str, SyncJob]:
    """One job in each state the retry has to tell apart."""
    return {
        "failed": await make_job(
            "b1", status="failed", attempts=3, last_error="sync_failed:RuntimeError"
        ),
        "disabled": await make_job(
            "b2", status="disabled", last_error="credential_invalid", credential="invalid"
        ),
        "retrying": await make_job(
            "b3", status="pending", attempts=2, last_error="sync_failed:http_503"
        ),
        "healthy": await make_job("b4", status="pending"),
        "running": await make_job(
            "b5", status="running", locked_by="worker", locked_at=datetime.now(UTC)
        ),
        "no_credential": await make_job(
            "b6", status="failed", attempts=3, last_error="sync_failed:http_503",
            credential=None,
        ),
    }


async def _reload(db_session, job: SyncJob) -> SyncJob:
    return (
        await db_session.execute(
            select(SyncJob)
            .where(SyncJob.id == job.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _requeued(db_session, jobs: dict[str, SyncJob]) -> set[str]:
    due = datetime.now(UTC) + timedelta(hours=1)
    return {
        name
        for name, job in jobs.items()
        if (await _reload(db_session, job)).run_after < due
    }


def _ask(scope: str, *jobs: SyncJob, notify: bool = False) -> RetryRequest:
    return RetryRequest(
        scope=scope,
        job_ids=[job.id for job in jobs],
        reason="Moodle is back after the outage",
        notify=notify,
    )


async def test_the_preview_lists_what_each_scope_takes_and_leaves_out(
    make_job, portal_pool
):
    """A job whose credential the executor refuses would only be disabled
    again and its student asked to sign in, so the preview counts it apart."""
    jobs = await _queue(make_job)

    preview = await retry_preview(_REQUEST, pool=portal_pool)

    listed = {job["id"]: job["scope"] for job in preview["jobs"]}
    assert listed == {
        jobs["failed"].id: "failed",
        jobs["retrying"].id: "failed",
        jobs["healthy"].id: "all",
    }
    assert preview["invalid_credentials"] == {"failed": 2, "all": 2}
    assert preview["spacing_seconds"] == RETRY_SPACING_SECONDS
    first = next(job for job in preview["jobs"] if job["id"] == jobs["failed"].id)
    assert (first["student_id"], first["attempts"], first["last_error"]) == (
        "b1", 3, "sync_failed:RuntimeError",
    )


async def test_a_retry_takes_the_previewed_jobs_still_in_its_scope(
    db_session, make_job, portal_pool
):
    """The operator confirms what the preview showed: a healthy job sent
    with Retry failed, a job that started running since and one whose
    credential failed since are left alone."""
    jobs = await _queue(make_job)
    preview = await retry_preview(_REQUEST, pool=portal_pool)
    assert jobs["failed"].id in {job["id"] for job in preview["jobs"]}
    await portal_pool.execute(
        "UPDATE sync_jobs SET status = 'running' WHERE id = $1", jobs["retrying"].id
    )

    result = await retry_jobs(
        _REQUEST,
        _ask("failed", jobs["failed"], jobs["retrying"], jobs["healthy"], jobs["disabled"]),
        pool=portal_pool,
    )

    assert (result["retried"], result["skipped"], result["notified"]) == (1, 3, 0)
    assert await _requeued(db_session, jobs) == {"failed"}


async def test_a_retry_keeps_each_jobs_last_error(db_session, make_job, portal_pool):
    """The error stays until a run succeeds. A failed job starts its
    attempts over, as run-now revives one; a pending job keeps its count."""
    jobs = await _queue(make_job)

    await retry_jobs(
        _REQUEST, _ask("all", jobs["failed"], jobs["retrying"]), pool=portal_pool
    )

    failed = await _reload(db_session, jobs["failed"])
    retrying = await _reload(db_session, jobs["retrying"])
    assert (failed.status, failed.attempts, failed.last_error) == (
        "pending", 0, "sync_failed:RuntimeError",
    )
    assert (retrying.status, retrying.attempts, retrying.last_error) == (
        "pending", 2, "sync_failed:http_503",
    )


async def test_a_retry_paces_its_jobs(db_session, make_job, portal_pool):
    """Started together, a large batch fills the worker's Moodle budget
    and every job due after it waits behind the whole batch."""
    jobs = [await make_job(f"c{i}", status="failed", attempts=3) for i in range(3)]
    before = datetime.now(UTC)

    await retry_jobs(_REQUEST, _ask("failed", *jobs), pool=portal_pool)

    starts = [(await _reload(db_session, job)).run_after for job in jobs]
    assert starts[0] - before < timedelta(seconds=5)
    assert [later - earlier for earlier, later in zip(starts, starts[1:])] == [
        timedelta(seconds=RETRY_SPACING_SECONDS)
    ] * 2


async def test_each_retried_job_is_audited_under_one_operation_id(
    make_job, portal_pool
):
    jobs = await _queue(make_job)

    result = await retry_jobs(
        _REQUEST, _ask("all", jobs["failed"], jobs["healthy"]), pool=portal_pool
    )

    rows = await portal_pool.fetch(
        "SELECT actor, action, target_user_id, detail FROM admin_audit_log ORDER BY id"
    )
    assert [(r["actor"], r["action"], r["target_user_id"]) for r in rows] == [
        ("ops@example.com", "sync.retry", jobs["failed"].user_id),
        ("ops@example.com", "sync.retry", jobs["healthy"].user_id),
    ]
    first, second = (json.loads(r["detail"]) for r in rows)
    assert first["operation_id"] == second["operation_id"] == result["operation_id"]
    assert first["reason"] == "Moodle is back after the outage"
    assert (first["scope"], first["job_id"], first["job_type"]) == (
        "all", jobs["failed"].id, "moodle_assignments",
    )
    assert first["previous"] == {
        "status": "failed", "attempts": 3, "last_error": "sync_failed:RuntimeError",
    }
    assert second["previous"] == {"status": "pending", "attempts": 0, "last_error": None}


async def test_a_retry_that_takes_nothing_writes_no_row(make_job, portal_pool):
    jobs = await _queue(make_job)

    result = await retry_jobs(_REQUEST, _ask("all", jobs["running"]), pool=portal_pool)

    assert (result["retried"], result["skipped"]) == (0, 1)
    assert await portal_pool.fetchval("SELECT count(*) FROM admin_audit_log") == 0


async def test_the_expire_notification_goes_only_to_a_student_waiting_to_sign_in(
    db_session, make_job, portal_pool
):
    """tigerduck-backend#54: the notification went to every user whose job
    was pending with no attempts after the retry, a healthy one included.
    A student with no iPhone or iPad syncing has nothing to receive it.
    Their disabled job stays disabled: their next sign-in revives it."""
    jobs = await _queue(make_job)
    await make_job("b7", status="disabled", last_error="credential_invalid", credential="invalid")
    db_session.add(
        UserDevice(user_id=jobs["disabled"].user_id, client_device_id="iphone-1", platform="ios")
    )
    await db_session.commit()

    result = await retry_jobs(
        _REQUEST, _ask("failed", jobs["failed"], notify=True), pool=portal_pool
    )

    assert result["notified"] == 1
    notified = await portal_pool.fetch(
        "SELECT u.student_id, p.scenario FROM push_jobs p JOIN users u ON u.id = p.user_id"
    )
    assert [tuple(r) for r in notified] == [("b2", "reauth_required")]
    assert (await _reload(db_session, jobs["disabled"])).status == "disabled"
    notice = await portal_pool.fetchrow(
        "SELECT target_user_id, detail FROM admin_audit_log WHERE action = 'sync.expire_notice'"
    )
    assert notice["target_user_id"] == jobs["disabled"].user_id
    assert json.loads(notice["detail"])["operation_id"] == result["operation_id"]


async def test_a_later_credential_that_expires_is_notified_again(
    db_session, make_job, portal_pool
):
    """A sent notification keeps its key for the 7-day retention, so a fixed
    key per student left one whose next token expired that week untold, the
    gap tigerduck-backend#91 fixed for the server's own prompt."""
    job = await make_job(
        "b2", status="disabled", last_error="credential_invalid", credential="invalid"
    )
    db_session.add(
        UserDevice(user_id=job.user_id, client_device_id="iphone-1", platform="ios")
    )
    account = await db_session.get(ExternalAccount, job.external_account_id)
    account.last_auth_success_at = datetime.now(UTC) - timedelta(days=2)
    await db_session.commit()
    await retry_jobs(_REQUEST, _ask("failed", job, notify=True), pool=portal_pool)
    await portal_pool.execute("UPDATE push_jobs SET status = 'sent'")

    # The student signs in again, and that token expires in turn.
    account.last_auth_success_at = datetime.now(UTC) - timedelta(days=1)
    await db_session.commit()
    result = await retry_jobs(_REQUEST, _ask("failed", job, notify=True), pool=portal_pool)

    assert result["notified"] == 1
    assert await portal_pool.fetchval("SELECT count(*) FROM push_jobs") == 2


async def test_the_job_list_is_under_the_key_the_jobs_table_reads(
    make_job, portal_pool
):
    """tigerduck-backend#55: the Moodle page's Sync jobs table reads `jobs`
    (portal/web/src/pages/moodle.tsx), and stayed empty while the
    route answered with a bare list."""
    await make_job("b1", status="failed")
    request = SimpleNamespace(
        state=SimpleNamespace(actor="ops@example.com"),
        url=SimpleNamespace(path="/api/moodle/jobs"),
    )

    listed = await list_moodle_jobs(
        request, status=None, limit=50, offset=0, pool=portal_pool
    )

    assert [(job["student_id"], job["status"]) for job in listed["jobs"]] == [
        ("b1", "failed")
    ]


async def test_a_retry_never_moves_a_pending_job_later(db_session, make_job, portal_pool):
    """Retry all paces jobs from now; a job already due, or a run-now one,
    keeps its earlier start."""
    paced = [await make_job(f"d{i}", status="failed", attempts=3) for i in range(3)]
    due = await make_job("d9", status="pending", run_after=datetime.now(UTC) - timedelta(minutes=1))
    before = (await _reload(db_session, due)).run_after

    await retry_jobs(_REQUEST, _ask("all", *paced, due), pool=portal_pool)

    assert (await _reload(db_session, due)).run_after == before
