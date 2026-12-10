"""Pruning auth_sessions past their expiry, and the newest session of a
device, which the session reauth scan reads for longer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update

from server.auth.models import AuthSession, DeviceActiveDay, User, UserDevice
from server.auth.retention import prune_expired_sessions
from server.config import Settings
from server.db import build_session_factory
from server.push.session_reauth import GIVE_UP_AFTER, sessionless_devices
from server.tests.test_auth_refresh import _refresh, do_login
from server.tests.test_session_reauth_push import _device

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)
GONE, KEPT = NOW - timedelta(days=8), NOW - timedelta(days=6)
# Past the reauth scan's window too.
FORGOTTEN = NOW - GIVE_UP_AFTER - timedelta(days=1)
DAY = datetime(2026, 6, 1, tzinfo=UTC)


def _session(device: UserDevice, name: str, *, issued: datetime, expires: datetime, **more):
    return AuthSession(
        user_id=device.user_id,
        device_id=device.id,
        refresh_token_hash=name,
        issued_at=issued,
        created_at=issued,
        expires_at=expires,
        **more,
    )


async def test_sessions_a_week_past_expiry_go_and_leave_the_active_days(
    db_session, prepared_engine
) -> None:
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    phone = UserDevice(user_id=user.id, client_device_id="iphone-1", platform="ios")
    db_session.add(phone)
    await db_session.flush()
    rival = _session(phone, "rival", issued=DAY, expires=NOW + timedelta(days=60))
    db_session.add(rival)
    await db_session.flush()
    db_session.add_all(
        [
            _session(phone, "rotated", issued=DAY + timedelta(hours=9), expires=GONE,
                     revoked_at=DAY, revoked_reason="rotated"),
            _session(phone, "abandoned", issued=DAY + timedelta(hours=20), expires=GONE),
            _session(phone, "next day", issued=DAY + timedelta(days=1), expires=GONE),
            _session(phone, "in a ring", issued=DAY + timedelta(hours=12), expires=GONE,
                     replaced_by_session_id=rival.id),
            _session(phone, "lately expired", issued=DAY, expires=KEPT),
            _session(phone, "live", issued=NOW, expires=NOW + timedelta(days=90)),
            DeviceActiveDay(device_id=phone.id, day=DAY.date(),
                            first_at=DAY + timedelta(hours=10), last_at=DAY + timedelta(hours=11)),
        ]
    )
    await db_session.commit()

    deleted = await prune_expired_sessions(build_session_factory(prepared_engine), Settings())

    assert deleted == 3
    left = (await db_session.execute(select(AuthSession.refresh_token_hash))).scalars()
    assert sorted(left) == ["in a ring", "lately expired", "live", "rival"]
    days = (
        await db_session.execute(
            select(DeviceActiveDay.day, DeviceActiveDay.first_at, DeviceActiveDay.last_at)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert [tuple(day) for day in days] == [
        (DAY.date(), DAY + timedelta(hours=10), DAY + timedelta(hours=11))
    ]


async def test_a_device_keeps_its_newest_session_while_the_reauth_scan_reads_it(
    db_session, prepared_engine
) -> None:
    asked = await _device(
        db_session, "asked", sessions=[{"issued_at": GONE - timedelta(days=90), "expires_at": GONE}]
    )
    forgotten = await _device(
        db_session,
        "forgotten",
        sessions=[{"issued_at": FORGOTTEN - timedelta(days=90), "expires_at": FORGOTTEN}],
    )
    superseded = await _device(
        db_session,
        "superseded",
        sessions=[
            {"issued_at": GONE - timedelta(days=90), "expires_at": GONE},
            {"issued_at": GONE - timedelta(days=90), "expires_at": GONE,
             "revoked_at": GONE - timedelta(days=80), "revoked_reason": "superseded"},
        ],
    )

    await prune_expired_sessions(build_session_factory(prepared_engine), Settings())

    left = (
        await db_session.execute(
            select(AuthSession.device_id, AuthSession.revoked_reason)
            .order_by(AuthSession.id)
        )
    ).all()
    assert [tuple(row) for row in left] == [(asked.id, None), (superseded.id, None)]
    found = (await db_session.execute(sessionless_devices(NOW))).scalars().all()
    assert sorted(found) == sorted([asked.id, superseded.id])
    assert forgotten.id not in found


async def test_a_pruned_refresh_token_is_refused(client) -> None:
    login = await do_login(client)
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        await session.execute(
            update(AuthSession).values(
                issued_at=FORGOTTEN - timedelta(days=90), expires_at=FORGOTTEN
            )
        )
        await session.commit()

    assert await prune_expired_sessions(factory, Settings()) == 1

    response = await _refresh(client, login["refresh_token"])
    assert response.status_code == 401


async def test_deleting_a_session_finds_the_rows_it_replaced_by_index(
    db_session,
) -> None:
    """The statement replaced_by_session_id's ON DELETE SET NULL runs for each
    deleted session; without the index, it reads the whole table each time."""
    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    plan = (
        await db_session.execute(
            text(
                "EXPLAIN UPDATE ONLY auth_sessions SET replaced_by_session_id = NULL"
                " WHERE :id = replaced_by_session_id"
            ),
            {"id": 1},
        )
    ).scalars()
    assert "idx_auth_sessions_replaced_by" in "\n".join(plan)


async def test_a_replaced_session_goes_two_weeks_after_its_replacement_was_used(
    db_session, prepared_engine
) -> None:
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    phone = UserDevice(user_id=user.id, client_device_id="iphone-1", platform="ios")
    db_session.add(phone)
    await db_session.flush()
    later = NOW + timedelta(days=60)
    long_ago, lately = NOW - timedelta(days=15), NOW - timedelta(days=13)
    used = _session(phone, "used", issued=long_ago, expires=later, first_used_at=long_ago,
                    revoked_at=lately, revoked_reason="rotated")
    unused = _session(phone, "unused", issued=long_ago, expires=later)
    live = _session(phone, "live", issued=NOW, expires=later, first_used_at=NOW)
    db_session.add_all([used, unused, live])
    await db_session.flush()
    used.replaced_by_session_id = live.id
    replaced = dict(issued=long_ago - timedelta(days=1), expires=later, revoked_reason="rotated")
    db_session.add_all(
        [
            _session(phone, "replaced long ago", revoked_at=long_ago,
                     replaced_by_session_id=used.id, **replaced),
            _session(phone, "its successor pruned", revoked_at=long_ago, **replaced),
            _session(phone, "superseded long ago", revoked_at=long_ago,
                     replaced_by_session_id=used.id, **{**replaced, "revoked_reason": "superseded"}),
            _session(phone, "replaced lately", revoked_at=lately,
                     replaced_by_session_id=used.id, **replaced),
            # The client may hold this token and not its successor's.
            _session(phone, "its successor unused", revoked_at=long_ago,
                     replaced_by_session_id=unused.id, **replaced),
            _session(phone, "sent again lately", revoked_at=long_ago, reuse_detected_at=lately,
                     replaced_by_session_id=used.id, **replaced),
            _session(phone, "sent again long ago", revoked_at=long_ago, reuse_detected_at=long_ago,
                     replaced_by_session_id=used.id, **replaced),
            _session(phone, "expired, sent again lately", revoked_at=long_ago, reuse_detected_at=lately,
                     replaced_by_session_id=used.id, **{**replaced, "expires": NOW - timedelta(days=8)}),
            _session(phone, "signed out long ago", revoked_at=long_ago,
                     **{**replaced, "revoked_reason": "logout"}),
        ]
    )
    await db_session.commit()

    deleted = await prune_expired_sessions(build_session_factory(prepared_engine), Settings())

    assert deleted == 4
    left = (await db_session.execute(select(AuthSession.refresh_token_hash))).scalars()
    assert sorted(left) == [
        "expired, sent again lately", "its successor unused", "live", "replaced lately",
        "sent again lately", "signed out long ago", "unused", "used",
    ]


async def test_a_replaced_token_is_unknown_once_pruned_and_one_never_answered_still_rotates(
    client,
) -> None:
    login = await do_login(client)
    used = (await _refresh(client, login["refresh_token"])).json()
    lost = (await _refresh(client, used["refresh_token"])).json()
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        await session.execute(
            update(AuthSession)
            .where(AuthSession.revoked_at.is_not(None))
            .values(revoked_at=NOW - timedelta(days=15))
        )
        await session.commit()

    # The first token's successor was rotated; the second's was never used.
    assert await prune_expired_sessions(factory, Settings()) == 1

    refused = await _refresh(client, login["refresh_token"])
    assert (refused.status_code, refused.json()["detail"]) == (401, "invalid_refresh_token")
    again = await _refresh(client, used["refresh_token"])
    assert again.status_code == 200
    assert again.json()["refresh_token"] != lost["refresh_token"]
