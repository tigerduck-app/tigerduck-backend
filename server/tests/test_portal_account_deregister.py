"""The portal's account deregister, run against the server's tables. In the
server suite for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import Table, func, select, text, update
from sqlalchemy.dialects.postgresql import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.config import Settings as PortalSettings  # noqa: E402
from portal.app.db import _asyncpg_dsn  # noqa: E402
from portal.app.routes import deregister as deregister_route  # noqa: E402
from portal.app.routes.deregister import (  # noqa: E402
    DeregisterRequest,
    LookupRequest,
    PreviewRequest,
    deregister_student,
    lookup_students,
    preview_student,
)
from portal.app.student_ids import deregister_reference  # noqa: E402
from server.auth.models import (  # noqa: E402
    AuthSession,
    DeviceActiveDay,
    DevicePushToken,
    ExternalAccount,
    User,
    UserDevice,
)
from server.auth import retention  # noqa: E402
from server.config import Settings  # noqa: E402
from server.db import Base, build_session_factory  # noqa: E402
from server.models import DeviceRegistration  # noqa: E402
from server.syncjobs.models import SyncJob, SyncLogEntry, SyncRun, UserMoodleCourse  # noqa: E402
from server.syncjobs.retention import prune_sync_history  # noqa: E402
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier  # noqa: E402
from server.tests.test_auth_refresh import LOGIN_BODY, do_login  # noqa: E402
from server.tests.test_custom_push_admin import _waiting_on_locks  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

_REQUEST = SimpleNamespace(
    state=SimpleNamespace(actor="ops@example.com"),
    url=SimpleNamespace(path="/api/deregister/lookup"),
    app=SimpleNamespace(state=SimpleNamespace(settings=PortalSettings(env="development"))),
)

# The operator's record, which names accounts by id only and outlives them.
_KEPT = {"admin_audit_log"}


@pytest_asyncio.fixture(loop_scope="session")
async def portal_pool(test_settings, db_session, portal_deletions_log):
    pool = await asyncpg.create_pool(
        _asyncpg_dsn(test_settings.database_url), min_size=1, max_size=2
    )
    yield pool
    await pool.close()


def _account_columns(table: Table):
    """The columns that can hold a user's or a device's id, with a foreign
    key or without one."""
    for column in table.columns:
        targets = {fk.column.table.name for fk in column.foreign_keys}
        named = isinstance(column.type, UUID) and column.name.endswith(
            ("user_id", "device_id")
        )
        if targets & {"users", "user_devices"} or named:
            yield column


async def test_deregister_leaves_no_row_of_the_account(db_session, portal_pool):
    """tigerduck-backend#90: the sync log has no foreign key to users and
    outlived the account."""
    user = User(student_id="B1")
    db_session.add(user)
    await db_session.flush()
    phone = UserDevice(user_id=user.id, client_device_id="iphone-1", platform="ios")
    db_session.add(phone)
    await db_session.flush()
    db_session.add_all(
        [
            AuthSession(
                user_id=user.id,
                device_id=phone.id,
                refresh_token_hash="h",
                expires_at=datetime.now(UTC) + timedelta(days=30),
            ),
            SyncLogEntry(
                user_id=user.id, device_id=phone.id, source="executor", message="m"
            ),
            DeviceActiveDay(
                device_id=phone.id,
                day=date(2026, 6, 1),
                first_at=datetime(2026, 6, 1, tzinfo=UTC),
                last_at=datetime(2026, 6, 1, tzinfo=UTC),
            ),
        ]
    )
    await db_session.commit()
    ids = [user.id, phone.id]

    result = await _deregister_now(portal_pool)

    assert result.status_code == 200
    left = {}
    for table in Base.metadata.sorted_tables:
        if table.name in _KEPT:
            continue
        for column in _account_columns(table):
            count = await portal_pool.fetchval(
                f"SELECT count(*) FROM {table.name} WHERE {column.name} = ANY($1::uuid[])",
                ids,
            )
            if count:
                left[f"{table.name}.{column.name}"] = count
    assert left == {}


async def test_the_deregister_report_counts_the_moodle_course_list(db_session, portal_pool):
    user = User(student_id="B1")
    db_session.add(user)
    await db_session.flush()
    db_session.add_all(
        UserMoodleCourse(
            user_id=user.id,
            moodle_course_id=course_id,
            idnumber="1151CS2006301",
            full_name="Data Structures",
            last_seen_at=datetime.now(UTC),
        )
        for course_id in (7001, 7002)
    )
    await db_session.commit()

    result = await _deregister_now(portal_pool)

    assert json.loads(result.body)["deleted_counts"]["user_moodle_courses"] == 2


async def _blocked_by(task: asyncio.Task, factory, pid: int) -> str:
    """Wait until a backend waits on a lock the backend `pid` holds, and
    return the statement it waits in. `task` ending first fails the test:
    the race it sets up never happened."""
    async with asyncio.timeout(10), factory() as session:
        while not task.done():
            waiting = await session.scalar(
                text(
                    "SELECT query FROM pg_stat_activity"
                    " WHERE :pid = ANY(pg_blocking_pids(pid)) LIMIT 1"
                ),
                {"pid": pid},
            )
            # pg_stat_activity holds still for the length of a transaction.
            await session.rollback()
            if waiting is not None:
                return waiting
            await asyncio.sleep(0.01)
    raise AssertionError(f"{task!r} ended without waiting on backend {pid}")


async def _old_rows(db_session, student_id: str = "B1") -> User:
    """An account with an NTUST account, and a session, a sync log row and a
    sync run past their windows."""
    user = User(student_id=student_id)
    db_session.add(user)
    await db_session.flush()
    account = ExternalAccount(user_id=user.id, provider="ntust_sso", external_user_id="b1")
    phone = UserDevice(user_id=user.id, client_device_id="iphone-1", platform="ios")
    db_session.add_all([account, phone])
    await db_session.flush()
    job = SyncJob(user_id=user.id, external_account_id=account.id, job_type="ntust_courses")
    db_session.add(job)
    await db_session.flush()
    gone = datetime.now(UTC) - timedelta(days=31)
    db_session.add_all(
        [
            AuthSession(
                user_id=user.id,
                device_id=phone.id,
                refresh_token_hash="h",
                issued_at=gone - timedelta(days=90),
                expires_at=gone,
            ),
            SyncLogEntry(user_id=user.id, source="s", message="m", ts=gone),
            SyncRun(sync_job_id=job.id, user_id=user.id, status="succeeded",
                    started_at=gone, finished_at=gone),
        ]
    )
    await db_session.commit()
    return user


async def _preview(pool, student_id: str = "b1", request=_REQUEST) -> dict:
    response = await preview_student(PreviewRequest(student_id=student_id), request, pool=pool)
    return json.loads(response.body)


async def _deregister_previewed(pool, preview_id, student_id: str = "b1"):
    body = DeregisterRequest(preview_id=preview_id, student_id=student_id, reason="Asked to")
    return await deregister_student(body, _REQUEST, pool=pool)


async def _deregister_now(pool):
    return await _deregister_previewed(pool, (await _preview(pool))["preview_id"])


def _deregister(portal_pool) -> asyncio.Task:
    return asyncio.create_task(_deregister_now(portal_pool))


async def test_a_deregister_during_a_session_purge_waits_for_it(
    db_session, portal_pool, prepared_engine, monkeypatch
):
    """The purge had deleted the account's sessions and then took a lock on
    its device, which the deregister already held while it waited on those
    sessions: one of the two was aborted as a deadlock."""
    await _old_rows(db_session)
    factory = build_session_factory(prepared_engine)
    keep_active_days = retention._keep_active_days
    deregistering: list[asyncio.Task] = []

    async def racing(session, rows) -> None:
        deregistering.append(_deregister(portal_pool))
        purge_pid = await session.scalar(text("SELECT pg_backend_pid()"))
        await _blocked_by(deregistering[0], factory, purge_pid)
        await keep_active_days(session, rows)

    monkeypatch.setattr(retention, "_keep_active_days", racing)

    assert await retention.prune_expired_sessions(factory, Settings()) == 1
    assert (await deregistering[0]).status_code == 200
    assert await portal_pool.fetchval("SELECT count(*) FROM user_devices") == 0


async def test_a_sign_in_switching_a_device_during_a_session_purge_waits_for_it(
    client, prepared_engine, monkeypatch
):
    """The purge had deleted a device's sessions and then needed the device,
    which another student's sign-in on it had deleted and then waited on those
    sessions: Postgres aborted the sign-in."""
    await do_login(client)
    factory = build_session_factory(prepared_engine)
    gone = datetime.now(UTC) - timedelta(days=31)
    async with factory() as session:
        device = await session.scalar(select(UserDevice))
        session.add(
            AuthSession(
                user_id=device.user_id,
                device_id=device.id,
                refresh_token_hash="old",
                issued_at=gone - timedelta(days=90),
                expires_at=gone,
            )
        )
        await session.commit()
    keep_active_days = retention._keep_active_days
    signing_in: list[asyncio.Task] = []

    async def racing(session, rows) -> None:
        # So that Postgres would abort the sign-in, not the purge it retries.
        await session.execute(text("SET LOCAL deadlock_timeout = '30s'"))
        client.app.state.moodle_verifier = StaticMoodleVerifier(
            MoodleVerifyResult(ok=True, username="b11015001")
        )
        signing_in.append(
            asyncio.create_task(
                client.post("/v3/auth/login", json={**LOGIN_BODY, "student_id": "B11015001"})
            )
        )
        purge_pid = await session.scalar(text("SELECT pg_backend_pid()"))
        await _blocked_by(signing_in[0], factory, purge_pid)
        await keep_active_days(session, rows)

    monkeypatch.setattr(retention, "_keep_active_days", racing)

    assert await retention.prune_expired_sessions(factory, Settings()) == 1
    assert (await signing_in[0]).status_code == 200


async def test_the_purges_during_a_deregister_wait_at_the_account(
    db_session, portal_pool, prepared_engine, monkeypatch
):
    """Each purge batch waits for the account before it locks any row."""
    await _old_rows(db_session)
    factory = build_session_factory(prepared_engine)
    audit = deregister_route.audit
    purging: list[asyncio.Task] = []
    waited_in: list[str] = []

    async def purge() -> tuple[int, int]:
        return (
            await prune_sync_history(factory, Settings()),
            await retention.prune_expired_sessions(factory, Settings()),
        )

    async def racing(conn, request, action, **detail) -> None:
        purging.append(asyncio.create_task(purge()))
        deregister_pid = await conn.fetchval("SELECT pg_backend_pid()")
        waited_in.append(await _blocked_by(purging[0], factory, deregister_pid))
        await audit(conn, request, action, **detail)

    preview_id = (await _preview(portal_pool))["preview_id"]
    monkeypatch.setattr(deregister_route, "audit", racing)

    result = await _deregister_previewed(portal_pool, preview_id)

    assert result.status_code == 200
    assert "FOR KEY SHARE" in waited_in[0]
    assert await purging[0] == (0, 0)


async def test_a_deregister_during_a_purge_batch_locks_no_row_first(
    db_session, portal_pool, prepared_engine
):
    """A purge batch holds the account and then deletes its rows. The
    deregister had deleted the sync runs with the NTUST account first, then
    waited for the account: the two deadlocked."""
    user = await _old_rows(db_session)
    factory = build_session_factory(prepared_engine)

    async with portal_pool.acquire() as batch, batch.transaction():
        await batch.execute("SELECT 1 FROM users WHERE id = $1 FOR KEY SHARE", user.id)
        deregistering = _deregister(portal_pool)
        await _blocked_by(deregistering, factory, await batch.fetchval("SELECT pg_backend_pid()"))
        await batch.execute("DELETE FROM sync_runs WHERE user_id = $1", user.id)

    assert (await deregistering).status_code == 200


async def test_a_deregister_during_a_sign_in_waits_for_it(
    db_session, portal_pool, prepared_engine
):
    """A sign-in locks the NTUST account (`lock_accounts`) and then adds a
    session, which needs the users row. The deregister had locked that row
    first and then waited for the NTUST account: the two deadlocked."""
    user = await _old_rows(db_session)
    factory = build_session_factory(prepared_engine)

    async with portal_pool.acquire() as sign_in, sign_in.transaction():
        await sign_in.execute(
            "SELECT 1 FROM external_accounts WHERE user_id = $1 ORDER BY id FOR UPDATE",
            user.id,
        )
        deregistering = _deregister(portal_pool)
        await _blocked_by(deregistering, factory, await sign_in.fetchval("SELECT pg_backend_pid()"))
        await sign_in.execute(
            "INSERT INTO auth_sessions (user_id, refresh_token_hash, expires_at)"
            " VALUES ($1, 'new', now() + interval '90 days')",
            user.id,
        )

    assert (await deregistering).status_code == 200
    assert await portal_pool.fetchval("SELECT count(*) FROM auth_sessions") == 0


async def test_a_deregister_deadlocked_with_the_sync_executor_is_tried_again(
    db_session, portal_pool, prepared_engine, caplog
):
    """The executor locks a job and then needs the users row for its run; the
    deregister holds that row and waits for the job, which its delete of the
    NTUST account cascades to. Postgres aborts the deregister, and the retry
    reports what it deleted, the executor's log row too."""
    user = await _old_rows(db_session)
    job_id = await db_session.scalar(select(SyncJob.id).where(SyncJob.user_id == user.id))
    factory = build_session_factory(prepared_engine)
    caplog.set_level(logging.WARNING, logger=deregister_route.__name__)

    async with portal_pool.acquire() as executor, executor.transaction():
        # So that the deregister, waiting first, is the one Postgres aborts.
        await executor.execute("SET LOCAL deadlock_timeout = '30s'")
        await executor.execute("SELECT 1 FROM sync_jobs WHERE id = $1 FOR UPDATE", job_id)
        deregistering = _deregister(portal_pool)
        await _blocked_by(deregistering, factory, await executor.fetchval("SELECT pg_backend_pid()"))
        await executor.execute(
            "INSERT INTO sync_runs (sync_job_id, user_id) VALUES ($1, $2)", job_id, user.id
        )
        await executor.execute(
            "INSERT INTO sync_log_entries (user_id, source, message) VALUES ($1, 's', 'm')",
            user.id,
        )

    response = await deregistering
    assert response.status_code == 200
    assert json.loads(response.body)["deleted_counts"]["sync_log_entries"] == 2
    assert "deadlock" in caplog.text
    assert await portal_pool.fetchval("SELECT count(*) FROM sync_runs") == 0


