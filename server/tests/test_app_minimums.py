"""The minimum app version gate (server/auth/app_minimums.py): a signed-in
request from a device whose stored version is below its channel's minimum
answers 410 `app_version_retired`; sign-in, register, credentials and
sign-out never do, and a register that brings the version up lets the
device back in."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from server.push.client_versions import version_below
from server.auth import app_minimums
from server.auth.models import AppMinVersion, UserDevice
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _login(
    client, *, version: str | None, platform: str = "ios", student: str = "B11015000"
) -> dict:
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username=student.lower())
    )
    info = {"client_device_id": f"{platform}-{student}", "platform": platform}
    if version is not None:
        info["app_version"] = version
    response = await client.post(
        "/v4/auth/login",
        json={"student_id": student, "moodle_token": "tok", "device_info": info},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _minimum(db_session, channel: str, version: str | None) -> None:
    db_session.add(AppMinVersion(channel=channel, min_version=version, updated_by="ops"))
    await db_session.commit()


async def test_versions_compare_by_their_numbers() -> None:
    assert version_below((4, 0, 9), (4, 1)) and not version_below((4, 1), (4, 1, 0))
    assert not version_below((4, 10), (4, 9, 9))


async def test_an_app_below_its_minimum_is_retired_until_it_registers_newer(
    client, db_session
) -> None:
    await _minimum(db_session, "apple", "4.1.0")
    headers = await _login(client, version="4.0.3")

    v4 = await client.get("/v4/sync/revision", headers=headers)
    v3 = await client.get("/v3/sync/revision", headers=headers)
    assert (v4.status_code, v4.json()["error"]) == (410, "app_version_retired")
    assert (v3.status_code, v3.json()["detail"]) == (410, "app_version_retired")

    registered = await client.post(
        "/v4/devices/register",
        headers=headers,
        json={"client_device_id": "ios-B11015000", "platform": "ios", "app_version": "4.1.0"},
    )
    assert registered.status_code == 200, registered.text
    assert (await client.get("/v4/sync/revision", headers=headers)).status_code == 200


async def test_credentials_and_sign_out_are_never_refused(client, db_session) -> None:
    await _minimum(db_session, "apple", "4.1.0")
    headers = await _login(client, version="4.0.3")

    credentials = await client.patch(
        "/v4/auth/credentials", headers=headers, json={"moodle_token": "tok2"}
    )
    out = await client.post("/v3/auth/logout", headers=headers)
    other = await _login(client, version="4.0.3", student="B11015000")
    removed = await client.delete("/v4/devices/ios-B11015000", headers=other)

    assert credentials.status_code == 200, credentials.text
    assert out.status_code == 204, out.text
    assert removed.status_code == 204, removed.text


async def test_each_channel_has_its_own_minimum(client, db_session) -> None:
    await _minimum(db_session, "play", "4.2.0")
    await _minimum(db_session, "fdroid", "4.1.0")
    old_fdroid = await _login(client, version="4.0.0-fdroid", platform="android")
    fdroid = await _login(client, version="4.1.0-fdroid", platform="wearos", student="B11015003")
    play = await _login(client, version="4.1.0", platform="android", student="B11015001")
    unknown = await _login(client, version=None, platform="android", student="B11015002")

    answers = [
        (await client.get("/v4/sync/revision", headers=h)).status_code
        for h in (old_fdroid, fdroid, play, unknown)
    ]

    assert answers == [410, 200, 410, 200]


async def test_a_minimum_set_or_cleared_reaches_the_gate_once_the_cache_expires(
    client, db_session, monkeypatch
) -> None:
    monkeypatch.setattr(app_minimums, "CACHE_SECONDS", 0.0)
    headers = await _login(client, version="4.0.3", platform="android")
    assert (await client.get("/v4/sync/revision", headers=headers)).status_code == 200

    await _minimum(db_session, "play", "4.1.0")
    retired = await client.get("/v4/sync/revision", headers=headers)
    await db_session.execute(update(AppMinVersion).values(min_version=None))
    await db_session.commit()
    back = await client.get("/v4/sync/revision", headers=headers)

    assert (retired.status_code, back.status_code) == (410, 200)


async def test_a_sign_in_and_a_register_stamp_the_version(client, db_session) -> None:
    before = datetime.now(UTC) - timedelta(seconds=1)
    headers = await _login(client, version="4.0.3")
    stamped = await db_session.scalar(select(UserDevice.version_registered_at))
    assert stamped is not None and stamped > before

    without = await client.post(
        "/v4/devices/register", headers=headers,
        json={"client_device_id": "ios-B11015000", "platform": "ios"},
    )
    db_session.expire_all()
    assert without.status_code == 200, without.text
    assert await db_session.scalar(select(UserDevice.version_registered_at)) == stamped

    newer = await client.post(
        "/v4/devices/register", headers=headers,
        json={"client_device_id": "ios-B11015000", "platform": "ios", "app_version": "4.0.4"},
    )
    db_session.expire_all()
    assert newer.status_code == 200, newer.text
    assert await db_session.scalar(select(UserDevice.version_registered_at)) > stamped
