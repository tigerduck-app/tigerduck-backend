"""Deregistering the devices that are gone (`server/auth/retirement.py`)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text, update

from server.admin_audit import AdminAuditLog
from server.auth import service
from server.auth.models import (
    AdminSyncOverride,
    AuthSession,
    DevicePushToken,
    ExternalAccount,
    ExternalAccountCredential,
    User,
    UserDevice,
)
from server.auth.retirement import SYSTEM_ACTOR, retire_dead_devices
from server.db import build_session_factory
from server.models import DeviceRegistration
from server.scheduler.runtime import build_scheduler
from server.tests.test_auth_login import LOGIN_BODY, allow_moodle

pytestmark = pytest.mark.asyncio(loop_scope="session")

DAY = timedelta(days=1)
NOW = datetime.now(UTC)
LIVE = {"issued_at": NOW - DAY, "expires_at": NOW + 89 * DAY}
EXPIRED = {"issued_at": NOW - 100 * DAY, "expires_at": NOW - 10 * DAY}
REVOKED = {
    "issued_at": NOW - 10 * DAY,
    "expires_at": NOW + 80 * DAY,
    "revoked_at": NOW - 9 * DAY,
    "revoked_reason": "admin_revoked",
}


async def _device(
    session,
    label: str,
    *,
    user: User | None = None,
    seen_ago: timedelta | None = 8 * DAY,
    sessions: tuple[dict, ...] = (),
    pushed_ago: timedelta | None = None,
    announced_ago: timedelta | None = None,
) -> UserDevice:
    """A device of `user` (one of its own by default) last seen `seen_ago`
    before now, holding `sessions`, an active standard token and a Live
    Activity token, an already dropped token, and an anonymous announce
    `announced_ago` before now (None for none)."""
    if user is None:
        user = User()
        session.add(user)
        await session.flush()
    device = UserDevice(
        user_id=user.id,
        client_device_id=label,
        platform="ios",
        last_seen_at=None if seen_ago is None else NOW - seen_ago,
    )
    session.add(device)
    await session.flush()
    for index, values in enumerate(sessions):
        session.add(
            AuthSession(
                user_id=user.id,
                device_id=device.id,
                refresh_token_hash=f"{label}-{index}",
                **values,
            )
        )
    for kind, status in (
        ("standard", "active"),
        ("push_to_start", "active"),
        ("standard", "invalidated"),
    ):
        session.add(
            DevicePushToken(
                device_id=device.id,
                provider="apns",
                token_kind=kind,
                token_hash=f"{label}-{kind}-{status}",
                token_value=f"tok-{label}",
                status=status,
                last_success_at=(
                    None if pushed_ago is None or kind != "standard" else NOW - pushed_ago
                ),
            )
        )
    if announced_ago is not None:
        session.add(
            DeviceRegistration(
                device_id=label,
                user_id=f"anon-{label}",
                pts_token_hex="",
                bundle_id="",
                attrs_type="",
                apns_env="",
                updated_at=NOW - announced_ago,
            )
        )
    await session.commit()
    return device


async def _token_statuses(session, device: UserDevice) -> list[tuple[int, str]]:
    return (
        await session.execute(
            select(DevicePushToken.id, DevicePushToken.status)
            .where(DevicePushToken.device_id == device.id)
            .order_by(DevicePushToken.id)
        )
    ).all()


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"seen_ago": None},
        {"sessions": (EXPIRED,)},
        {"sessions": (REVOKED,)},
        {"sessions": (EXPIRED, REVOKED), "pushed_ago": 8 * DAY, "announced_ago": 8 * DAY},
    ],
    ids=["no-session", "never-seen", "expired-session", "revoked-session", "all-old"],
)
async def test_a_device_silent_for_a_week_without_a_live_session_is_deregistered(
    db_session, prepared_engine, fields
):
    device = await _device(db_session, "iphone-1", **fields)
    tokens = await _token_statuses(db_session, device)
    db_session.add(AdminSyncOverride(
        user_id=device.user_id, device_id=device.id, switch="cloud_sync", value=False,
        app_value_before=True, created_by="ops",
    ))
    await db_session.commit()
    factory = build_session_factory(prepared_engine)

    assert await retire_dead_devices(factory, now=NOW) == 1

    await db_session.refresh(device)
    assert device.deleted_at == NOW
    # A later sign-in on it starts from the app's own switches.
    released = (await db_session.execute(select(AdminSyncOverride.released_by))).scalars().all()
    assert released == ["signed_out"]
    assert [status for _, status in await _token_statuses(db_session, device)] == [
        "invalidated"
    ] * 3
    audit = (await db_session.execute(select(AdminAuditLog))).scalar_one()
    assert (
        audit.actor,
        audit.action,
        audit.target_user_id,
        audit.target_device_id,
        audit.detail,
    ) == (
        SYSTEM_ACTOR,
        "device.deregister",
        device.user_id,
        device.id,
        {"invalidated_token_ids": [token_id for token_id, _ in tokens[:2]]},
    )
    # Deregistered once: the next day's run finds nothing.
    assert await retire_dead_devices(factory, now=NOW + DAY) == 0
    assert len((await db_session.execute(select(AdminAuditLog))).all()) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"seen_ago": timedelta(0), "sessions": (LIVE,)},
        {"seen_ago": 30 * DAY, "sessions": (EXPIRED, LIVE)},
        {"seen_ago": 6 * DAY, "sessions": (EXPIRED,)},
        {"sessions": (REVOKED,), "announced_ago": 6 * DAY},
        {"sessions": (EXPIRED,), "pushed_ago": 6 * DAY},
    ],
    ids=[
        "signed-in-just-now-no-push",
        "live-session-unused-for-a-month",
        "seen-6-days-ago",
        "app-launched-6-days-ago",
        "push-taken-6-days-ago",
    ],
)
async def test_a_device_in_use_is_kept(db_session, prepared_engine, fields):
    """A live session can still bring the device back by itself; an announce
    or an accepted push says the app is still there, and the session reauth
    push (`server/push/session_reauth.py`) needs both the device and its
    token."""
    device = await _device(db_session, "iphone-1", **fields)

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 0

    await db_session.refresh(device)
    assert device.deleted_at is None
    assert [status for _, status in await _token_statuses(db_session, device)] == [
        "active",
        "active",
        "invalidated",
    ]
    assert (await db_session.execute(select(AdminAuditLog))).first() is None


async def test_an_announce_for_another_student_keeps_nothing(db_session, prepared_engine):
    """The phone is linked to its next student, and no register signed the
    one before out."""
    before = await _device(db_session, "iphone-1", sessions=(EXPIRED,), announced_ago=DAY)
    after = User()
    db_session.add(after)
    await db_session.flush()
    (await db_session.get(DeviceRegistration, "iphone-1")).linked_user_id = after.id
    await db_session.commit()

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 1

    await db_session.refresh(before)
    assert before.deleted_at == NOW


async def test_only_the_dead_device_of_a_user_is_deregistered(db_session, prepared_engine):
    fresh = await _device(db_session, "iphone-1", seen_ago=DAY, sessions=(LIVE,))
    user = await db_session.get(User, fresh.user_id)
    dead = await _device(db_session, "ipad-1", user=user, sessions=(EXPIRED,))

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 1

    await db_session.refresh(fresh)
    await db_session.refresh(dead)
    assert (fresh.deleted_at, dead.deleted_at) == (None, NOW)


async def _store_moodle_token(session, user_id) -> None:
    account = ExternalAccount(
        user_id=user_id, provider="ntust_sso", external_user_id=f"b-{user_id}"
    )
    session.add(account)
    await session.flush()
    session.add(
        ExternalAccountCredential(
            external_account_id=account.id,
            encryption_key_id="v1",
            ciphertext=b"c",
            nonce=b"n",
            aad="a",
        )
    )
    await session.commit()


async def _stored_moodle_tokens(session) -> int:
    return len((await session.execute(select(ExternalAccountCredential.external_account_id))).all())


async def test_retiring_the_last_device_forgets_the_moodle_token(db_session, prepared_engine):
    """As a sign-out does (`forget_credentials_once_signed_out`): a student who
    uninstalled without signing out has no device left once it is retired, and
    the privacy policy says the token goes when no device is signed in."""
    device = await _device(db_session, "iphone-1", sessions=(EXPIRED,))
    await _store_moodle_token(db_session, device.user_id)

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 1

    assert await _stored_moodle_tokens(db_session) == 0


async def test_retiring_one_of_two_devices_keeps_the_moodle_token(db_session, prepared_engine):
    fresh = await _device(db_session, "iphone-1", seen_ago=DAY, sessions=(LIVE,))
    user = await db_session.get(User, fresh.user_id)
    await _device(db_session, "ipad-1", user=user, sessions=(EXPIRED,))
    await _store_moodle_token(db_session, user.id)

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 1

    assert await _stored_moodle_tokens(db_session) == 1


async def test_retiring_all_of_a_students_devices_in_one_run_forgets_the_token(
    db_session, prepared_engine
):
    phone = await _device(db_session, "iphone-1", sessions=(EXPIRED,))
    user = await db_session.get(User, phone.user_id)
    await _device(db_session, "ipad-1", user=user, seen_ago=None, sessions=(EXPIRED,))
    await _store_moodle_token(db_session, user.id)

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 2

    assert await _stored_moodle_tokens(db_session) == 0


async def test_a_revoked_session_not_yet_run_out_keeps_the_token(
    db_session, prepared_engine
):
    """Its refresh token can still be rotated (`_handle_revoked_reuse`), which
    would bring the device back with the token gone."""
    device = await _device(db_session, "iphone-1", sessions=(REVOKED,))
    await _store_moodle_token(db_session, device.user_id)

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 1

    assert await _stored_moodle_tokens(db_session) == 1


async def test_a_device_seen_lately_keeps_the_token_though_its_session_ran_out(
    db_session, prepared_engine
):
    """The token goes with the last device, not the last live session."""
    recent = await _device(db_session, "iphone-1", seen_ago=DAY, sessions=(EXPIRED,))
    user = await db_session.get(User, recent.user_id)
    await _device(db_session, "ipad-1", user=user, sessions=(EXPIRED,))
    await _store_moodle_token(db_session, user.id)

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 1

    assert await _stored_moodle_tokens(db_session) == 1


async def test_the_job_forgets_the_token_of_a_student_already_without_devices(
    db_session, prepared_engine
):
    """A student whose last device was retired before the job forgot tokens,
    or deregistered some other way, loses it on the next run."""
    device = await _device(db_session, "iphone-1", sessions=(EXPIRED,))
    device.deleted_at = NOW - 3 * DAY
    await db_session.commit()
    await _store_moodle_token(db_session, device.user_id)

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 0

    assert await _stored_moodle_tokens(db_session) == 0


async def test_a_session_ended_lately_keeps_the_token_for_a_day(
    db_session, prepared_engine
):
    """A refresh may still be going on from a session that just ran out."""
    device = await _device(
        db_session,
        "iphone-1",
        sessions=({"issued_at": NOW - 90 * DAY, "expires_at": NOW - timedelta(hours=2)},),
    )
    await _store_moodle_token(db_session, device.user_id)
    factory = build_session_factory(prepared_engine)

    assert await retire_dead_devices(factory, now=NOW) == 1
    assert await _stored_moodle_tokens(db_session) == 1

    assert await retire_dead_devices(factory, now=NOW + DAY) == 0
    assert await _stored_moodle_tokens(db_session) == 0


async def test_a_live_session_keeps_the_token_of_a_student_without_devices(
    db_session, prepared_engine
):
    """A session still live can bring its device back, so the student is not
    signed out yet."""
    device = await _device(db_session, "iphone-1", sessions=(LIVE,))
    device.deleted_at = NOW - 3 * DAY
    await db_session.commit()
    await _store_moodle_token(db_session, device.user_id)

    assert await retire_dead_devices(build_session_factory(prepared_engine), now=NOW) == 0

    assert await _stored_moodle_tokens(db_session) == 1


async def test_a_refresh_racing_the_job_keeps_the_token(client, monkeypatch) -> None:
    """The refresh passed its expiry check just before the session ran out,
    and the job ran then: it may retire the device, which the refreshed
    session brings back, but the session ended a minute ago, so the token
    stays. Forgetting it then would leave the student signed in with none."""
    allow_moodle(client)
    login = await client.post("/v3/auth/login", json=LOGIN_BODY)
    assert login.status_code == 200
    factory = build_session_factory(client.app.state.engine)
    now = datetime.now(UTC)
    async with factory() as session:
        await session.execute(update(UserDevice).values(last_seen_at=now - 8 * DAY))
        await session.execute(
            update(AuthSession).values(
                issued_at=now - 89 * DAY, expires_at=now + timedelta(minutes=1)
            )
        )
        await session.commit()
    rotate = service._rotate
    retiring: list[asyncio.Task] = []

    async def racing_rotate(session, settings, old, rotated_at):
        # Past the old session's end: only the refresh's lock keeps the job out.
        later = now + timedelta(minutes=2)
        retiring.append(asyncio.create_task(retire_dead_devices(factory, now=later)))
        await _done_or_waiting_on_a_lock(retiring[0], factory)
        return await rotate(session, settings, old, rotated_at)

    monkeypatch.setattr(service, "_rotate", racing_rotate)
    refreshed = await client.post(
        "/v3/auth/refresh", json={"refresh_token": login.json()["refresh_token"]}
    )
    assert refreshed.status_code == 200

    # It did run while the refresh was paused, and retired the device then.
    assert await retiring[0] == 1
    async with factory() as session:
        assert await _stored_moodle_tokens(session) == 1


async def test_signing_in_brings_a_deregistered_device_back(client) -> None:
    allow_moodle(client)
    assert (await client.post("/v3/auth/login", json=LOGIN_BODY)).status_code == 200
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        await session.execute(update(UserDevice).values(last_seen_at=NOW - 8 * DAY))
        await session.execute(update(AuthSession).values(**EXPIRED))
        await session.commit()
    assert await retire_dead_devices(factory, now=NOW) == 1

    assert (await client.post("/v3/auth/login", json=LOGIN_BODY)).status_code == 200

    async with factory() as session:
        device = (await session.execute(select(UserDevice))).scalar_one()
        assert device.deleted_at is None
    assert await retire_dead_devices(factory) == 0


async def _done_or_waiting_on_a_lock(task: asyncio.Task, factory) -> None:
    async with asyncio.timeout(10), factory() as session:
        while not task.done():
            waiting = await session.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
            # pg_stat_activity holds still for the length of a transaction.
            await session.rollback()
            if waiting:
                return
            await asyncio.sleep(0.01)


async def test_a_sign_in_racing_the_job_keeps_its_device(client, monkeypatch) -> None:
    """The job runs once the sign-in has read its device. Not waiting for the
    account lock the sign-in holds, it deregistered the device, and the
    sign-in, which had read the row as not deleted, wrote only the columns it
    changed: the device stayed deleted, its push token dropped."""
    allow_moodle(client)
    assert (await client.post("/v3/auth/login", json=LOGIN_BODY)).status_code == 200
    factory = build_session_factory(client.app.state.engine)
    now = datetime.now(UTC)
    async with factory() as session:
        device = (await session.execute(select(UserDevice))).scalar_one()
        session.add(
            DevicePushToken(
                device_id=device.id,
                provider="apns",
                token_kind="standard",
                token_hash="hash-iphone",
                token_value="tok-iphone",
            )
        )
        await session.execute(update(UserDevice).values(last_seen_at=now - 8 * DAY))
        await session.execute(
            update(AuthSession).values(
                issued_at=now - 100 * DAY, expires_at=now - 10 * DAY
            )
        )
        await session.commit()
    upsert_device = service._upsert_device
    retiring: list[asyncio.Task] = []

    async def racing_upsert_device(session, *, user, info, now):
        await session.execute(select(UserDevice).where(UserDevice.user_id == user.id))
        retiring.append(asyncio.create_task(retire_dead_devices(factory)))
        await _done_or_waiting_on_a_lock(retiring[0], factory)
        return await upsert_device(session, user=user, info=info, now=now)

    monkeypatch.setattr(service, "_upsert_device", racing_upsert_device)
    assert (await client.post("/v3/auth/login", json=LOGIN_BODY)).status_code == 200

    assert await retiring[0] == 0
    async with factory() as session:
        device = (await session.execute(select(UserDevice))).scalar_one()
        statuses = (await session.execute(select(DevicePushToken.status))).scalars()
        assert (device.deleted_at, list(statuses)) == (None, ["active"])


async def test_the_job_runs_at_four_in_the_morning_at_school(test_settings) -> None:
    """At a wall-clock time: an interval would start over at every deploy."""
    scheduler = build_scheduler(object(), object(), test_settings, llm=object())
    scheduler.start(paused=True)
    try:
        started = datetime.now(UTC)
        run_at = scheduler.get_job("device_retirement").next_run_time
    finally:
        scheduler.shutdown(wait=False)
    local = run_at.astimezone(ZoneInfo("Asia/Taipei"))
    assert (local.hour, local.minute, local.second) == (4, 0, 0)
    assert timedelta(0) < run_at - started <= DAY