async def test_a_sign_in_writes_the_users_row_after_the_account_lock(
    client, prepared_engine
):
    """Reactivating a deleted account, the sign-in wrote the users row before
    it took the NTUST account, the other way round from a deregister."""
    user_id = uuid.UUID((await do_login(client))["user"]["id"])
    factory = build_session_factory(prepared_engine)
    async with factory() as session:
        await session.execute(update(User).where(User.id == user_id).values(deleted_at=func.now()))
        await session.commit()

    async with prepared_engine.connect() as account_lock:
        await account_lock.execute(
            text("SELECT 1 FROM external_accounts WHERE user_id = :u FOR UPDATE"), {"u": user_id}
        )
        signing_in = asyncio.create_task(do_login(client))
        await _blocked_by(
            signing_in, factory, await account_lock.scalar(text("SELECT pg_backend_pid()"))
        )
        await account_lock.execute(
            text("SELECT 1 FROM users WHERE id = :u FOR UPDATE NOWAIT"), {"u": user_id}
        )
        await account_lock.rollback()

    await signing_in



def _cascade_tables() -> set[str]:
    """The tables `ON DELETE CASCADE` reaches from `users`, as the models
    declare them."""
    reached, frontier = {"users"}, ["users"]
    while frontier:
        parent = frontier.pop()
        for table in Base.metadata.sorted_tables:
            for fk in table.foreign_keys:
                cascades = fk.ondelete == "CASCADE" and fk.column.table.name == parent
                if cascades and table.name not in reached:
                    reached.add(table.name)
                    frontier.append(table.name)
    return reached


