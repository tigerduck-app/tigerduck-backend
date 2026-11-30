"""The portal's sync-job retry, run against the database the executor
leaves behind: the preview of the jobs each scope takes, and the retry of
the jobs an operator confirmed from it.

A job whose last run failed on the school's side stays pending and waits
for its policy interval (server/syncjobs/executor.py), so a retry that
picks jobs by status alone would pass over it. Lives in the server suite,
the only one with the server code and a database.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.config import Settings as PortalSettings  # noqa: E402
from portal.app.db import _asyncpg_dsn  # noqa: E402
from portal.app.routes.moodle import jobs as jobs_module  # noqa: E402
from portal.app.routes.moodle.jobs import (  # noqa: E402
    _CREDENTIAL_USABLE,
    RetryRequest,
    list_moodle_jobs,
    retry_jobs,
    retry_preview,
    retry_spacing_seconds,
)
from server.auth.crypto import CredentialCipher  # noqa: E402
from server.auth.models import (  # noqa: E402
    CredentialStatus,
    ExternalAccount,
    User,
    UserDevice,
)
from server.config import Settings  # noqa: E402
from server.syncjobs.credentials import (  # noqa: E402
    CredentialInvalid,
    load_credential,
    moodle_token_of,
)
from server.syncjobs.models import SyncJob  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

_LATER = timedelta(hours=8)
_PORTAL_SETTINGS = PortalSettings.model_construct(sync_job_requests_per_minute=10)
SPACING = retry_spacing_seconds(_PORTAL_SETTINGS)
_REQUEST = SimpleNamespace(
    state=SimpleNamespace(actor="ops@example.com"),
    url=SimpleNamespace(path="/api/moodle/retry-preview"),
    app=SimpleNamespace(state=SimpleNamespace(settings=_PORTAL_SETTINGS)),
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


def _ask(scope: str, *jobs: SyncJob, notify: list[int] = ()) -> RetryRequest:
    return RetryRequest(
        scope=scope,
        job_ids=[job.id for job in jobs],
        reason="Moodle is back after the outage",
        notify_job_ids=list(notify),
    )


async def test_the_preview_lists_what_each_scope_takes_and_leaves_out(
    make_job, portal_pool
):
    """A job whose credential the executor refuses would only be disabled
    again and its student asked to sign in, so the preview counts it apart."""
    jobs = await _queue(make_job)

    preview = await retry_preview(_REQUEST, pool=portal_pool)
    everything = await retry_preview(_REQUEST, scope="all", pool=portal_pool)

    assert [job["id"] for job in preview["jobs"]] == [jobs["failed"].id, jobs["retrying"].id]
    assert [job["id"] for job in everything["jobs"]] == [
        jobs["failed"].id, jobs["retrying"].id, jobs["healthy"].id,
    ]
    assert preview["invalid_credentials"] == {"failed": 2, "all": 2}
    assert preview["counts"] == {
        "failed": {"failed": 1, "disabled": 0, "pending": 1},
        "all": {"failed": 1, "disabled": 0, "pending": 2},
    }
    assert preview["spacing_seconds"] == SPACING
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

    assert (result["retried"], result["held"], result["skipped"], result["notified"]) == (1, 0, 3, 0)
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
    jobs = [await _failed_at(make_job, f"c{i}", hours_ago=i + 1) for i in range(3)]
    before = datetime.now(UTC)

    await retry_jobs(_REQUEST, _ask("failed", *jobs), pool=portal_pool)

    starts = [(await _reload(db_session, job)).run_after for job in jobs]
    assert starts[0] - before < timedelta(seconds=5)
    assert [later - earlier for earlier, later in zip(starts, starts[1:])] == [
        timedelta(seconds=SPACING)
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


async def test_a_retry_that_takes_nothing_still_keeps_its_reason(make_job, portal_pool):
    """As Clear queue does: the reason and what was skipped are what an
    incident needs, even when nothing changed."""
    jobs = await _queue(make_job)

    result = await retry_jobs(_REQUEST, _ask("all", jobs["running"]), pool=portal_pool)

    assert (result["retried"], result["skipped"]) == (0, 1)
    row = await portal_pool.fetchrow(
        "SELECT action, target_user_id, detail FROM admin_audit_log"
    )
    assert (row["action"], row["target_user_id"]) == ("sync.retry", None)
    assert json.loads(row["detail"]) == {
        "operation_id": result["operation_id"],
        "reason": "Moodle is back after the outage",
        "scope": "all",
        "held": [],
        "skipped": [jobs["running"].id],
    }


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

    preview = await retry_preview(_REQUEST, pool=portal_pool)
    assert (preview["notify_job_ids"], preview["notify_students"]) == ([jobs["disabled"].id], 1)

    result = await retry_jobs(
        _REQUEST, _ask("failed", jobs["failed"], notify=preview["notify_job_ids"]),
        pool=portal_pool,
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
    """A sent notification keeps its key for a week (DEDUPE_KEY_HOLD), so a fixed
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
    await retry_jobs(_REQUEST, _ask("failed", job, notify=[job.id]), pool=portal_pool)
    await portal_pool.execute("UPDATE push_jobs SET status = 'sent'")

    # The student signs in again, and that token expires in turn.
    account.last_auth_success_at = datetime.now(UTC) - timedelta(days=1)
    await db_session.commit()
    result = await retry_jobs(_REQUEST, _ask("failed", job, notify=[job.id]), pool=portal_pool)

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
    """A retry of all jobs paces them from now; a job already due, or a
    run-now one, keeps its earlier start."""
    paced = [await make_job(f"d{i}", status="failed", attempts=3) for i in range(3)]
    due = await make_job("d9", status="pending", run_after=datetime.now(UTC) - timedelta(minutes=1))
    before = (await _reload(db_session, due)).run_after

    await retry_jobs(_REQUEST, _ask("all", *paced, due), pool=portal_pool)

    assert (await _reload(db_session, due)).run_after == before


