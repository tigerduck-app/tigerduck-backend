"""The portal's minimum versions (docs/portal/MOCK-SPEC.md 2.2): what each
channel's minimum would cut off, Sam's readiness rule, and setting one, run
against the server's tables. In the server suite for the reason
test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes import app_minimums as routes  # noqa: E402
from server.auth.activity import app_channel  # noqa: E402
from server.auth.app_minimums import MINIMUM_CHANNELS  # noqa: E402
from server.academic_calendar.terms import SCHOOL_TZ  # noqa: E402
from server.auth.models import (  # noqa: E402
    DeviceActiveDay,
    User,
    UserDevice,
    VersionReportingDay,
)
from server.auth.models.enums import UserDevicePlatform  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _audit, _request  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)
TODAY = NOW.astimezone(SCHOOL_TZ).date()


async def _devices(db_session, *specs: tuple[str, str | None, int, int | None]) -> None:
    """(platform, version, Taipei days since its last active day, days since
    the version was registered)"""
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    devices = [
        UserDevice(
            user_id=user.id,
            client_device_id=f"d{i}",
            platform=platform,
            app_version=version,
            version_registered_at=None if registered is None else NOW - timedelta(days=registered),
        )
        for i, (platform, version, _, registered) in enumerate(specs)
    ]
    db_session.add_all(devices)
    await db_session.flush()
    db_session.add_all(
        DeviceActiveDay(
            device_id=device.id, day=TODAY - timedelta(days=seen), first_at=NOW, last_at=NOW
        )
        for device, (_, _, seen, _) in zip(devices, specs, strict=True)
    )
    await db_session.commit()


def _put(minimum: str | None, was: str | None = None, reason: str = "r") -> routes.MinimumPut:
    return routes.MinimumPut(minimum=minimum, was=was, reason=reason)


def _channel(body: dict, channel_id: str) -> dict:
    return next(c for c in body["channels"] if c["id"] == channel_id)


async def test_each_channel_counts_what_a_minimum_cuts_off(pool, db_session) -> None:
    await _devices(
        db_session,
        ("ios", "4.1.0", 1, 1),
        ("ipados", "4.0.3", 2, 2),
        # No version: not refreshed, and nothing a minimum blocks.
        ("watchos", None, 1, None),
        ("macos", "3.9.0", 20, 20),
        # Seen over 14 days ago: not the newest, still blocked by a higher minimum.
        ("ios", "4.2.0", 20, 20),
        # Over 30 days: not counted.
        ("ios", "2.0.0", 40, 40),
        ("android", "4.1.0-fdroid", 3, None),
        ("android", "4.1.0", 3, 3),
        ("wearos", "4.0.0", 10, None),
    )
    db_session.add(VersionReportingDay(
        day=NOW.date(), endpoint="auth/login", family="android", missing=2, blank=1, present=9,
    ))
    await db_session.commit()

    body = await routes.minimums(pool=pool)

    apple = _channel(body, "apple")
    assert (apple["newest_14d"], apple["active_30d"]) == ("4.1.0", 4)
    assert apple["options"] == [
        {"version": "4.1.0", "blocked": 2},
        {"version": "4.0.3", "blocked": 1},
        {"version": "3.9.0", "blocked": 0},
    ]
    assert apple["refresh"] == {
        "active_7d": 3, "refreshed_7d": 2, "threshold": 0.95, "safe_from": None,
    }
    assert (apple["takes_minimum"], _channel(body, "play")["takes_minimum"]) == (False, True)
    play, fdroid = _channel(body, "play"), _channel(body, "fdroid")
    assert [o["version"] for o in play["options"]] == ["4.1.0", "4.0.0"]
    assert (fdroid["newest_14d"], fdroid["options"]) == (
        "4.1.0", [{"version": "4.1.0", "blocked": 0}],
    )
    assert (play["refresh"]["active_7d"], play["refresh"]["refreshed_7d"]) == (1, 1)
    assert body["missing_version"] == {"sign_in": 3, "register": 0, "other": 0}


async def test_a_minimum_is_set_with_its_reason_and_cleared(pool, db_session) -> None:
    await _devices(db_session, ("android", "4.1.0", 1, 1), ("android", "4.0.3", 1, 1))

    saved = await routes.set_minimum(
        "play", _put("4.1.0", reason="Sync fix"), _request("lead"), pool=pool,
    )
    cleared = await routes.set_minimum(
        "play", _put(None, was="4.1.0", reason="Rolled back"), _request(), pool=pool,
    )

    assert (saved["minimum"], saved["set_by"], saved["options"][0]["blocked"]) == ("4.1.0", "lead", 1)
    assert (cleared["minimum"], cleared["set_by"]) == (None, "ops@example.com")
    history = await pool.fetch(
        "SELECT min_version, reason, by FROM min_version_history ORDER BY id"
    )
    assert [tuple(r) for r in history] == [
        ("4.1.0", "Sync fix", "lead"), (None, "Rolled back", "ops@example.com"),
    ]
    assert [a for a in await _audit(pool) if a[0] == "app_version.minimum"] == [
        ("app_version.minimum", {"channel": "play", "minimum": "4.1.0", "reason": "Sync fix"}),
        ("app_version.minimum", {"channel": "play", "minimum": None, "reason": "Rolled back"}),
    ]


async def test_a_save_from_a_page_shown_before_another_change_is_refused(pool, db_session) -> None:
    await _devices(db_session, ("android", "4.1.0", 1, 1))
    await routes.set_minimum("play", _put("4.1.0"), _request("lead"), pool=pool)

    with pytest.raises(HTTPException) as refused:
        await routes.set_minimum("play", _put(None, was=None), _request(), pool=pool)

    assert (refused.value.status_code, refused.value.detail) == (
        409, "The minimum changed since the page loaded.",
    )
    assert await pool.fetchval("SELECT min_version FROM app_min_versions") == "4.1.0"


async def test_apple_takes_no_minimum_until_the_ios_app_does(pool, db_session) -> None:
    await _devices(db_session, ("ios", "4.1.0", 1, 1), ("ios", "4.0.3", 1, 1))

    with pytest.raises(HTTPException) as refused:
        await routes.set_minimum("apple", _put("4.1.0"), _request(), pool=pool)
    cleared = await routes.set_minimum("apple", _put(None), _request(), pool=pool)

    assert (refused.value.status_code, refused.value.detail) == (
        409, "The Apple app does not take a minimum yet.",
    )
    assert cleared["minimum"] is None


async def test_a_minimum_waits_for_refreshed_versions_or_a_safe_release(pool, db_session) -> None:
    # Two of three Play devices registered in 7 days: not ready.
    await _devices(
        db_session,
        ("android", "4.2.0", 1, 1), ("android", "4.1.0", 1, 1), ("android", "4.1.0", 1, 30),
    )
    with pytest.raises(HTTPException) as refused:
        await routes.set_minimum("play", _put("4.1.0"), _request(), pool=pool)
    safe = await routes.set_minimum("play", _put("4.2.0"), _request(), pool=pool)

    assert (refused.value.status_code, refused.value.detail) == (
        409, "Stored versions are not refreshed yet.",
    )
    assert safe["minimum"] == "4.2.0"


@pytest.mark.parametrize(
    ("channel", "minimum", "status"),
    [("play", "4.2.0", 409), ("fdroid", "4.0.0", 409), ("windows", "4.0.0", 404),
     ("play", "4.1.0-fdroid", 422), ("play", "٤.١", 422)],
)
async def test_a_minimum_above_what_is_seen_or_malformed_is_refused(
    pool, db_session, channel, minimum, status
) -> None:
    await _devices(db_session, ("android", "4.1.0", 1, 1))

    with pytest.raises(HTTPException) as refused:
        await routes.set_minimum(channel, _put(minimum), _request(), pool=pool)

    assert refused.value.status_code == status
    assert await pool.fetchval("SELECT count(*) FROM app_min_versions") == 0


async def test_a_minimum_needs_a_reason() -> None:
    for reason in ("", "   ", "two\nlines"):
        with pytest.raises(ValidationError):
            _put("4.1.0", reason=reason)


async def test_channels_are_the_gates(db_session) -> None:
    """The portal's `channel_of` against `app_channel()`, which the gate reads."""
    specs = [
        (p.value, v, 1, 1) for p in UserDevicePlatform for v in ("4.1.0", "4.1.0-fdroid", "")
    ]
    await _devices(db_session, *specs)
    rows = (await db_session.execute(
        select(UserDevice.platform, UserDevice.app_version, app_channel())
    )).all()

    assert len(rows) == len(specs)
    for platform, version, channel in rows:
        assert routes.channel_of(platform, version) == MINIMUM_CHANNELS.get(channel)


async def test_a_version_the_gate_cannot_read_is_never_counted(pool, db_session) -> None:
    await _devices(
        db_session, ("ios", "beta", 1, 1), ("ios", "v4.0.0", 1, 1), ("ios", "4.1.9+123", 1, 1)
    )

    apple = _channel(await routes.minimums(pool=pool), "apple")

    assert (apple["active_30d"], apple["newest_14d"]) == (1, "4.1.9")
    assert apple["options"] == [{"version": "4.1.9", "blocked": 0}]
    assert (apple["refresh"]["active_7d"], apple["refresh"]["refreshed_7d"]) == (3, 1)