async def _counts(pool, tables) -> dict[str, int]:
    return {t: await pool.fetchval(f"SELECT count(*) FROM {t}") for t in tables}


async def test_the_preview_lists_every_table_the_deletion_empties(db_session, portal_pool):
    user = await _old_rows(db_session)
    phone = await db_session.scalar(select(UserDevice).where(UserDevice.user_id == user.id))
    db_session.add_all(
        [
            DevicePushToken(
                device_id=phone.id, provider="apns", token_kind="standard",
                token_hash="h", token_value="tok",
            ),
            DeviceActiveDay(
                device_id=phone.id, day=date(2026, 6, 1),
                first_at=datetime(2026, 6, 1, tzinfo=UTC), last_at=datetime(2026, 6, 1, tzinfo=UTC),
            ),
            DeviceRegistration(
                device_id="anon-1", user_id="u-anon-1", platform="apple", device_class="iphone",
                pts_token_hex="", bundle_id="", attrs_type="", apns_env="",
                linked_user_id=user.id,
            ),
        ]
    )
    await db_session.commit()
    tables = _cascade_tables()

    preview = await _preview(portal_pool)
    before = await _counts(portal_pool, tables)
    await _deregister_previewed(portal_pool, preview["preview_id"])
    after = await _counts(portal_pool, tables)

    assert set(preview["deleted_counts"]) == tables
    assert preview["deleted_counts"] == {t: before[t] - after[t] for t in tables}
    assert preview["detached_counts"] == {"device_registrations.linked_user_id": 1}
    assert await portal_pool.fetchval(
        "SELECT linked_user_id IS NULL FROM device_registrations WHERE device_id = 'anon-1'"
    )


