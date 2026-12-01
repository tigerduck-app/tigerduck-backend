"""The records the portal's Student page reads besides the tables the
server keeps anyway (docs/portal/MOCK-SPEC.md 4, item 6): refused sign-ins
and refreshes, the switches an app changed, its notification permission,
the sync results it reports, and their purge."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, text

from server.auth.models import (
    NOTIFICATION_PERMISSIONS,
    AuthAttempt,
    DeviceSwitchChange,
    DeviceSyncApply,
    PushAttempt,
    PushJob,
    UserDevice,
)
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier
from server.auth.rate_limit import SlidingWindowLimiter
from server.auth.refusals import refresh_code
from server.auth.retention import prune_timeline_records
from server.auth.schemas import DevicePreferencesV3Request, NotificationPermission
from server.auth.switch_overrides import APP_SWITCH_COLUMNS
from server.db import build_session_factory
from server.tests.test_auth_refresh import _until_queries_wait_for_a_lock
from server.tests.test_user_devices_v3 import bearer, do_login, login_body

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _rows(client, query):
    async with build_session_factory(client.app.state.engine)() as s:
        return (await s.execute(query)).all()


async def _phone(client) -> UserDevice:
    async with build_session_factory(client.app.state.engine)() as s:
        return (await s.execute(select(UserDevice))).scalars().one()


async def test_a_refused_sign_in_of_an_account_is_recorded_on_its_device(client):
    await do_login(client)
    phone = await _phone(client)
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=False, error="invalid_token")
    )

    refused = await client.post("/v3/auth/login", json=login_body())
    stranger = await client.post("/v3/auth/login", json=login_body(student_id="B19999999"))

    assert (refused.status_code, stranger.status_code) == (401, 401)
    rows = await _rows(
        client, select(AuthAttempt.user_id, AuthAttempt.device_id, AuthAttempt.stage, AuthAttempt.code)
    )
    assert [tuple(r) for r in rows] == [
        (phone.user_id, phone.id, "login", "moodle_verification_failed"),
    ]


async def test_a_refused_refresh_and_moodle_token_are_recorded(client):
    login = await do_login(client)
    phone = await _phone(client)
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=False, error="invalid_token")
    )
    stale = await client.patch(
        "/v3/auth/credentials", headers=bearer(login), json={"moodle_token": "old"}
    )
    assert (await client.post("/v3/auth/logout", headers=bearer(login))).status_code == 204

    refused = await client.post("/v3/auth/refresh", json={"refresh_token": login["refresh_token"]})
    unknown = await client.post("/v3/auth/refresh", json={"refresh_token": "never-issued"})

    assert (stale.json()["updated"], refused.status_code, unknown.status_code) == (False, 401, 401)
    rows = await _rows(client, select(AuthAttempt.device_id, AuthAttempt.stage, AuthAttempt.code))
    assert sorted(tuple(r) for r in rows) == [
        (phone.id, "credentials", "moodle_invalid_token"),
        (phone.id, "refresh", "session_revoked"),
    ]


async def test_an_outage_is_no_refusal(client):
    login = await do_login(client)
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=False, error="unreachable")
    )

    signed_in = await client.post("/v3/auth/login", json=login_body())
    token = await client.patch(
        "/v3/auth/credentials", headers=bearer(login), json={"moodle_token": "new"}
    )

    assert (signed_in.status_code, token.json()["updated"]) == (503, False)
    assert await _rows(client, select(AuthAttempt.id)) == []


def test_preferences_report_every_app_switch():
    reported = {
        name for name, field in DevicePreferencesV3Request.model_fields.items()
        if field.annotation == bool | None
    }
    assert reported == set(APP_SWITCH_COLUMNS)


def test_a_rotated_tokens_refusal_says_whether_it_was_reused():
    assert refresh_code("session_revoked", "rotated", reuse_detected=False) == "refresh_duplicate"
    assert refresh_code("session_revoked", "rotated", reuse_detected=True) == "refresh_reuse"
    assert refresh_code("session_revoked", "logout", reuse_detected=False) == "session_revoked"
    assert refresh_code("refresh_token_expired", "rotated", reuse_detected=True) == "refresh_token_expired"


async def test_the_switches_an_app_changes_and_its_permission_are_kept(client):
    login = await do_login(client)
    headers = bearer(login)
    preferences = "/v3/devices/iphone-abc/preferences"
    body = {"cloud_sync_enabled": False, "sync_courses": False, "notification_permission": "denied"}

    first = await client.patch(preferences, headers=headers, json=body)
    again = await client.patch(preferences, headers=headers, json=body)
    registered = await client.post(
        "/v3/devices/register", headers=headers,
        json={"client_device_id": "iphone-abc", "platform": "ios", "cloud_sync_enabled": False,
              "notification_permission": "allowed"},
    )
    added = await client.post(
        "/v3/devices/register", headers=headers,
        json={"client_device_id": "ipad-1", "platform": "ipados", "cloud_sync_enabled": False},
    )

    assert [r.status_code for r in (first, again, registered, added)] == [200, 200, 200, 200]
    changes = await _rows(
        client, select(DeviceSwitchChange.switch, DeviceSwitchChange.value).order_by(DeviceSwitchChange.id)
    )
    assert sorted(tuple(c) for c in changes) == [("cloud_sync_enabled", False), ("sync_courses", False)]
    phone = await _phone_by(client, "iphone-abc")
    assert phone.notification_permission == "allowed"
    assert phone.notification_permission_at is not None
    assert set(NotificationPermission.__args__) == set(NOTIFICATION_PERMISSIONS)


async def test_overlapping_reports_of_one_change_record_it_once(client):
    login = await do_login(client)
    phone = await _phone(client)
    engine = client.app.state.engine

    async def report():
        return await client.patch(
            "/v3/devices/iphone-abc/preferences", headers=bearer(login), json={"sync_courses": False}
        )

    async with engine.connect() as holder:
        await holder.execute(text("SELECT 1 FROM user_devices WHERE id = :id FOR UPDATE"), {"id": phone.id})
        sends = [asyncio.create_task(report()) for _ in range(2)]
        await _until_queries_wait_for_a_lock(engine, count=2)
        await holder.commit()
    replies = [await send for send in sends]

    assert [r.status_code for r in replies] == [200, 200]
    assert len(await _rows(client, select(DeviceSwitchChange.id))) == 1


async def test_a_report_from_a_device_no_longer_the_callers_is_refused(client):
    login = await do_login(client)
    async with build_session_factory(client.app.state.engine)() as s:
        await s.execute(delete(UserDevice))
        await s.commit()

    gone = await client.post("/v4/sync/applied", headers=bearer(login), json={"result": "applied"})

    assert (gone.status_code, gone.json()["error"]) == (404, "device_not_found")
    assert await _rows(client, select(DeviceSyncApply.id)) == []


async def _phone_by(client, client_device_id: str) -> UserDevice:
    async with build_session_factory(client.app.state.engine)() as s:
        return (
            await s.execute(select(UserDevice).where(UserDevice.client_device_id == client_device_id))
        ).scalar_one()


async def test_an_app_reports_a_sync_apply_within_its_limit(client):
    login = await do_login(client)
    headers = bearer(login)
    client.app.state.sync_apply_limiter = SlidingWindowLimiter(max_attempts=2, window_seconds=3600)

    applied = await client.post("/v4/sync/applied", headers=headers, json={"result": "applied", "code": "x"})
    failed = await client.post("/v4/sync/applied", headers=headers, json={"result": "failed", "code": "decode"})
    unsafe = await client.post("/v4/sync/applied", headers=headers, json={"result": "failed", "code": "Bad Code"})
    limited = await client.post("/v4/sync/applied", headers=headers, json={"result": "applied"})

    assert [r.status_code for r in (applied, failed, unsafe, limited)] == [204, 204, 422, 429]
    assert limited.json()["error"] == "too_many_sync_reports"
    rows = await _rows(client, select(DeviceSyncApply.result, DeviceSyncApply.code).order_by(DeviceSyncApply.id))
    assert [tuple(r) for r in rows] == [("applied", None), ("failed", "decode")]


async def test_records_past_their_days_are_purged(client, test_settings):
    await do_login(client)
    phone = await _phone(client)
    now = datetime.now(UTC)
    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        job = PushJob(
            user_id=phone.user_id, dedupe_key="custom:r:1", channel="custom", scenario="custom",
            fire_at=now, available_at=now, payload={}, status="sent",
        )
        s.add(job)
        await s.flush()
        for days in (1, 40):
            at = now - timedelta(days=days)
            s.add_all([
                AuthAttempt(user_id=phone.user_id, device_id=phone.id, stage="login", code="x", at=at),
                PushAttempt(push_job_id=job.id, user_id=phone.user_id, device_id=phone.id,
                            provider="apns", attempt=1, result="accepted", at=at),
                DeviceSwitchChange(user_id=phone.user_id, device_id=phone.id,
                                   switch="cloud_sync_enabled", value=False, at=at),
                DeviceSyncApply(user_id=phone.user_id, device_id=phone.id, result="applied", at=at),
            ])
        await s.commit()

    deleted = await prune_timeline_records(factory, test_settings)

    assert deleted == 4
    for model in (AuthAttempt, PushAttempt, DeviceSwitchChange, DeviceSyncApply):
        assert len(await _rows(client, select(model.id))) == 1
