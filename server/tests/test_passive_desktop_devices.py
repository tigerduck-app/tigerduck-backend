"""The Windows and Linux app as a passive device: it registers without a push
token, a student's other devices list it and remove it, and no push goes to
it. The scans that file reminders and sign-in prompts leave it out too
(test_push_reminders, test_reauth_push, test_session_reauth_push)."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from server.auth.models import AppMinVersion, DevicePushToken, PushDelivery, PushJob, User, UserDevice
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier
from server.db import build_session_factory
from server.push.pipeline import run_push_tick
from server.tests.test_push_pipeline import (
    ScriptedSender,
    _activity_job,
    _add_activity_token,
    _job,
    _push_to_start_token,
    _start_job,
    _worker,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

DESKTOP = "0b1c6a52-2f0e-4c53-9d1c-3f5f3a1f7a10"
OS_VERSION = {"windows": "11 (26100)", "linux": "Ubuntu 24.04"}
DESKTOPS = pytest.mark.parametrize("platform", list(OS_VERSION))


def _device_info(device: str, platform: str) -> dict:
    info = {"client_device_id": device, "platform": platform}
    if platform in OS_VERSION:
        info.update(app_version="1.0.0", os_version=OS_VERSION[platform])
    return info


async def _login(client, device: str, platform: str) -> dict:
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="whatever")
    )
    response = await client.post(
        "/v4/auth/login",
        json={
            "student_id": "B11015000",
            "moodle_token": "tok",
            "device_info": _device_info(device, platform),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _bearer(login: dict) -> dict:
    return {"Authorization": f"Bearer {login['access_token']}"}


async def _register(client, login: dict, platform: str) -> dict:
    response = await client.post(
        "/v4/devices/register",
        headers=_bearer(login),
        json={
            **_device_info(DESKTOP, platform),
            "locale": "zh-Hant",
            "cloud_sync_enabled": True,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _listed(client, login: dict) -> dict[str, tuple]:
    response = await client.get("/v3/devices", headers=_bearer(login))
    assert response.status_code == 200, response.text
    return {
        d["client_device_id"]: (d["platform"], d["app_version"], d["os_version"])
        for d in response.json()["items"]
    }


@DESKTOPS
async def test_a_desktop_registers_without_a_token_and_stays_one_device(client, platform) -> None:
    login = await _login(client, DESKTOP, platform)

    first = await _register(client, login, platform)
    again = await _register(client, login, platform)

    assert first == again == {"device_id": login["device_id"], "push_token_id": None}
    async with build_session_factory(client.app.state.engine)() as session:
        device = (await session.execute(select(UserDevice))).scalar_one()
        assert await session.scalar(select(func.count()).select_from(DevicePushToken)) == 0
    assert (device.platform, device.app_version, device.os_version) == (
        platform, "1.0.0", OS_VERSION[platform],
    )
    assert (device.device_model, device.locale) == (None, "zh-Hant")
    assert (device.device_class, device.cloud_sync_enabled) == ("", True)


@DESKTOPS
async def test_a_phone_lists_the_desktop_and_removing_it_ends_its_sessions(client, platform) -> None:
    desktop = await _login(client, DESKTOP, platform)
    phone = await _login(client, "iphone", "ios")
    expected = (platform, "1.0.0", OS_VERSION[platform])
    assert (await _listed(client, phone))[DESKTOP] == expected
    await _register(client, desktop, platform)
    assert (await _listed(client, phone))[DESKTOP] == expected

    removed = await client.delete(f"/v4/devices/{DESKTOP}", headers=_bearer(phone))

    assert removed.status_code == 204
    assert set(await _listed(client, phone)) == {"iphone"}
    access = await client.get("/v4/sync/revision", headers=_bearer(desktop))
    refresh = await client.post(
        "/v4/auth/refresh", json={"refresh_token": desktop["refresh_token"]}
    )
    assert (access.status_code, access.json()["error"]) == (401, "session_revoked")
    assert (refresh.status_code, refresh.json()["error"]) == (401, "session_revoked")


@DESKTOPS
async def test_a_desktop_removes_itself_as_it_signs_out(client, platform) -> None:
    desktop = await _login(client, DESKTOP, platform)
    await _register(client, desktop, platform)

    removed = await client.delete(f"/v4/devices/{DESKTOP}", headers=_bearer(desktop))

    assert removed.status_code == 204
    phone = await _login(client, "iphone", "ios")
    assert set(await _listed(client, phone)) == {"iphone"}


@DESKTOPS
async def test_a_phone_apps_minimum_version_does_not_retire_a_desktop(
    client, db_session, platform
) -> None:
    db_session.add_all([
        AppMinVersion(channel=channel, min_version="4.1.0", updated_by="ops")
        for channel in ("apple", "play", "fdroid")
    ])
    await db_session.commit()
    desktop = await _login(client, DESKTOP, platform)
    await _register(client, desktop, platform)

    answer = await client.get("/v4/sync/revision", headers=_bearer(desktop))

    assert answer.status_code == 200, answer.text


async def _device_with_every_token(session, user: User, platform: str) -> UserDevice:
    device = UserDevice(
        user_id=user.id, client_device_id=platform, platform=platform,
        app_version="4.1.0", cloud_sync_enabled=True,
    )
    session.add(device)
    await session.flush()
    session.add_all([
        DevicePushToken(
            device_id=device.id, provider="apns", token_kind="standard",
            token_hash=f"hash-{platform}", token_value=platform,
            bundle_id="org.ntust.app.TigerDuck",
        ),
        _push_to_start_token(device, token_value=f"{platform}-start"),
    ])
    await _add_activity_token(
        session, device, scope_key="inClass::c2", token_value=f"{platform}-activity"
    )
    return device


@DESKTOPS
async def test_no_push_goes_to_a_desktop_whatever_tokens_it_holds(
    db_session, prepared_engine, test_settings, platform
) -> None:
    user = User(student_id="B11015000")
    db_session.add(user)
    await db_session.flush()
    phone = await _device_with_every_token(db_session, user, "ios")
    desktop = await _device_with_every_token(db_session, user, platform)
    jobs = {
        "bulletin": _job(user, channel="bulletin", scenario="bulletin_matched"),
        "sync wake": _job(user, scenario="sync_trigger", payload={"kind": "sync_trigger"}),
        "sign-in prompt": _job(
            user, scenario="reauth_required",
            payload={"kind": "reauth_required", "provider": "ntust_sso"},
        ),
    }
    for device in (phone, desktop):
        jobs |= {
            f"custom {device.platform}": _job(
                user, device_id=device.id, channel="custom", scenario="custom",
                dedupe_key=f"custom:test:{device.id}",
            ),
            f"activity start {device.platform}": _start_job(user, device),
            f"activity end {device.platform}": _activity_job(
                user, device, activity_id="inClass::c2"
            ),
        }
    db_session.add_all(jobs.values())
    await db_session.commit()
    apple = ScriptedSender()

    await run_push_tick(_worker(prepared_engine, test_settings, apple=apple))

    names = {job.id: name for name, job in jobs.items()}
    deliveries = (
        await db_session.execute(select(PushDelivery.push_job_id, PushDelivery.device_id))
    ).all()
    assert {(names[job_id], device_id) for job_id, device_id in deliveries} == {
        (name, phone.id) for name in jobs if not name.endswith(platform)
    }
    assert not [r for r in apple.requests if r.device_token.startswith(platform)]