@pytest_asyncio.fixture(loop_scope="session")
async def extra_table(portal_pool):
    made = []

    async def create(name: str, columns: str) -> None:
        await portal_pool.execute(f"CREATE TABLE {name} ({columns})")
        made.append(name)

    yield create
    for name in reversed(made):
        await portal_pool.execute(f"DROP TABLE IF EXISTS {name}")


async def test_a_deletion_the_database_would_refuse_fails_the_preview(
    db_session, portal_pool, extra_table
):
    await extra_table("refuses_deletion", "user_id uuid REFERENCES users ON DELETE RESTRICT")
    user = await _old_rows(db_session)
    await portal_pool.execute("INSERT INTO refuses_deletion VALUES ($1)", user.id)

    response = await preview_student(PreviewRequest(student_id="b1"), _REQUEST, pool=portal_pool)

    assert (response.status_code, json.loads(response.body)["error"]) == (500, "count_failed")
    assert await portal_pool.fetchval("SELECT count(*) FROM admin_previews") == 0


async def test_a_count_that_fails_fails_the_preview(db_session, portal_pool, monkeypatch):
    await _old_rows(db_session)
    monkeypatch.setattr(deregister_route, "_FOREIGN_KEYS", "SELECT * FROM no_such_catalog")

    response = await preview_student(PreviewRequest(student_id="b1"), _REQUEST, pool=portal_pool)

    assert (response.status_code, json.loads(response.body)["error"]) == (500, "count_failed")
    assert await portal_pool.fetchval("SELECT count(*) FROM admin_previews") == 0