async def test_the_notice_reaches_only_the_students_the_preview_listed(
    db_session, make_job, portal_pool
):
    """A student who started waiting to sign in after the preview was not
    shown to the operator, so gets no notice."""
    retried = await make_job("e0", status="failed", attempts=3)
    listed = await make_job("e1", status="disabled", credential="invalid")
    later = await make_job("e2", status="disabled", credential="invalid")
    for job in (listed, later):
        db_session.add(
            UserDevice(user_id=job.user_id, client_device_id=f"iphone-{job.id}", platform="ios")
        )
    await db_session.commit()

    result = await retry_jobs(
        _REQUEST, _ask("failed", retried, notify=[listed.id]), pool=portal_pool
    )

    assert result["notified"] == 1
    assert await portal_pool.fetchval("SELECT user_id FROM push_jobs") == listed.user_id


async def _failed_at(make_job, student_id: str, hours_ago: int) -> SyncJob:
    return await make_job(
        student_id, status="failed", attempts=3, last_error="sync_failed:RuntimeError",
        last_failure_at=datetime.now(UTC) - timedelta(hours=hours_ago),
    )


async def test_the_failed_scope_lists_every_failed_job_however_many_are_pending(
    make_job, portal_pool, monkeypatch
):
    """tigerduck-backend#289: the cap cut the combined list, so healthy
    pending jobs could fill it and hide every failed one."""
    monkeypatch.setattr(jobs_module, "_RETRY_MAX_JOBS", 3)
    for i in range(4):
        await make_job(f"h{i}", status="pending")
    older = await _failed_at(make_job, "f1", hours_ago=5)
    newer = await _failed_at(make_job, "f2", hours_ago=1)

    failed = await retry_preview(_REQUEST, scope="failed", pool=portal_pool)
    everything = await retry_preview(_REQUEST, scope="all", pool=portal_pool)

    assert [job["id"] for job in failed["jobs"]] == [newer.id, older.id]
    assert [job["id"] for job in everything["jobs"]][:2] == [newer.id, older.id]
    assert len(everything["jobs"]) == 3
    assert everything["counts"]["all"]["pending"] == 4


