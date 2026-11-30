"""What the backend keeps of the apps per Taipei day: the days a device was
active, written as the backend sees the device (a sign-in, a refresh, a
sync) with the app version, build and channel it has, and how many requests
sent the app version."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select, text

from server.academic_calendar.terms import SCHOOL_TZ
from server.auth.activity import count_version_report, record_active_day
from server.auth.models import DeviceActiveDay, User, UserDevice, VersionReportingDay
from server.db import build_session_factory
from server.tests.test_auth_refresh import LOGIN_BODY, _bearer, _refresh, do_login

pytestmark = pytest.mark.asyncio(loop_scope="session")

DEVICE = LOGIN_BODY["device_info"]


async def _rows(client, *columns) -> list[tuple]:
    async with build_session_factory(client.app.state.engine)() as session:
        return [tuple(row) for row in await session.execute(select(*columns))]


async def _days(client) -> list[tuple]:
    return await _rows(
        client, DeviceActiveDay.day, DeviceActiveDay.first_at, DeviceActiveDay.last_at
    )


async def test_each_sign_in_refresh_and_sync_widens_the_day(client) -> None:
    before = datetime.now(UTC)
    login = await do_login(client)
    [(day, first, last)] = await _days(client)
    assert day == first.astimezone(SCHOOL_TZ).date()
    assert before <= first == last
    refreshed = await _refresh(client, login["refresh_token"])
    assert refreshed.status_code == 200, refreshed.text
    tokens = refreshed.json()
    [(_, still_first, last)] = await _days(client)
    assert (still_first, last > first) == (first, True)

    steps = {
        "revision poll": lambda: client.get("/v3/sync/revision", headers=_bearer(tokens)),
        "full sync": lambda: client.get("/v3/sync/full", headers=_bearer(tokens)),
        "course upload": lambda: client.post(
            "/v3/sync/courses/upload",
            json={"courses": [{"semester": "1141", "course_no": "CS3001301", "course_name": "OS"}]},
            headers=_bearer(tokens),
        ),
        "register": lambda: client.post(
            "/v3/devices/register",
            json={**DEVICE, "app_version": "4.1.0", "app_build": "134"},
            headers=_bearer(tokens),
        ),
        "run now": lambda: client.post(
            "/v3/sync-jobs/run-now?job_type=moodle_assignments", headers=_bearer(tokens)
        ),
    }
    for step, send in steps.items():
        response = await send()
        assert response.status_code == 200, (step, response.text)
        [(_, still_first, later)] = await _days(client)
        assert (still_first, later > last) == (first, True), step
        last = later
    assert await _rows(
        client, DeviceActiveDay.app_version, DeviceActiveDay.app_build, DeviceActiveDay.channel
    ) == [("4.1.0", "134", "apple")]


async def test_requests_are_counted_by_whether_they_send_the_app_version(client) -> None:
    login = await do_login(client)
    for device in (
        {**DEVICE, "client_device_id": "iphone-blank", "app_version": " "},
        {"client_device_id": "pixel", "platform": "android", "app_version": "4.1.0"},
    ):
        response = await client.post("/v3/auth/login", json={**LOGIN_BODY, "device_info": device})
        assert response.status_code == 200, response.text
    response = await client.post(
        "/v3/devices/register", json={**DEVICE, "app_version": "4.1.0"}, headers=_bearer(login)
    )
    assert response.status_code == 200, response.text

    rows = await _rows(
        client,
        VersionReportingDay.day,
        VersionReportingDay.endpoint,
        VersionReportingDay.family,
        VersionReportingDay.missing,
        VersionReportingDay.blank,
        VersionReportingDay.present,
    )
    today = datetime.now(SCHOOL_TZ).date()
    assert sorted(rows) == [
        (today, "auth/login", "android", 0, 0, 1),
        (today, "auth/login", "apple", 1, 1, 0),
        (today, "devices/register", "apple", 0, 0, 1),
    ]


async def test_the_day_keeps_the_build_and_channel_of_the_version(client) -> None:
    login = await do_login(client)

    async def register(client_device_id: str, **fields) -> int:
        response = await client.post(
            "/v3/devices/register",
            json={"client_device_id": client_device_id, "platform": "android", **fields},
            headers=_bearer(login),
        )
        return response.status_code

    assert await register("play", app_version="4.1.0", app_build="31") == 200
    assert await register("fdroid", app_version="4.1.0-fdroid", app_build=" 31 ") == 200
    assert await register("unknown") == 200
    # A build sent as a number is the same build.
    assert await register("number", app_version="4.1.0", app_build=31) == 200
    # A newer version without a build leaves the build unknown.
    assert await register("play", app_version="4.1.1") == 200
    # A blank version is unknown and leaves the day's alone.
    assert await register("play", app_version=" ") == 200
    for build in ("3 1", "é", "1" * 33):
        assert await register("play", app_version="4.1.2", app_build=build) == 422, build
    bad_login = {**LOGIN_BODY, "device_info": {**DEVICE, "app_build": "3 1"}}
    assert (await client.post("/v3/auth/login", json=bad_login)).status_code == 422
    login_with_number = {**LOGIN_BODY, "device_info": {**DEVICE, "app_build": 134}}
    assert (await client.post("/v3/auth/login", json=login_with_number)).status_code == 200

    async with build_session_factory(client.app.state.engine)() as session:
        rows = await session.execute(
            select(
                UserDevice.client_device_id,
                UserDevice.app_build,
                DeviceActiveDay.app_version,
                DeviceActiveDay.app_build,
                DeviceActiveDay.channel,
            )
            .join_from(UserDevice, DeviceActiveDay)
            .where(UserDevice.client_device_id != DEVICE["client_device_id"])
            .order_by(UserDevice.client_device_id)
        )
        assert [tuple(row) for row in rows] == [
            ("fdroid", "31", "4.1.0-fdroid", "31", "android_fdroid"),
            ("number", "31", "4.1.0", "31", "android_play"),
            ("play", None, "4.1.1", None, "android_play"),
            ("unknown", None, None, None, "android"),
        ]


async def test_the_day_is_the_one_at_school(db_session, prepared_engine) -> None:
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    phone = UserDevice(user_id=user.id, client_device_id="phone", platform="ios")
    db_session.add(phone)
    await db_session.commit()
    # 09:00, 23:59:59 and 00:00:01 in Taipei.
    morning = datetime(2026, 11, 2, 1, 0, tzinfo=UTC)
    late = datetime(2026, 11, 2, 15, 59, 59, tzinfo=UTC)
    after_midnight = datetime(2026, 11, 2, 16, 0, 1, tzinfo=UTC)

    async with build_session_factory(prepared_engine)() as session:
        for at in (late, morning, after_midnight):
            await record_active_day(session, phone.id, at)
            await count_version_report(session, "auth/login", "ios", "4.1.0", at)
        await session.commit()

    days = await db_session.execute(
        select(DeviceActiveDay.day, DeviceActiveDay.first_at, DeviceActiveDay.last_at)
        .order_by(DeviceActiveDay.day)
    )
    assert [tuple(row) for row in days] == [
        (date(2026, 11, 2), morning, late),
        (date(2026, 11, 3), after_midnight, after_midnight),
    ]
    reports = await db_session.execute(
        select(VersionReportingDay.day, VersionReportingDay.present)
        .order_by(VersionReportingDay.day)
    )
    assert [tuple(row) for row in reports] == [(date(2026, 11, 2), 2), (date(2026, 11, 3), 1)]


async def test_a_failing_statistics_write_leaves_the_request_to_go_on(client) -> None:
    tables = ("device_active_days", "version_reporting_days")
    async with client.app.state.engine.begin() as conn:
        for table in tables:
            await conn.execute(
                text(f"ALTER TABLE {table} ADD CONSTRAINT refuse_all CHECK (false) NOT VALID")
            )
    try:
        # Not 409 login_conflict_retry, which a failed write in sign-in had read as.
        login = await do_login(client)
        refreshed = await _refresh(client, login["refresh_token"])
        assert refreshed.status_code == 200, refreshed.text
        tokens = refreshed.json()
        for response in (
            await client.post(
                "/v3/devices/register",
                json={**DEVICE, "app_version": "4.1.0"},
                headers=_bearer(tokens),
            ),
            await client.get("/v3/sync/revision", headers=_bearer(tokens)),
            await client.post(
                "/v3/sync-jobs/run-now?job_type=moodle_assignments", headers=_bearer(tokens)
            ),
        ):
            assert response.status_code == 200, response.text
    finally:
        async with client.app.state.engine.begin() as conn:
            for table in tables:
                await conn.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT refuse_all"))

    assert await _rows(client, DeviceActiveDay.day) == []
    assert await _rows(client, UserDevice.app_version) == [("4.1.0",)]