async def test_a_cascade_in_a_cycle_fails_the_preview(db_session, portal_pool, extra_table):
    await extra_table(
        "cascades_in_a_cycle",
        "id uuid PRIMARY KEY, user_id uuid REFERENCES users ON DELETE CASCADE,"
        " parent_id uuid REFERENCES cascades_in_a_cycle ON DELETE CASCADE",
    )
    await _old_rows(db_session)

    response = await preview_student(PreviewRequest(student_id="b1"), _REQUEST, pool=portal_pool)

    assert (response.status_code, json.loads(response.body)["error"]) == (500, "count_failed")


async def test_a_row_kept_with_its_cascade_column_null_counts_as_unlinked(
    db_session, portal_pool, extra_table
):
    await extra_table(
        "half_linked",
        "owner_id uuid REFERENCES users ON DELETE CASCADE,"
        " seen_by uuid REFERENCES users ON DELETE SET NULL",
    )
    user = await _old_rows(db_session)
    await portal_pool.execute("INSERT INTO half_linked VALUES (NULL, $1)", user.id)

    preview = await _preview(portal_pool)

    assert preview["detached_counts"] == {"half_linked.seen_by": 1}


async def _times_out(conn, user_id):
    # As the portal pool's command_timeout ends a statement.
    await conn.execute("SELECT pg_sleep(5)", timeout=0.05)


