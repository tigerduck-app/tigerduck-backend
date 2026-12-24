"""End-to-end tests for the /v3/devices endpoints."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from server.auth.models import AuthSession, DevicePushToken, UserDevice
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier
from server.db import build_session_factory

pytestmark = pytest.mark.asyncio(loop_scope="session")


def login_body(student_id: str = "B11015000", device: str = "iphone-abc") -> dict:
    return {
        "student_id": student_id,
        "password": "pw",
        "moodle_token": "tok",
        "device_info": {"client_device_id": device, "platform": "ios"},
    }


PUSH_TOKEN = {
    "provider": "apns",
    "token_kind": "standard",
    "token_value": "a" * 64,
    "bundle_id": "org.ntust.app.TigerDuck",
    "environment": "production",
}


async def do_login(client, **kwargs) -> dict:
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="whatever")
    )
    response = await client.post("/v3/auth/login", json=login_body(**kwargs))
    assert response.status_code == 200
    return response.json()


def bearer(login: dict) -> dict:
    return {"Authorization": f"Bearer {login['access_token']}"}


async def test_register_device_with_push_token(client) -> None:
    login = await do_login(client)
    response = await client.post(
        "/v3/devices/register",
        headers=bearer(login),
        json={
            "client_device_id": "iphone-abc",
            "platform": "ios",
            "device_name": "iPhone 17",
            "push_token": PUSH_TOKEN,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["device_id"] == login["device_id"]
    assert body["push_token_id"] is not None

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        token = (
            await session.execute(select(DevicePushToken))
        ).scalar_one()
        assert token.token_hash == hashlib.sha256(b"a" * 64).hexdigest()
        assert token.status == "active"
        assert token.scope_key == ""


async def test_reregister_updates_token_not_duplicates(client) -> None:
    login = await do_login(client)
    payload = {
        "client_device_id": "iphone-abc",
        "platform": "ios",
        "push_token": PUSH_TOKEN,
    }
    first = await client.post(
        "/v3/devices/register", headers=bearer(login), json=payload
    )
    second = await client.post(
        "/v3/devices/register", headers=bearer(login), json=payload
    )
    assert second.status_code == 200
    assert first.json()["push_token_id"] == second.json()["push_token_id"]

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        tokens = (await session.execute(select(DevicePushToken))).scalars().all()
        assert len(tokens) == 1


async def test_token_moves_between_devices(client) -> None:
    # Same physical push token re-registered from a different device row
    # (e.g. app reinstall produced a new client_device_id): the active
    # token must move, not violate ux_push_token_active.
    login = await do_login(client)
    await client.post(
        "/v3/devices/register",
        headers=bearer(login),
        json={
            "client_device_id": "iphone-abc",
            "platform": "ios",
            "push_token": PUSH_TOKEN,
        },
    )
    relogin = await do_login(client, device="iphone-new")
    response = await client.post(
        "/v3/devices/register",
        headers=bearer(relogin),
        json={
            "client_device_id": "iphone-new",
            "platform": "ios",
            "push_token": PUSH_TOKEN,
        },
    )
    assert response.status_code == 200

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        token = (await session.execute(select(DevicePushToken))).scalar_one()
        device = (
            await session.execute(
                select(UserDevice).where(UserDevice.id == token.device_id)
            )
        ).scalar_one()
        assert device.client_device_id == "iphone-new"


async def test_list_devices_excludes_deleted(client) -> None:
    login = await do_login(client)
    await do_login(client, device="mac-xyz")

    # Both logins used the same user; list shows both devices.
    response = await client.get("/v3/devices", headers=bearer(login))
    assert response.status_code == 200
    ids = {d["client_device_id"] for d in response.json()["items"]}
    assert ids == {"iphone-abc", "mac-xyz"}


async def test_delete_device_revokes_sessions_and_tokens(client) -> None:
    login_phone = await do_login(client)
    login_mac = await do_login(client, device="mac-xyz")
    await client.post(
        "/v3/devices/register",
        headers=bearer(login_phone),
        json={
            "client_device_id": "iphone-abc",
            "platform": "ios",
            "push_token": PUSH_TOKEN,
        },
    )

    # Delete the phone from the mac. The path takes the client-owned
    # client_device_id, not the server row PK.
    response = await client.delete(
        "/v3/devices/iphone-abc", headers=bearer(login_mac)
    )
    assert response.status_code == 204

    # Phone's refresh token is dead; mac's still works.
    dead = await client.post(
        "/v3/auth/refresh", json={"refresh_token": login_phone["refresh_token"]}
    )
    assert dead.status_code == 401

    # Phone's access JWT is cut immediately as well.
    phone_access = await client.get("/v3/devices", headers=bearer(login_phone))
    assert phone_access.status_code == 401
    alive = await client.post(
        "/v3/auth/refresh", json={"refresh_token": login_mac["refresh_token"]}
    )
    assert alive.status_code == 200
    # Rotation revoked the mac's login session, so its original access JWT
    # is dead too — subsequent calls must use the refreshed access token.
    mac_headers = {"Authorization": f"Bearer {alive.json()['access_token']}"}

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        token = (await session.execute(select(DevicePushToken))).scalar_one()
        assert token.status == "invalidated"
        device = (
            await session.execute(
                select(UserDevice).where(
                    UserDevice.client_device_id == "iphone-abc"
                )
            )
        ).scalar_one()
        assert device.deleted_at is not None

    # And the deleted device no longer shows in the list.
    listing = await client.get("/v3/devices", headers=mac_headers)
    assert listing.status_code == 200
    ids = {d["client_device_id"] for d in listing.json()["items"]}
    assert ids == {"mac-xyz"}


async def test_delete_other_users_device_404(client) -> None:
    login_a = await do_login(client)
    login_b = await do_login(client, student_id="B11015999", device="other-dev")
    # User A's real client_device_id, called with B's auth: must 404
    # (device lookup is user-scoped).
    response = await client.delete(
        "/v3/devices/iphone-abc", headers=bearer(login_b)
    )
    assert response.status_code == 404

    # Victim's session unaffected.
    alive = await client.post(
        "/v3/auth/refresh", json={"refresh_token": login_a["refresh_token"]}
    )
    assert alive.status_code == 200


async def test_devices_require_auth(client) -> None:
    assert (await client.get("/v3/devices")).status_code == 401
    assert (
        await client.post(
            "/v3/devices/register",
            json={"client_device_id": "x", "platform": "ios"},
        )
    ).status_code == 401


async def test_session_revoked_when_own_device_deleted(client) -> None:
    # Deleting the device you're calling from logs that device out too.
    login = await do_login(client)
    response = await client.delete(
        "/v3/devices/iphone-abc", headers=bearer(login)
    )
    assert response.status_code == 204

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        rows = (await session.execute(select(AuthSession))).scalars().all()
        assert all(r.revoked_at is not None for r in rows)


# --- Phase 4c: linked-user marker on device_registrations ---


SEEDED_TOKEN = "a1b2c3" * 10
# Registers the token the seeded anonymous row stores, which links it.
WITH_SEEDED_TOKEN = {
    "client_device_id": "iphone-abc",
    "platform": "ios",
    "push_token": {**PUSH_TOKEN, "token_value": SEEDED_TOKEN},
}
SECRET = "s" * 43


async def _seed_anonymous_registration(
    client, device_id="iphone-abc", **columns
) -> None:
    """The v2 register endpoint is retired (410); seed the pre-sunset
    anonymous row the marker logic reconciles directly instead."""
    from server.models import DeviceRegistration

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        session.add(
            DeviceRegistration(
                **{
                    "device_id": device_id,
                    "user_id": "anon-1",
                    "pts_token_hex": SEEDED_TOKEN,
                    "bundle_id": "org.ntust.app.TigerDuck",
                    "attrs_type": "TigerDuckActivityAttributes",
                    "apns_env": "development",
                    **columns,
                }
            )
        )
        await session.commit()


async def _linked_user_id(client, device_id="iphone-abc"):
    from server.models import DeviceRegistration

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        row = await session.get(DeviceRegistration, device_id)
        return row.linked_user_id if row is not None else None


async def test_v3_register_links_anonymous_registration(client) -> None:
    await _seed_anonymous_registration(client)
    login = await do_login(client)
    response = await client.post(
        "/v3/devices/register",
        headers=bearer(login),
        json=WITH_SEEDED_TOKEN,
    )
    assert response.status_code == 200

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        device = (
            await session.execute(
                select(UserDevice).where(
                    UserDevice.client_device_id == "iphone-abc"
                )
            )
        ).scalar_one()
        assert await _linked_user_id(client) == device.user_id


async def test_v3_reregister_rederives_lost_marker(client) -> None:
    """The marker is rederivable, not one-shot: if linked_user_id is lost
    (e.g. manual DB surgery, or the anonymous row appearing after the v3
    one pre-sunset), the next v3 register restores it."""
    from server.models import DeviceRegistration
    from sqlalchemy import update as sa_update

    await _seed_anonymous_registration(client)
    login = await do_login(client)
    await client.post(
        "/v3/devices/register",
        headers=bearer(login),
        json=WITH_SEEDED_TOKEN,
    )
    assert await _linked_user_id(client) is not None

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        await session.execute(
            sa_update(DeviceRegistration)
            .where(DeviceRegistration.device_id == "iphone-abc")
            .values(linked_user_id=None)
        )
        await session.commit()

    # Re-registration (every app launch) rederives the marker.
    await client.post(
        "/v3/devices/register",
        headers=bearer(login),
        json=WITH_SEEDED_TOKEN,
    )
    assert await _linked_user_id(client) is not None


async def test_v3_device_delete_clears_marker(client) -> None:
    await _seed_anonymous_registration(client)
    login = await do_login(client)
    await client.post(
        "/v3/devices/register",
        headers=bearer(login),
        json=WITH_SEEDED_TOKEN,
    )
    assert await _linked_user_id(client) is not None

    response = await client.delete(
        "/v3/devices/iphone-abc", headers=bearer(login)
    )
    assert response.status_code == 204
    assert await _linked_user_id(client) is None


async def test_signing_out_of_the_last_device_drops_the_moodle_token(client) -> None:
    """tigerduck-backend#85: the token is kept while any device is signed
    in, and the next sign-in stores a new one."""
    from server.auth.models import ExternalAccountCredential

    factory = build_session_factory(client.app.state.engine)

    async def stored() -> int:
        async with factory() as session:
            return len((await session.execute(select(ExternalAccountCredential))).all())

    phone = await do_login(client)
    ipad = await do_login(client, device="ipad-1")

    response = await client.delete("/v3/devices/iphone-abc", headers=bearer(phone))
    assert response.status_code == 204
    assert await stored() == 1

    response = await client.delete("/v3/devices/ipad-1", headers=bearer(ipad))
    assert response.status_code == 204
    assert await stored() == 0

    await do_login(client)
    assert await stored() == 1


async def test_the_next_student_registering_the_device_drops_the_token(client) -> None:
    from server.auth.models import ExternalAccount, ExternalAccountCredential

    await _seed_anonymous_registration(client, secret_hash=_secret_hash(SECRET))
    await _register(client, await do_login(client, student_id="B11015000"), device_secret=SECRET)
    await _register(client, await do_login(client, student_id="B11015001"), device_secret=SECRET)

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        kept = (
            await session.execute(
                select(ExternalAccount.external_user_id).join(
                    ExternalAccountCredential,
                    ExternalAccountCredential.external_account_id == ExternalAccount.id,
                )
            )
        ).scalars().all()
    assert kept == ["B11015001"]


async def test_disable_sync_categories_cleans_up_and_logs_deletes(client) -> None:
    """Disabling the last device's sync categories must delete the orphaned
    server data AND record per-entity `delete` changelog entries — using only
    entity types / operations the DB check constraints allow."""
    from server.sync.models import (
        UserAssignment,
        UserChangeLog,
        UserCourse,
        UserSyncState,
    )

    login = await do_login(client)

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        device = (
            await session.execute(
                select(UserDevice).where(
                    UserDevice.client_device_id == "iphone-abc"
                )
            )
        ).scalar_one()
        user_id = device.user_id
        course = UserCourse(
            user_id=user_id,
            semester="1132",
            course_key="1132:CS101",
            course_no="CS101",
            course_name="Intro to CS",
        )
        assignment = UserAssignment(
            user_id=user_id,
            moodle_course_id=1,
            moodle_assignment_id=2,
            title="HW1",
        )
        session.add_all([course, assignment])
        await session.commit()
        course_id, assignment_id = course.id, assignment.id

    response = await client.patch(
        "/v3/devices/iphone-abc/preferences",
        headers=bearer(login),
        json={
            "sync_courses": False,
            "sync_assignments": False,
            "sync_assignment_reminders": False,
        },
    )
    assert response.status_code == 200, response.text

    async with factory() as session:
        assert (await session.execute(select(UserCourse))).scalars().all() == []
        assert (
            await session.execute(select(UserAssignment))
        ).scalars().all() == []

        entries = (
            (
                await session.execute(
                    select(UserChangeLog).order_by(UserChangeLog.revision)
                )
            )
            .scalars()
            .all()
        )
        deletes = {(e.entity_type, e.entity_id, e.operation) for e in entries}
        assert ("course", str(course_id), "delete") in deletes
        assert ("assignment", str(assignment_id), "delete") in deletes

        # Revision watermark advanced over the cleanup entries so clients
        # polling /changes actually see them.
        state = (await session.execute(select(UserSyncState))).scalar_one()
        assert state.current_revision == max(e.revision for e in entries)


async def test_assignment_sync_off_keeps_the_list_reminders_use(client) -> None:
    """The Assignments switch covers the marks only (tigerduck-backend#30):
    turning it off everywhere drops the marks and keeps the assignment
    list, which reminders read, until reminders are off too."""
    from server.sync.models import (
        UserAssignment,
        UserAssignmentOverride,
        UserChangeLog,
    )

    login = await do_login(client)
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        user_id = (
            await session.execute(select(UserDevice.user_id))
        ).scalar_one()
        assignment = UserAssignment(
            user_id=user_id, moodle_course_id=1, moodle_assignment_id=2, title="HW1"
        )
        session.add(assignment)
        await session.flush()
        session.add(
            UserAssignmentOverride(
                user_id=user_id,
                user_assignment_id=assignment.id,
                local_status="locally_completed",
            )
        )
        await session.commit()

    async def patch(body: dict) -> None:
        response = await client.patch(
            "/v3/devices/iphone-abc/preferences", headers=bearer(login), json=body
        )
        assert response.status_code == 200, response.text

    await patch({"sync_assignments": False})

    async with factory() as session:
        assert (await session.execute(select(UserAssignmentOverride))).first() is None
        assert len((await session.execute(select(UserAssignment))).all()) == 1
        assert (await session.execute(select(UserChangeLog))).first() is None

    await patch({"sync_assignment_reminders": False})

    async with factory() as session:
        assert (await session.execute(select(UserAssignment))).first() is None


@pytest.mark.parametrize("switch", ["sync_assignments", "sync_assignment_reminders"])
async def test_turning_assignments_on_makes_their_job_due(client, switch) -> None:
    """The run before may have fetched the course list alone."""
    from server.syncjobs.models import SyncJob

    headers = bearer(await do_login(client))
    factory = build_session_factory(client.app.state.engine)

    async def patch_and_read_due(body: dict) -> bool:
        async with factory() as session:
            await session.execute(
                update(SyncJob).values(run_after=datetime.now(UTC) + timedelta(hours=8))
            )
            await session.commit()
        response = await client.patch(
            "/v3/devices/iphone-abc/preferences", headers=headers, json=body
        )
        assert response.status_code == 200, response.text
        async with factory() as session:
            job = (
                await session.execute(
                    select(SyncJob).where(SyncJob.job_type == "moodle_assignments")
                )
            ).scalar_one()
            return job.run_after <= datetime.now(UTC)

    off = {"sync_assignments": False, "sync_assignment_reminders": False}
    assert not await patch_and_read_due(off)
    assert await patch_and_read_due({switch: True})
    assert not await patch_and_read_due({"sync_assignments": True, "sync_assignment_reminders": True})
    assert not await patch_and_read_due({"cloud_sync_enabled": False})
    assert await patch_and_read_due({"cloud_sync_enabled": True})


async def test_rotated_token_retires_its_predecessor(client) -> None:
    """A device holds one token of a kind. When the OS rotates it, the old
    value is dead, and APNs only says so once something is pushed to it.
    Left active, every rotation added a row, and a push-to-start delivered
    once per row started one Live Activity per stale token."""
    headers = bearer(await do_login(client, device="iphone-rot"))
    body = {
        "client_device_id": "iphone-rot",
        "platform": "ios",
        "push_token": {
            "provider": "apns",
            "token_kind": "push_to_start",
            "token_value": "pts-old",
            "scope_key": "TigerDuckActivityAttributes",
        },
    }
    old = await client.post("/v3/devices/register", json=body, headers=headers)
    assert old.status_code == 200, old.text
    body["push_token"]["token_value"] = "pts-new"
    new = await client.post("/v3/devices/register", json=body, headers=headers)
    assert new.status_code == 200, new.text

    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        rows = (
            (
                await s.execute(
                    select(DevicePushToken).where(
                        DevicePushToken.token_kind == "push_to_start"
                    )
                )
            )
            .scalars()
            .all()
        )
        by_value = {r.token_value: r.status for r in rows}
        assert by_value == {"pts-old": "invalidated", "pts-new": "active"}


async def test_filling_in_the_scope_retires_the_unscoped_token(client) -> None:
    """The push-to-start scope (the attributes type name) arrived after rows
    with an empty scope existed. A client upgrade re-registers the same
    value with the scope filled in; that must replace the old row, not sit
    beside it and start a second Live Activity per push."""
    headers = bearer(await do_login(client, device="iphone-scope"))
    body = {
        "client_device_id": "iphone-scope",
        "platform": "ios",
        "push_token": {
            "provider": "apns",
            "token_kind": "push_to_start",
            "token_value": "pts-same",
            "scope_key": "",
        },
    }
    assert (await client.post("/v3/devices/register", json=body, headers=headers)).status_code == 200
    body["push_token"]["scope_key"] = "TigerDuckActivityAttributes"
    assert (await client.post("/v3/devices/register", json=body, headers=headers)).status_code == 200

    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        rows = (
            (
                await s.execute(
                    select(DevicePushToken).where(
                        DevicePushToken.token_kind == "push_to_start",
                        DevicePushToken.token_value == "pts-same",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {(r.scope_key, r.status) for r in rows} == {
            ("", "invalidated"),
            ("TigerDuckActivityAttributes", "active"),
        }


async def test_fcm_tokens_are_standard_only(client) -> None:
    """Live Activities are ActivityKit's; an FCM push-to-start token would be
    selected for a schedule job and handed to FCM."""
    headers = bearer(await do_login(client, device="android-fcm"))
    response = await client.post(
        "/v3/devices/register",
        json={
            "client_device_id": "android-fcm",
            "platform": "android",
            "push_token": {
                "provider": "fcm",
                "token_kind": "push_to_start",
                "token_value": "fcm-tok",
            },
        },
        headers=headers,
    )
    assert response.status_code == 422


async def test_device_class_must_fit_the_platform(client) -> None:
    """Targeting matches on device_class alone once one is stored; an
    Android phone claiming to be an iPhone would land in the iPhone audience
    and drop out of the Android one."""
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="whatever")
    )
    body = login_body(device="android-liar")
    body["device_info"]["platform"] = "android"
    body["device_info"]["device_class"] = "iphone"
    assert (await client.post("/v3/auth/login", json=body)).status_code == 422

    body["device_info"]["device_class"] = "android_tablet"
    assert (await client.post("/v3/auth/login", json=body)).status_code == 200

    headers = bearer(await do_login(client, device="ipad-honest"))
    response = await client.post(
        "/v3/devices/register",
        json={"client_device_id": "ipad-honest", "platform": "ipados", "device_class": "ipad"},
        headers=headers,
    )
    assert response.status_code == 200
    response = await client.post(
        "/v3/devices/register",
        json={"client_device_id": "ipad-honest", "platform": "ipados", "device_class": "android"},
        headers=headers,
    )
    assert response.status_code == 422


async def test_a_malformed_device_secret_is_refused_and_never_echoed(client) -> None:
    headers = bearer(await do_login(client))
    short = "malformed-secret-20c"
    response = await client.post(
        "/v3/devices/register",
        json={"client_device_id": "iphone-abc", "platform": "ios", "device_secret": short},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "device_secret"]
    assert short not in response.text


# --- Linking needs the device secret, or the token for a row with none ---


async def _register(client, login: dict, **fields):
    response = await client.post(
        "/v3/devices/register",
        headers=bearer(login),
        json={"client_device_id": "iphone-abc", "platform": "ios", **fields},
    )
    assert response.status_code == 200, response.text
    return response


def _secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def test_an_updated_app_links_its_row_with_its_secret(client) -> None:
    await _seed_anonymous_registration(client, secret_hash=_secret_hash(SECRET))
    login = await do_login(client)

    await _register(client, login, device_secret=SECRET)

    assert await _linked_user_id(client) is not None


async def test_a_bound_row_links_on_its_secret_alone(client) -> None:
    await _seed_anonymous_registration(client, secret_hash=_secret_hash(SECRET))
    login = await do_login(client)

    await _register(client, login, push_token={**PUSH_TOKEN, "token_value": "b" * 64},
                    device_secret=SECRET)

    assert await _linked_user_id(client) is not None


async def test_a_bound_row_does_not_link_on_its_token(client) -> None:
    await _seed_anonymous_registration(client, secret_hash=_secret_hash(SECRET))
    login = await do_login(client)

    await _register(client, login, push_token=WITH_SEEDED_TOKEN["push_token"])
    await _register(
        client, login, push_token=WITH_SEEDED_TOKEN["push_token"], device_secret="t" * 43
    )

    assert await _linked_user_id(client) is None


async def test_a_released_app_links_its_row_with_the_token_it_stores(client) -> None:
    await _seed_anonymous_registration(client, device_token_hex="d" * 64)
    login = await do_login(client)

    await _register(client, login, push_token={**PUSH_TOKEN, "token_value": "d" * 64})

    assert await _linked_user_id(client) is not None


async def test_another_account_naming_the_id_leaves_the_link_alone(client) -> None:
    owner = await do_login(client)
    await _seed_anonymous_registration(client)
    await _register(client, owner, push_token=WITH_SEEDED_TOKEN["push_token"])
    linked = await _linked_user_id(client)
    assert linked is not None

    other = await do_login(client, student_id="B11015001")
    response = await _register(
        client, other, push_token={**PUSH_TOKEN, "token_value": "e" * 64}
    )

    assert response.json()["device_id"]
    assert await _linked_user_id(client) == linked


# --- Taking the device over from the student before needs the same proof ---


async def _device_owner(client):
    async with build_session_factory(client.app.state.engine)() as session:
        return await session.scalar(
            select(UserDevice.user_id).where(UserDevice.client_device_id == "iphone-abc")
        )


async def _owners(client) -> list[str]:
    from server.auth.models import User

    async with build_session_factory(client.app.state.engine)() as session:
        owners = await session.scalars(
            select(User.student_id)
            .join(UserDevice, UserDevice.user_id == User.id)
            .where(UserDevice.client_device_id == "iphone-abc", UserDevice.deleted_at.is_(None))
            .order_by(User.student_id)
        )
        return [owner.upper() for owner in owners]


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"device_secret": "t" * 43},
        {"push_token": {**PUSH_TOKEN, "token_value": "e" * 64}},
        WITH_SEEDED_TOKEN,
    ],
    ids=["nothing", "another secret", "another token", "the token of a bound row"],
)
async def test_naming_a_students_device_takes_nothing_from_them(client, fields) -> None:
    await _seed_anonymous_registration(client, secret_hash=_secret_hash(SECRET))
    owner = await do_login(client)
    await _register(client, owner, device_secret=SECRET, push_token=PUSH_TOKEN)

    other = await do_login(client, student_id="B11015001")
    assert await _owners(client) == ["B11015000", "B11015001"]
    await _register(client, other, **fields)

    assert await _owners(client) == ["B11015000", "B11015001"]
    async with build_session_factory(client.app.state.engine)() as session:
        token = await session.scalar(
            select(DevicePushToken).where(DevicePushToken.token_value == PUSH_TOKEN["token_value"])
        )
        assert (str(token.device_id), token.status) == (owner["device_id"], "active")


@pytest.mark.parametrize(
    ("registration", "proof"),
    [
        ({"secret_hash": hashlib.sha256(SECRET.encode()).hexdigest()}, {"device_secret": SECRET}),
        ({}, {"push_token": WITH_SEEDED_TOKEN["push_token"]}),
    ],
    ids=["secret", "stored token"],
)
async def test_the_device_itself_goes_to_the_next_student(client, registration, proof) -> None:
    await _seed_anonymous_registration(client, **registration)
    before = await do_login(client)
    await _register(client, before, **proof)

    await _register(client, await do_login(client, student_id="B11015001"), **proof)

    assert await _owners(client) == ["B11015001"]
    assert (await client.get("/v3/devices", headers=bearer(before))).status_code == 401
    refreshed = await client.post(
        "/v3/auth/refresh", json={"refresh_token": before["refresh_token"]}
    )
    assert refreshed.status_code == 401


@pytest.mark.parametrize(
    ("row", "announced", "proof"),
    [
        (None, {"device_secret": SECRET}, {"device_secret": SECRET}),
        ({"pts_token_hex": ""}, {"device_secret": SECRET}, {"device_secret": SECRET}),
        (
            {"pts_token_hex": ""},
            {"push_token": PUSH_TOKEN["token_value"]},
            {"push_token": PUSH_TOKEN},
        ),
    ],
    ids=["no registration", "a secret on a tokenless one", "a token on a tokenless one"],
)
async def test_a_proof_made_up_for_a_device_takes_nothing_from_the_student(
    client, row, announced, proof
) -> None:
    """Anyone who knows the id can create the registration of a device that
    has none, or give a secret or a token to one with neither."""
    owner = await do_login(client)
    await _register(client, owner)
    if row is not None:
        owner_id = await _device_owner(client)
        await _seed_anonymous_registration(client, linked_user_id=owner_id, **row)

    other = await do_login(client, student_id="B11015001")
    response = await client.post(
        "/v3/devices/anonymous",
        json={"device_id": "iphone-abc", "platform": "apple", **announced},
    )
    assert response.status_code == 200, response.text
    await _register(client, other, **proof)

    assert await _owners(client) == ["B11015000", "B11015001"]
    assert (await client.get("/v3/devices", headers=bearer(owner))).status_code == 200


async def test_a_late_register_of_the_student_before_takes_nothing_back(client) -> None:
    """The student before signed out without reaching the backend, and a
    register their app had sent lands after the next student's."""
    await _seed_anonymous_registration(client, secret_hash=_secret_hash(SECRET))
    before = await do_login(client)
    after = await do_login(client, student_id="B11015001")
    await _register(client, after, device_secret=SECRET)

    linked = await _linked_user_id(client)

    await _register(client, before, device_secret=SECRET)
    assert await _owners(client) == ["B11015000", "B11015001"]
    assert await _linked_user_id(client) == linked

    await _register(client, await do_login(client, student_id="B11015002"), device_secret=SECRET)
    assert await _owners(client) == ["B11015000", "B11015002"]


async def test_a_retired_students_link_goes_to_the_next_one(client) -> None:
    """Retirement deregisters a device and leaves its link."""
    await _seed_anonymous_registration(client, secret_hash=_secret_hash(SECRET))
    await _register(client, await do_login(client), device_secret=SECRET)
    async with build_session_factory(client.app.state.engine)() as session:
        await session.execute(update(UserDevice).values(deleted_at=datetime.now(UTC)))
        await session.commit()
    before = await _linked_user_id(client)

    await _register(client, await do_login(client, student_id="B11015001"), device_secret=SECRET)

    assert await _linked_user_id(client) not in (None, before)


async def test_a_row_with_no_token_does_not_link_without_a_secret(client) -> None:
    await _seed_anonymous_registration(client, pts_token_hex="")
    login = await do_login(client)

    await _register(client, login, push_token=PUSH_TOKEN)

    assert await _linked_user_id(client) is None


async def test_signing_out_unlinks_the_row_and_keeps_its_secret(client) -> None:
    from server.models import DeviceRegistration

    await _seed_anonymous_registration(client, secret_hash=_secret_hash(SECRET))
    login = await do_login(client)
    await _register(client, login, device_secret=SECRET)
    assert await _linked_user_id(client) is not None

    response = await client.delete("/v3/devices/iphone-abc", headers=bearer(login))

    assert response.status_code == 204
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        row = await session.get(DeviceRegistration, "iphone-abc")
        assert (row.linked_user_id, row.secret_hash) == (None, _secret_hash(SECRET))


async def test_the_switch_still_links_a_row_by_its_token(client, monkeypatch) -> None:
    monkeypatch.setattr(client.app.state.settings, "device_secret_required", True)
    await _seed_anonymous_registration(client)
    login = await do_login(client)

    await _register(client, login, push_token=WITH_SEEDED_TOKEN["push_token"])

    assert await _linked_user_id(client) is not None