async def test_the_next_preview_reaches_the_jobs_a_cut_left_out(
    make_job, portal_pool, monkeypatch
):
    """A job a retry took is pending and due soon, so it no longer takes a
    place ahead of the jobs still failed."""
    monkeypatch.setattr(jobs_module, "_RETRY_MAX_JOBS", 2)
    jobs = [await _failed_at(make_job, f"f{i}", hours_ago=i + 1) for i in range(3)]

    first = await retry_preview(_REQUEST, pool=portal_pool)
    assert [job["id"] for job in first["jobs"]] == [jobs[0].id, jobs[1].id]
    await retry_jobs(_REQUEST, _ask("failed", jobs[0], jobs[1]), pool=portal_pool)
    second = await retry_preview(_REQUEST, pool=portal_pool)

    assert second["jobs"][0]["id"] == jobs[2].id


async def test_the_spacing_follows_the_sync_workers_moodle_budget(monkeypatch):
    """Both read the one variable of the shared .env, so a change of the
    worker's budget paces a retry with it."""
    monkeypatch.setenv("TIGERDUCK_SYNC_JOB_REQUESTS_PER_MINUTE", "20")

    backend = Settings(_env_file=None, env="development")
    portal = PortalSettings.from_env()

    assert portal.sync_job_requests_per_minute == backend.sync_job_requests_per_minute
    assert retry_spacing_seconds(portal) == SPACING / 2
    assert (
        PortalSettings.model_fields["sync_job_requests_per_minute"].default
        == Settings.model_fields["sync_job_requests_per_minute"].default
    )


@pytest.mark.parametrize(
    ("status", "stored"),
    [*((status.value, True) for status in CredentialStatus), ("active", False)],
)
async def test_the_preview_leaves_out_what_the_executor_refuses(
    db_session, make_job, portal_pool, test_settings, status, stored
):
    """The portal's SQL and the executor's start of a run (`_start_run`:
    `load_credential`, then `moodle_token_of`) must agree on which credential
    a job can run with."""
    job = await make_job("g1", status="failed", credential=status if stored else None)
    if not stored:
        await portal_pool.execute(
            "UPDATE external_accounts SET credential_status = $1 WHERE id = $2",
            status, job.external_account_id,
        )
    usable = await portal_pool.fetchval(
        f"SELECT {_CREDENTIAL_USABLE} FROM sync_jobs sj WHERE sj.id = $1", job.id
    )

    assert usable is await _runs(db_session, test_settings, job)


async def test_a_credential_without_a_token_is_the_one_the_preview_cannot_see(
    db_session, store_moodle_token, portal_pool, test_settings
):
    """The token sits inside the encrypted credential, which the portal holds
    no key to read. Every writer stores one since token-only credentials
    (af076ee) and the app sends a fresh one at each launch, so only an older
    credential lacks it; the worker disables its job at the first run and
    asks the student to sign in."""
    user = User(student_id="g2")
    db_session.add(user)
    await db_session.flush()
    account = await store_moodle_token(user.id, token="")
    job = SyncJob(
        user_id=user.id, external_account_id=account.id, job_type="moodle_assignments",
        status="failed", run_after=datetime.now(UTC),
    )
    db_session.add(job)
    await db_session.commit()

    usable = await portal_pool.fetchval(
        f"SELECT {_CREDENTIAL_USABLE} FROM sync_jobs sj WHERE sj.id = $1", job.id
    )

    assert (usable, await _runs(db_session, test_settings, job)) == (True, False)


async def _runs(db_session, test_settings, job: SyncJob) -> bool:
    """Whether the worker starts a run of `job` (`_start_run` in
    server/syncjobs/executor.py)."""
    try:
        _, _, blob = await load_credential(
            db_session, CredentialCipher.from_settings(test_settings),
            external_account_id=job.external_account_id,
        )
        moodle_token_of(blob)
    except CredentialInvalid:
        return False
    return True


async def test_a_notice_goes_out_with_no_job_to_retry(db_session, make_job, portal_pool):
    """tigerduck-backend#289: when every failed job waits for a sign-in, the
    preview lists none to retry and the notice is all there is to send."""
    waiting = await make_job("n1", status="disabled", credential="invalid")
    db_session.add(UserDevice(user_id=waiting.user_id, client_device_id="iphone-1", platform="ios"))
    await db_session.commit()
    preview = await retry_preview(_REQUEST, pool=portal_pool)
    assert (preview["jobs"], preview["notify_job_ids"]) == ([], [waiting.id])

    result = await retry_jobs(
        _REQUEST, _ask("failed", notify=preview["notify_job_ids"]), pool=portal_pool
    )

    assert (result["retried"], result["skipped"], result["notified"]) == (0, 0, 1)
    assert await portal_pool.fetchval(
        "SELECT target_user_id FROM admin_audit_log WHERE action = 'sync.expire_notice'"
    ) == waiting.user_id
    with pytest.raises(ValidationError):
        _ask("failed")