async def test_a_count_that_outlasts_the_pool_timeout_fails_the_preview(
    db_session, portal_pool, monkeypatch
):
    await _old_rows(db_session)
    monkeypatch.setattr(deregister_route, "_impact", _times_out)

    response = await preview_student(PreviewRequest(student_id="b1"), _REQUEST, pool=portal_pool)

    assert (response.status_code, json.loads(response.body)["error"]) == (500, "count_failed")
    assert await portal_pool.fetchval("SELECT count(*) FROM admin_previews") == 0


async def test_a_deregister_that_outlasts_the_pool_timeout_deletes_nothing(
    db_session, portal_pool, monkeypatch
):
    await _old_rows(db_session)
    preview = await _preview(portal_pool)
    monkeypatch.setattr(deregister_route, "_impact", _times_out)

    response = await _deregister_previewed(portal_pool, preview["preview_id"])

    assert (response.status_code, json.loads(response.body)["error"]) == (504, "timed_out")
    assert await portal_pool.fetchval("SELECT count(*) FROM users") == 1
    assert await portal_pool.fetchval("SELECT result FROM admin_previews") is None


async def test_a_blank_student_id_is_refused(db_session, portal_pool):
    await _old_rows(db_session)
    preview = await _preview(portal_pool)

    responses = [
        await preview_student(PreviewRequest(student_id="  "), _REQUEST, pool=portal_pool),
        await _deregister_previewed(portal_pool, preview["preview_id"], student_id="  "),
    ]

    assert [(r.status_code, json.loads(r.body)["error"]) for r in responses] == [
        (400, "student_id_required"), (400, "student_id_required"),
    ]
    assert await portal_pool.fetchval("SELECT count(*) FROM users") == 1


def test_a_student_id_is_trimmed_before_its_length_is_checked() -> None:
    padded = f"  {'B' * 64}  "

    assert PreviewRequest(student_id=padded).student_id == "B" * 64


async def test_two_deregisters_of_one_preview_at_once_delete_it_once(
    db_session, portal_pool, prepared_engine
):
    await _old_rows(db_session)
    preview_id = (await _preview(portal_pool))["preview_id"]
    factory = build_session_factory(prepared_engine)

    async with factory() as holder:
        await holder.execute(
            text("SELECT 1 FROM admin_previews WHERE id = :id FOR UPDATE"),
            {"id": uuid.UUID(preview_id)},
        )
        both = [
            asyncio.create_task(_deregister_previewed(portal_pool, preview_id))
            for _ in range(2)
        ]
        await _waiting_on_locks(factory, 2)
        await holder.rollback()
    first, second = await asyncio.gather(*both)

    assert (first.status_code, second.status_code) == (200, 200)
    assert json.loads(first.body) == json.loads(second.body)
    assert await portal_pool.fetchval(
        "SELECT count(*) FROM admin_audit_log WHERE action = 'user.deregister'"
    ) == 1


