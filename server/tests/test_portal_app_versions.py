"""The portal's App versions page (docs/portal/MOCK-SPEC.md 2.2): signed-in
devices by stored version, one version's split, and the active devices per
Taipei day by minor release, run against the server's tables. In the server
suite for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import _asyncpg_dsn
from portal.app.routes import app_versions as routes
from server.academic_calendar.terms import SCHOOL_TZ
from server.auth.models import DeviceActiveDay, User, UserDevice
from server.auth.models.enums import APP_FAMILIES, UserDevicePlatform
from server.sync.models import UserSettingsDocument

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)
TODAY = NOW.astimezone(SCHOOL_TZ).date()


@pytest_asyncio.fixture(loop_scope="session")
async def pool(test_settings, db_session):
    p = await asyncpg.create_pool(_asyncpg_dsn(test_settings.database_url), min_size=1, max_size=2)
    yield p
    await p.close()


async def _devices(db_session, *specs: dict, user: User | None = None) -> list[UserDevice]:
    if user is None:
        user = User(student_id=f"b{len(specs)}")
        db_session.add(user)
        await db_session.flush()
    devices = [
        UserDevice(user_id=user.id, client_device_id=f"{user.student_id}-{i}", **spec)
        for i, spec in enumerate(specs)
    ]
    db_session.add_all(devices)
    await db_session.commit()
    return devices


async def test_versions_order_numerically_with_fdroid_after_play() -> None:
    versions = ["4.1.0-fdroid", "4.10.0", "4.1.0", "4.9.2", "4.2", "beta", "4.\u00b2"]
    assert sorted(versions, key=routes.version_key, reverse=True) == [
        "4.10.0", "4.9.2", "4.2", "4.1.0-fdroid", "4.1.0", "4.\u00b2", "beta",
    ]
    assert [routes.minor_of(v) for v in ("4.1.0-fdroid", "4.10.3", "beta", "\u0664.\u0661")] == [
        "4.1", "4.10", "beta", "\u0664.\u0661",
    ]


async def test_families_are_the_servers(pool) -> None:
    platforms = [p.value for p in UserDevicePlatform]
    rows = await pool.fetch(
        f"SELECT ud.platform, {routes.FAMILY_SQL} AS family FROM unnest($1::text[]) AS ud(platform)",
        platforms,
    )
    assert {r["platform"]: r["family"] for r in rows} == {p: APP_FAMILIES.get(p) for p in platforms}
    # Each channel the activity record writes (server/auth/activity.py).
    channels = {f: f for f in set(APP_FAMILIES.values())} | {
        "android_play": "android", "android_fdroid": "android", "other": None,
    }
    rows = await pool.fetch(
        f"SELECT d.channel, {routes._DAILY_FAMILY} AS family FROM unnest($1::text[]) AS d(channel)",
        list(channels),
    )
    assert {r["channel"]: r["family"] for r in rows} == channels


async def test_signed_in_devices_by_family_minor_version_and_build(pool, db_session) -> None:
    await _devices(
        db_session,
        {"platform": "ios", "app_version": "4.1.0", "app_build": "134"},
        {"platform": "ios", "app_version": "4.1.0", "app_build": None},
        {"platform": "watchos", "app_version": "4.1.0", "app_build": "134"},
        {"platform": "macos", "app_version": "4.10.0", "app_build": "140"},
        {"platform": "ipados", "app_version": " "},
        {"platform": "ios", "app_version": "4.1.0", "deleted_at": NOW},
        {"platform": "android", "app_version": "4.1.0-fdroid"},
        {"platform": "android", "app_version": "4.1.0"},
        {"platform": "wearos", "app_version": "4.0.3"},
    )
    gone = User(student_id="gone", deleted_at=NOW)
    db_session.add(gone)
    await db_session.flush()
    await _devices(db_session, {"platform": "ios", "app_version": "4.1.0"}, user=gone)

    body = await routes.app_versions(pool)
    apple, android = body["families"]
    assert (apple["family"], apple["devices"], apple["not_reported"]) == ("apple", 5, 1)
    assert [m["minor"] for m in apple["minors"]] == ["4.10", "4.1"]
    [v410] = apple["minors"][0]["versions"]
    assert (v410["version"], v410["devices"]) == ("4.10.0", 1)
    [v41] = apple["minors"][1]["versions"]
    assert v41["builds"] == [{"build": "134", "devices": 2}, {"build": None, "devices": 1}]
    assert v41["platforms"] == [
        {"platform": "ios", "devices": 2}, {"platform": "watchos", "devices": 1},
    ]
    assert (android["devices"], android["not_reported"]) == (3, 0)
    assert [m["minor"] for m in android["minors"]] == ["4.1", "4.0"]
    assert [v["version"] for v in android["minors"][0]["versions"]] == ["4.1.0-fdroid", "4.1.0"]


async def test_one_version_split(pool, db_session) -> None:
    await _devices(
        db_session,
        {"platform": "ios", "app_version": "4.1.0", "app_build": "134", "os_version": "26.1",
         "device_model": "iPhone17,1", "last_seen_at": NOW - timedelta(hours=2),
         "cloud_sync_enabled": True, "bulletin_push_enabled": True},
        {"platform": "ios", "app_version": "4.1.0", "app_build": "134", "os_version": "26.1",
         "device_model": "iPhone17,1", "last_seen_at": NOW - timedelta(days=3),
         "cloud_sync_enabled": False, "bulletin_push_enabled": False},
        {"platform": "macos", "app_version": "4.1.0", "os_version": "26.0",
         "last_seen_at": NOW - timedelta(days=40), "cloud_sync_enabled": False,
         "bulletin_push_enabled": False},
        {"platform": "ios", "app_version": "4.0.3", "last_seen_at": NOW},
        {"platform": "android", "app_version": "4.1.0", "last_seen_at": NOW},
    )
    body = await routes.version_detail(pool, "apple", "4.1.0")
    assert (body["devices"], body["family_devices"]) == (3, 4)
    assert body["platforms"] == [{"platform": "ios", "devices": 2}, {"platform": "macos", "devices": 1}]
    assert body["builds"] == [{"build": "134", "devices": 2}, {"build": None, "devices": 1}]
    assert body["os_versions"] == [
        {"platform": "ios", "os_version": "26.1", "devices": 2},
        {"platform": "macos", "os_version": "26.0", "devices": 1},
    ]
    assert body["models"] == [{"model": "iPhone17,1", "devices": 2}, {"model": None, "devices": 1}]
    assert (body["features"]["cloud_sync"], body["features"]["bulletin_push"]) == (1, 1)
    # Out of the version's devices, as every other share of the dialog.
    assert body["features"]["class_reminders"] == 3
    assert body["last_seen"] == {"day": 1, "week": 1, "month": 0, "older": 1}


async def test_class_reminders_count_the_devices_of_users_who_keep_them_on(
    pool, db_session
) -> None:
    await _devices(
        db_session, {"platform": "ios", "app_version": "4.1.0"},
        {"platform": "macos", "app_version": "4.1.0"},
    )
    off = User(student_id="off")
    db_session.add(off)
    await db_session.flush()
    db_session.add(UserSettingsDocument(
        user_id=off.id, namespace="notification", document={"courses": {"enabled": False}}
    ))
    await _devices(db_session, {"platform": "ios", "app_version": "4.1.0"}, user=off)

    body = await routes.version_detail(pool, "apple", "4.1.0")

    assert (body["devices"], body["features"]["class_reminders"]) == (3, 2)


async def test_a_version_no_device_has_is_not_found(pool, db_session) -> None:
    await _devices(db_session, {"platform": "android", "app_version": "4.1.0"})
    with pytest.raises(HTTPException) as missing:
        await routes.version_detail(pool, "apple", "4.1.0")
    assert missing.value.status_code == 404


async def test_daily_active_devices_by_minor_since_the_record_began(pool, db_session) -> None:
    phone, watch, pixel, old = await _devices(
        db_session,
        {"platform": "ios"}, {"platform": "watchos"}, {"platform": "android"}, {"platform": "ios"},
    )

    def day(device: UserDevice, ago: int, version: str | None, channel: str | None):
        return DeviceActiveDay(device_id=device.id, day=TODAY - timedelta(days=ago), first_at=NOW,
                               last_at=NOW, app_version=version, channel=channel)

    db_session.add_all([
        day(phone, 0, "4.1.0", "apple"),
        day(watch, 0, "4.0.3", "apple"),
        day(phone, 1, "4.0.3", "apple"),
        day(pixel, 0, "4.1.0-fdroid", "android_fdroid"),
        day(phone, 20, "4.0.0", "apple"),
        day(old, 40, None, None),
    ])
    await db_session.commit()

    body = await routes.daily(pool, "apple", 7)
    assert body["since"] == TODAY - timedelta(days=20)
    # Every day of the week, and 4.1, first seen today, has a series from the first day on.
    assert [d["day"] for d in body["days"]] == [TODAY - timedelta(days=n) for n in range(6, -1, -1)]
    assert body["days"][0] == {"day": TODAY - timedelta(days=6), "minors": {"4.1": 0, "4.0": 0}}
    assert body["days"][-2:] == [
        {"day": TODAY - timedelta(days=1), "minors": {"4.1": 0, "4.0": 1}},
        {"day": TODAY, "minors": {"4.1": 1, "4.0": 1}},
    ]
    assert list(body["days"][0]["minors"]) == ["4.1", "4.0"]
    month = await routes.daily(pool, "apple", 30)
    # From the day the record began, not 30 days back.
    assert len(month["days"]) == 21
    assert month["days"][0] == {"day": TODAY - timedelta(days=20), "minors": {"4.1": 0, "4.0": 1}}
    android = await routes.daily(pool, "android", 7)
    assert android["days"] == [{"day": TODAY, "minors": {"4.1": 1}}]


async def test_a_range_with_no_active_device_still_has_its_days(pool, db_session) -> None:
    (phone,) = await _devices(db_session, {"platform": "ios"})
    db_session.add(DeviceActiveDay(device_id=phone.id, day=TODAY - timedelta(days=8), first_at=NOW,
                                   last_at=NOW, app_version="4.1.0", channel="apple"))
    await db_session.commit()

    body = await routes.daily(pool, "apple", 7)

    assert body["days"] == [
        {"day": TODAY - timedelta(days=n), "minors": {}} for n in range(6, -1, -1)
    ]
    assert (await routes.daily(pool, "android", 7))["days"] == []


async def test_daily_takes_only_its_ranges(pool) -> None:
    with pytest.raises(HTTPException) as refused:
        await routes.daily(pool, "apple", 20)
    assert refused.value.status_code == 422