async def test_a_job_the_sync_worker_holds_is_skipped_not_waited_for(
    db_session, make_job, portal_pool, test_settings
):
    """tigerduck-backend#289: the worker can hold a job while it waits for a
    sibling (`mark_credentials_invalid`), so a retry waiting on that job
    could deadlock with it."""
    held = await _failed_at(make_job, "k1", hours_ago=1)
    free = await _failed_at(make_job, "k2", hours_ago=2)
    waiting = await make_job("k3", status="disabled", credential="invalid")
    db_session.add(UserDevice(user_id=waiting.user_id, client_device_id="iphone-1", platform="ios"))
    await db_session.commit()

    worker = await asyncpg.connect(_asyncpg_dsn(test_settings.database_url))
    try:
        async with worker.transaction():
            await worker.execute(
                "SELECT 1 FROM sync_jobs WHERE id = ANY($1::bigint[]) FOR UPDATE",
                [held.id, waiting.id],
            )
            result = await asyncio.wait_for(
                retry_jobs(_REQUEST, _ask("failed", held, free, notify=[waiting.id]), pool=portal_pool),
                timeout=5,
            )
    finally:
        await worker.close()

    assert (result["retried"], result["held"], result["skipped"], result["notified"]) == (1, 2, 0, 0)
    assert (await _reload(db_session, held)).status == "failed"
    # The student whose notice was held is in the audit, not silently dropped.
    row = await portal_pool.fetchrow(
        "SELECT detail FROM admin_audit_log WHERE action = 'sync.retry' AND target_user_id IS NULL"
    )
    assert (json.loads(row["detail"])["held"], json.loads(row["detail"])["skipped"]) == (
        sorted([held.id, waiting.id]), []
    )


async def test_a_retry_starts_the_newest_failure_first(db_session, make_job, portal_pool):
    """In the preview's order, not by job id: an older failure with a lower
    id waits behind the newest."""
    older = await _failed_at(make_job, "o1", hours_ago=9)
    newest = await _failed_at(make_job, "o2", hours_ago=1)

    await retry_jobs(_REQUEST, _ask("failed", older, newest), pool=portal_pool)

    starts = {
        name: (await _reload(db_session, job)).run_after
        for name, job in {"older": older, "newest": newest}.items()
    }
    assert starts["older"] - starts["newest"] == timedelta(seconds=SPACING)


async def test_the_next_preview_reaches_students_the_notice_has_not(
    db_session, make_job, portal_pool, monkeypatch
):
    """tigerduck-backend#289: the notice leaves a student's job disabled, so a
    preview taking the lowest job ids named the same students again."""
    monkeypatch.setattr(jobs_module, "_RETRY_MAX_JOBS", 1)
    first, second = [
        await make_job(f"w{i}", status="disabled", credential="invalid") for i in range(2)
    ]
    for job in (first, second):
        db_session.add(
            UserDevice(user_id=job.user_id, client_device_id=f"iphone-{job.id}", platform="ios")
        )
    await db_session.commit()

    before = await retry_preview(_REQUEST, pool=portal_pool)
    await retry_jobs(_REQUEST, _ask("failed", notify=before["notify_job_ids"]), pool=portal_pool)
    after = await retry_preview(_REQUEST, pool=portal_pool)

    assert (before["notify_job_ids"], after["notify_job_ids"]) == ([first.id], [second.id])