async def test_a_used_preview_keeps_counts_and_no_device_or_account(db_session, portal_pool):
    user = await _old_rows(db_session)
    preview = await _preview(portal_pool)

    report = json.loads((await _deregister_previewed(portal_pool, preview["preview_id"])).body)

    kept = await portal_pool.fetchval("SELECT result::text FROM admin_previews")
    assert report["devices"] == len(preview["devices"]) == 1
    assert "user_id" not in report
    for identifier in (str(user.id), preview["devices"][0]["device_id"], "iphone-1"):
        assert identifier not in kept


async def test_the_lookup_lists_receipts_beside_a_new_account_with_the_id(
    db_session, portal_pool
):
    await _old_rows(db_session)
    preview = await _preview(portal_pool)
    await _deregister_previewed(portal_pool, preview["preview_id"])
    db_session.add(User(student_id="B1"))
    await db_session.commit()

    found = json.loads(
        (await lookup_students(LookupRequest(q="b1"), _REQUEST, pool=portal_pool)).body
    )

    assert [s["student_id"] for s in found["students"]] == ["B1"]
    assert [r["receipt"] for r in found["deregistered"]] == [preview["preview_id"]]


async def test_a_count_that_fails_during_the_deregister_deletes_nothing(
    db_session, portal_pool, extra_table
):
    await extra_table("refuses_deletion", "user_id uuid REFERENCES users ON DELETE RESTRICT")
    user = await _old_rows(db_session)
    preview = await _preview(portal_pool)
    await portal_pool.execute("INSERT INTO refuses_deletion VALUES ($1)", user.id)

    response = await _deregister_previewed(portal_pool, preview["preview_id"])

    assert (response.status_code, json.loads(response.body)["error"]) == (500, "count_failed")
    assert await portal_pool.fetchval("SELECT count(*) FROM users") == 1


async def test_a_deregister_of_an_account_deleted_meanwhile_deletes_nothing(
    db_session, portal_pool, prepared_engine
):
    user = await _old_rows(db_session)
    second = (await _preview(portal_pool))["preview_id"]
    factory = build_session_factory(prepared_engine)

    async with portal_pool.acquire() as first, first.transaction():
        await first.execute("DELETE FROM users WHERE id = $1", user.id)
        racing = asyncio.create_task(_deregister_previewed(portal_pool, second))
        await _blocked_by(racing, factory, await first.fetchval("SELECT pg_backend_pid()"))
    response = await racing

    assert (response.status_code, json.loads(response.body)["error"]) == (404, "user_not_found")
    assert await portal_pool.fetchval(
        "SELECT count(*) FROM admin_audit_log WHERE action = 'user.deregister'"
    ) == 0
    assert await portal_pool.fetchval("SELECT result FROM admin_previews") is None


async def test_a_deregister_runs_only_on_a_fresh_preview_of_the_typed_student(
    db_session, portal_pool
):
    await _old_rows(db_session)
    db_session.add(User(student_id="B2"))
    await db_session.commit()
    preview_id = (await _preview(portal_pool))["preview_id"]
    expired_id = (await _preview(portal_pool))["preview_id"]
    await portal_pool.execute(
        "UPDATE admin_previews SET expires_at = now() - interval '1 second' WHERE id = $1",
        uuid.UUID(expired_id),
    )

    refused = [
        await _deregister_previewed(portal_pool, uuid.uuid4()),
        await _deregister_previewed(portal_pool, expired_id),
        await _deregister_previewed(portal_pool, preview_id, student_id="b2"),
    ]
    kept = await portal_pool.fetchval("SELECT count(*) FROM users")
    first = await _deregister_previewed(portal_pool, preview_id)

    assert [json.loads(r.body)["error"] for r in refused] == [
        "preview_not_found", "preview_expired", "student_id_mismatch",
    ]
    assert [r.status_code for r in refused] == [404, 410, 409]
    assert kept == 2
    assert first.status_code == 200
    assert await portal_pool.fetchval("SELECT student_id FROM users") == "B2"


async def test_a_repeat_naming_the_same_student_answers_with_the_first_report(
    db_session, portal_pool
):
    await _old_rows(db_session)
    db_session.add(User(student_id="B2"))
    await db_session.commit()
    preview_id = (await _preview(portal_pool))["preview_id"]

    first = await _deregister_previewed(portal_pool, preview_id)
    again = await _deregister_previewed(portal_pool, preview_id, student_id=" b1 ")
    other = await _deregister_previewed(portal_pool, preview_id, student_id="b2")

    assert (first.status_code, again.status_code) == (200, 200)
    assert json.loads(again.body) == json.loads(first.body)
    assert json.loads(first.body)["deleted_counts"]["users"] == 1
    assert (other.status_code, json.loads(other.body)["error"]) == (409, "preview_used")
    assert await portal_pool.fetchval(
        "SELECT count(*) FROM admin_audit_log WHERE action = 'user.deregister'"
    ) == 1
    assert await portal_pool.fetchval("SELECT student_id FROM users") == "B2"


@pytest.mark.parametrize(
    "reason", ["", "  ", "two\nlines", "two lines", "nul\x00", "B1 asked by mail", "b1 asked"]
)
def test_a_deregister_takes_a_one_line_reason_without_the_student_id(reason) -> None:
    with pytest.raises(ValidationError):
        DeregisterRequest(preview_id=uuid.uuid4(), student_id="b1", reason=reason)


@pytest.mark.parametrize("reason", ["本人　要求", "family \U0001f468\u200d\U0001f469\u200d\U0001f467 trip"])
def test_a_reason_takes_what_the_portals_reason_rule_keeps(reason) -> None:
    """The rule of portal/app/operator_text.py, which the dialog checks too."""
    body = DeregisterRequest(preview_id=uuid.uuid4(), student_id="b1", reason=f" {reason} ")

    assert body.reason == reason


async def test_the_audit_keeps_a_reference_and_a_receipt_in_place_of_the_student_id(
    db_session, portal_pool
):
    typed = "m11215Kx042"
    await _old_rows(db_session, typed.upper())
    preview = await _preview(portal_pool, typed)

    await _deregister_previewed(portal_pool, preview["preview_id"], typed)

    row = await portal_pool.fetchrow(
        "SELECT detail FROM admin_audit_log WHERE action = 'user.deregister'"
    )
    kept = await portal_pool.fetchval("SELECT result::text FROM admin_previews")
    found = json.loads(
        (await lookup_students(LookupRequest(q=f" {typed} "), _REQUEST, pool=portal_pool)).body
    )
    detail = json.loads(row["detail"])
    assert detail["reference"] == deregister_reference("development", typed.upper())
    assert detail["receipt"] == preview["preview_id"]
    assert detail["deleted_counts"] == preview["deleted_counts"]
    assert detail["reason"] == "Asked to"
    assert typed.upper() not in row["detail"].upper()
    assert typed.upper() not in kept.upper()
    assert found["students"] == []
    assert [r["receipt"] for r in found["deregistered"]] == [preview["preview_id"]]


async def test_a_production_portal_without_its_key_does_not_deregister(db_session, portal_pool):
    await _old_rows(db_session)
    production = SimpleNamespace(
        state=_REQUEST.state,
        app=SimpleNamespace(state=SimpleNamespace(settings=PortalSettings(env="production"))),
    )

    response = await preview_student(PreviewRequest(student_id="b1"), production, pool=portal_pool)

    assert (response.status_code, json.loads(response.body)["error"]) == (
        503, "reference_key_missing"
    )