async def test_a_second_retry_of_the_same_jobs_queues_them_once(
    db_session, make_job, portal_pool
):
    jobs = [await _failed_at(make_job, f"s{i}", hours_ago=i + 1) for i in range(2)]
    waiting = await make_job("s9", status="disabled", credential="invalid")
    db_session.add(UserDevice(user_id=waiting.user_id, client_device_id="iphone-1", platform="ios"))
    await db_session.commit()

    first = await retry_jobs(_REQUEST, _ask("failed", *jobs, notify=[waiting.id]), pool=portal_pool)
    starts = [(await _reload(db_session, job)).run_after for job in jobs]
    second = await retry_jobs(_REQUEST, _ask("failed", *jobs, notify=[waiting.id]), pool=portal_pool)

    assert (first["retried"], first["notified"]) == (2, 1)
    assert (second["retried"], second["notified"]) == (2, 0)
    assert await portal_pool.fetchval("SELECT count(*) FROM sync_jobs") == 3
    assert await portal_pool.fetchval("SELECT count(*) FROM push_jobs") == 1
    again = [(await _reload(db_session, job)).run_after for job in jobs]
    assert all(later <= earlier for earlier, later in zip(starts, again))


async def test_a_disabled_job_the_worker_would_run_is_retried_not_told_to_sign_in(
    db_session, make_job, portal_pool
):
    """Its credential is usable, so the retry revives it; asking its student
    to sign in again would be wrong."""
    job = await make_job("v1", status="disabled", last_error="credential_invalid")
    db_session.add(UserDevice(user_id=job.user_id, client_device_id="iphone-1", platform="ios"))
    await db_session.commit()

    preview = await retry_preview(_REQUEST, pool=portal_pool)
    assert ([j["id"] for j in preview["jobs"]], preview["notify_job_ids"]) == ([job.id], [])
    result = await retry_jobs(_REQUEST, _ask("failed", job, notify=[job.id]), pool=portal_pool)

    assert (result["retried"], result["notified"]) == (1, 0)
    assert await portal_pool.fetchval("SELECT count(*) FROM push_jobs") == 0


async def test_pending_jobs_are_listed_due_latest_first(make_job, portal_pool):
    """After those still failed: a pending job with an error, then healthy
    ones, each due latest first, which a retry moves furthest forward."""
    now = datetime.now(UTC)
    soon = await make_job("p1", status="pending", run_after=now + timedelta(hours=1))
    late = await make_job("p2", status="pending", run_after=now + timedelta(hours=5))
    erred = await make_job(
        "p3", status="pending", last_error="sync_failed:http_503", run_after=now + timedelta(hours=2)
    )
    erred_late = await make_job(
        "p4", status="pending", last_error="sync_failed:http_503", run_after=now + timedelta(hours=7)
    )

    everything = await retry_preview(_REQUEST, scope="all", pool=portal_pool)

    assert [job["id"] for job in everything["jobs"]] == [
        erred_late.id, erred.id, late.id, soon.id,
    ]


async def test_a_retry_deadlocked_with_a_deregister_is_tried_again(
    db_session, make_job, portal_pool, test_settings, caplog
):
    """The notice's push_jobs row needs the student's users row; a deregister
    holds that row and then waits for the student's jobs, which the retry
    holds. Postgres aborts the retry, and the retry runs again."""
    waiting = await make_job("x1", status="disabled", credential="invalid")
    db_session.add(UserDevice(user_id=waiting.user_id, client_device_id="iphone-1", platform="ios"))
    await db_session.commit()

    deregister = await asyncpg.connect(_asyncpg_dsn(test_settings.database_url))
    try:
        async with deregister.transaction():
            # So that the retry, waiting first, is the one Postgres aborts.
            await deregister.execute("SET LOCAL deadlock_timeout = '30s'")
            await deregister.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", waiting.user_id)
            retrying = asyncio.create_task(
                retry_jobs(_REQUEST, _ask("failed", notify=[waiting.id]), pool=portal_pool)
            )
            await _blocked_by(portal_pool, await deregister.fetchval("SELECT pg_backend_pid()"))
            await deregister.execute("SELECT 1 FROM sync_jobs WHERE id = $1 FOR UPDATE", waiting.id)
    finally:
        await deregister.close()

    result = await asyncio.wait_for(retrying, timeout=10)
    assert result["notified"] == 1
    assert "retry aborted as a deadlock" in caplog.text


async def _blocked_by(pool, pid: int) -> None:
    for _ in range(200):
        if await pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE $1 = ANY(pg_blocking_pids(pid)))",
            pid,
        ):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"nothing waited for backend {pid}")
