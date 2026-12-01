"""The portal's interventions on a student, on the admin listener
(docs/portal/MOCK-SPEC.md 2.7): each previews its before and after, runs
only on what the operator saw, and writes its history row and an audit row
with the reason code only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, func, select

from server.admin_audit import AdminAuditLog, AdminPreview
from server.auth.models import (
    AdminSyncOverride,
    AuthSession,
    DevicePushToken,
    ExternalAccount,
    ExternalAccountCredential,
    PushJob,
    StudentIntervention,
    User,
    UserDevice,
)
from server.auth.switch_overrides import release_reported
from server.push.custom_push_targeting import TargetFilter, resolve_signed_in_targets
from server.routes import student_interventions
from server.sync.changelog import lock_sync_state
from server.sync.models import UserChangeLog, UserCourse, UserCourseOverride
from server.sync.shared_data import count_shared_data
from server.syncjobs.devices import has_syncing_device
from server.syncjobs.models import SyncJob
from server.tests.test_user_devices_v3 import bearer, do_login

pytestmark = pytest.mark.asyncio(loop_scope="session")

ACTOR = {"X-Admin-Actor": "ops@example.com"}
NOW = datetime.now(UTC)
WHY = {"reason_code": "support_case", "reason": "Student reports no reminders"}


async def _student(admin_client) -> tuple[uuid.UUID, uuid.UUID]:
    async with admin_client.app.state.session_factory() as s:
        user = User(student_id="B11000001", display_name="Wang")
        s.add(user)
        await s.flush()
        account = ExternalAccount(user_id=user.id, provider="ntust_sso", external_user_id="b1")
        phone = UserDevice(
            user_id=user.id, client_device_id="C-1", platform="ios", device_model="iPhone17,1",
            cloud_sync_enabled=True, last_seen_at=NOW,
        )
        s.add_all([account, phone])
        await s.flush()
        s.add(DevicePushToken(
            device_id=phone.id, provider="apns", token_kind="standard", environment="production",
            token_hash="h1", token_value="t", status="active",
        ))
        s.add(SyncJob(user_id=user.id, external_account_id=account.id, job_type="ntust_courses"))
        await s.commit()
        return user.id, phone.id


async def _preview(admin_client, user_id, body: dict) -> dict:
    shown = await admin_client.post(
        f"/admin/students/{user_id}/interventions/preview", json=body, headers=ACTOR
    )
    assert shown.status_code == 200, shown.text
    return shown.json()


async def _take(admin_client, user_id, shown: dict, why: dict = WHY):
    return await admin_client.post(
        f"/admin/students/{user_id}/interventions",
        json={"request_id": shown["request_id"], **why}, headers=ACTOR,
    )


async def _run(admin_client, user_id, body: dict):
    shown = await _preview(admin_client, user_id, body)
    return shown, await _take(admin_client, user_id, shown)


async def _undo(admin_client, user_id, intervention_id):
    return await admin_client.post(
        f"/admin/students/{user_id}/interventions/{intervention_id}/undo", json=WHY, headers=ACTOR
    )


async def _one(admin_client, query):
    async with admin_client.app.state.session_factory() as s:
        return (await s.execute(query)).scalars().all()


async def test_a_switch_override_holds_until_the_app_reports_it(admin_client):
    user_id, phone = await _student(admin_client)
    body = {"action": "sync_switch", "device_id": str(phone), "switch": "cloud_sync", "value": False}

    shown, ran = await _run(admin_client, user_id, body)

    assert shown["rows"] == [{"label": "Cloud sync", "before": "On (app)", "after": "Off (admin)"}]
    assert ran.status_code == 200, ran.text
    entry = ran.json()["entry"]
    assert (entry["title"], entry["intervention"]["undo"], entry["intervention"]["switch"]) == (
        "Set Cloud sync Off", "available", "cloud_sync",
    )
    factory = admin_client.app.state.session_factory
    async with factory() as s:
        device = await s.get(UserDevice, phone)
        # The device's own column keeps the app's value; the server acts on the override.
        assert device.cloud_sync_enabled is True
        syncing = await s.scalar(select(has_syncing_device(
            admin_client.app.state.settings, NOW, User.id
        )).where(User.id == user_id))
        assert syncing is False
        audit = (await s.execute(select(AdminAuditLog))).scalars().one()
        assert (audit.action, audit.reason_code, audit.detail) == ("sync_switch.override", "support_case", {})
        row = (await s.execute(select(StudentIntervention))).scalars().one()
        assert (row.reason, row.before["value"], row.after["value"]) == (
            "Student reports no reminders", "On (app)", "Off (admin)",
        )

        await release_reported(s, device, {"cloud_sync": True}, NOW)
        await s.commit()
        override = (await s.execute(select(AdminSyncOverride))).scalars().one()
        assert override.released_by == "app_report"

    undone = await _undo(admin_client, user_id, entry["intervention"]["id"])
    assert undone.status_code == 409


async def test_an_override_and_its_undo_lock_the_device_before_the_override(admin_client):
    # The app's switch report locks them in this order; the other would deadlock with it.
    user_id, phone = await _student(admin_client)
    body = {"action": "sync_switch", "device_id": str(phone), "switch": "cloud_sync", "value": False}
    locks: list[str] = []

    def seen(conn, cursor, statement, *args):
        if "FOR UPDATE" in statement:
            locks.extend(t for t in ("user_devices", "admin_sync_overrides") if f"FROM {t}" in statement)

    engine = admin_client.app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", seen)
    try:
        _, ran = await _run(admin_client, user_id, body)
        assert ran.status_code == 200, ran.text
        ran_locks, locks[:] = list(locks), []
        undone = await _undo(admin_client, user_id, ran.json()["entry"]["intervention"]["id"])
        assert undone.status_code == 200, undone.text
    finally:
        event.remove(engine, "before_cursor_execute", seen)

    assert ran_locks == ["user_devices", "admin_sync_overrides"] * 2
    assert locks == ["user_devices", "admin_sync_overrides"]


async def test_an_override_is_undone_while_it_holds(admin_client):
    user_id, phone = await _student(admin_client)
    _, ran = await _run(admin_client, user_id, {
        "action": "sync_switch", "device_id": str(phone), "switch": "server_push", "value": False,
    })
    done = ran.json()["entry"]["intervention"]["id"]

    undone = await _undo(admin_client, user_id, done)
    again = await _undo(admin_client, user_id, done)

    assert undone.status_code == 200, undone.text
    assert undone.json()["entry"]["title"] == "Override undone"
    assert again.status_code == 409
    override = (await _one(admin_client, select(AdminSyncOverride)))[0]
    assert override.released_by == "undo"
    rows = await _one(admin_client, select(StudentIntervention).order_by(StudentIntervention.id))
    assert rows[0].undone_by == rows[1].id
    actions = await _one(admin_client, select(AdminAuditLog.action).order_by(AdminAuditLog.id))
    assert actions == ["sync_switch.override", "sync_switch.undo"]


async def test_a_run_is_refused_when_what_the_operator_saw_changed(admin_client):
    user_id, phone = await _student(admin_client)
    body = {"action": "sync_switch", "device_id": str(phone), "switch": "cloud_sync", "value": False}
    shown = await _preview(admin_client, user_id, body)
    async with admin_client.app.state.session_factory() as s:
        (await s.get(UserDevice, phone)).cloud_sync_enabled = False
        await s.commit()

    ran = await _take(admin_client, user_id, shown)

    assert ran.status_code == 409
    assert await _one(admin_client, select(func.count()).select_from(StudentIntervention)) == [0]


async def test_sync_jobs_run_again_and_stuck_ones_are_taken_back(admin_client):
    user_id, _ = await _student(admin_client)
    factory = admin_client.app.state.session_factory
    async with factory() as s:
        job = (await s.execute(select(SyncJob))).scalars().one()
        job.status, job.attempts, job.run_after = "failed", 3, NOW + timedelta(days=1)
        await s.commit()

    _, ran = await _run(admin_client, user_id, {"action": "rerun_sync"})
    assert ran.status_code == 200, ran.text
    job = (await _one(admin_client, select(SyncJob)))[0]
    assert (job.status, job.attempts) == ("pending", 0)
    assert job.run_after <= datetime.now(UTC)

    refused = await admin_client.post(
        f"/admin/students/{user_id}/interventions/preview", json={"action": "clear_stuck_jobs"},
        headers=ACTOR,
    )
    assert refused.status_code == 422
    async with factory() as s:
        job = (await s.execute(select(SyncJob))).scalars().one()
        job.status, job.locked_by, job.locked_at = "running", "w1", NOW - timedelta(minutes=11)
        await s.commit()
    shown, ran = await _run(admin_client, user_id, {"action": "clear_stuck_jobs"})
    assert shown["rows"][0]["before"] == "1: ntust_courses"
    assert ran.status_code == 200, ran.text
    job = (await _one(admin_client, select(SyncJob)))[0]
    assert (job.status, job.locked_at) == ("pending", None)


async def test_a_push_is_resent_and_a_test_push_goes_to_one_device(admin_client):
    user_id, phone = await _student(admin_client)
    async with admin_client.app.state.session_factory() as s:
        sent = PushJob(
            user_id=user_id, dedupe_key="system:account:1:reauth_required", channel="system",
            scenario="reauth_required", fire_at=NOW, available_at=NOW,
            payload={"kind": "reauth"}, status="sent",
        )
        s.add(sent)
        await s.commit()
        sent_id = sent.id

    shown, ran = await _run(admin_client, user_id, {"action": "resend_push", "push_job_id": sent_id})
    _, tested = await _run(admin_client, user_id, {"action": "test_push", "device_id": str(phone)})

    assert (shown["notifies"], shown["target"]) == (True, "Every device")
    assert ran.status_code == 200 and tested.status_code == 200
    jobs = await _one(admin_client, select(PushJob).where(PushJob.status == "pending").order_by(PushJob.id))
    assert jobs[0].dedupe_key.startswith("system:account:1:reauth_required:resend:")
    assert (jobs[0].payload, jobs[0].device_id) == ({"kind": "reauth"}, None)
    assert (jobs[1].channel, jobs[1].device_id, jobs[1].payload["kind"]) == (
        "custom", phone, "custom_push_popup",
    )


async def test_a_resent_popup_shows_again(admin_client):
    user_id, phone = await _student(admin_client)
    shown_once = "a" * 32
    async with admin_client.app.state.session_factory() as s:
        sent = PushJob(
            user_id=user_id, device_id=phone, dedupe_key=f"custom:{shown_once}:{phone}",
            channel="custom", scenario="custom", fire_at=NOW, available_at=NOW,
            payload={"kind": "custom_push_popup", "notification_id": shown_once}, status="sent",
        )
        s.add(sent)
        await s.commit()
        sent_id = sent.id

    shown, ran = await _run(admin_client, user_id, {"action": "resend_push", "push_job_id": sent_id})

    assert shown["target"] == "iPhone17,1 C-1"
    assert ran.status_code == 200, ran.text
    [again] = await _one(admin_client, select(PushJob).where(PushJob.status == "pending"))
    resend = again.payload["notification_id"]
    assert resend != shown_once and len(resend) == 32
    assert again.dedupe_key == f"custom:{shown_once}:{phone}:resend:{resend}"

    _, twice = await _run(admin_client, user_id, {"action": "resend_push", "push_job_id": again.id})

    assert twice.status_code == 200, twice.text
    last = (await _one(admin_client, select(PushJob).order_by(PushJob.id.desc())))[0]
    assert last.dedupe_key == f"custom:{shown_once}:{phone}:resend:{last.payload['notification_id']}"


async def test_an_id_past_bigint_is_refused(admin_client):
    user_id, _ = await _student(admin_client)

    resend = await admin_client.post(
        f"/admin/students/{user_id}/interventions/preview",
        json={"action": "resend_push", "push_job_id": 2**63}, headers=ACTOR,
    )
    undo = await _undo(admin_client, user_id, 2**63)

    assert (resend.status_code, undo.status_code) == (422, 422)


async def test_ending_a_session_ends_its_live_rival_too(admin_client):
    user_id, phone = await _student(admin_client)
    async with admin_client.app.state.session_factory() as s:
        a, b = (
            AuthSession(user_id=user_id, device_id=phone, refresh_token_hash=h,
                        issued_at=NOW, expires_at=NOW + timedelta(days=30))
            for h in ("ra", "rb")
        )
        s.add_all([a, b])
        await s.flush()
        a.replaced_by_session_id = b.id
        await s.commit()
        first = a.id

    _, ran = await _run(admin_client, user_id, {"action": "end_session", "session_id": str(first)})

    assert ran.status_code == 200, ran.text
    ended = await _one(admin_client, select(AuthSession.revoked_reason))
    assert ended == ["admin_revoked", "admin_revoked"]


async def test_a_device_is_deregistered_as_its_own_sign_out_does(admin_client):
    user_id, phone = await _student(admin_client)

    _, ran = await _run(admin_client, user_id, {"action": "deregister_device", "device_id": str(phone)})

    assert ran.status_code == 200, ran.text
    device = (await _one(admin_client, select(UserDevice)))[0]
    assert device.deleted_at is not None
    assert await _one(admin_client, select(DevicePushToken.status)) == ["invalidated"]


async def test_a_failed_moodle_sign_in_is_reset_only_with_a_stored_token(admin_client):
    user_id, _ = await _student(admin_client)
    factory = admin_client.app.state.session_factory
    async with factory() as s:
        account = (await s.execute(select(ExternalAccount))).scalars().one()
        account.credential_status, account.last_auth_error = "invalid", "credential_invalid"
        job = (await s.execute(select(SyncJob))).scalars().one()
        job.status = "disabled"
        await s.commit()
        account_id = account.id

    missing = await admin_client.post(
        f"/admin/students/{user_id}/interventions/preview", json={"action": "reset_moodle_sign_in"},
        headers=ACTOR,
    )
    assert missing.status_code == 409
    async with factory() as s:
        s.add(ExternalAccountCredential(
            external_account_id=account_id, encryption_key_id="k", ciphertext=b"c", nonce=b"n", aad="a",
        ))
        await s.commit()

    shown, ran = await _run(admin_client, user_id, {"action": "reset_moodle_sign_in"})

    assert shown["rows"][0]["before"] == "Failed (credential_invalid)"
    assert ran.status_code == 200, ran.text
    account = (await _one(admin_client, select(ExternalAccount)))[0]
    assert account.credential_status == "active"
    assert {j.status for j in await _one(admin_client, select(SyncJob))} == {"pending"}


async def test_shared_sync_data_is_counted_then_deleted(admin_client):
    user_id, _ = await _student(admin_client)
    async with admin_client.app.state.session_factory() as s:
        course = UserCourse(user_id=user_id, semester="1151", course_key="CS1", course_no="CS1", course_name="OS")
        s.add(course)
        await s.flush()
        s.add(UserCourseOverride(user_id=user_id, user_course_id=course.id, color_hex="#FF0000"))
        await s.commit()

    shown, ran = await _run(admin_client, user_id, {"action": "delete_sync_data"})

    removes = {r["label"]: r["count"] for r in shown["removes"]}
    assert (removes["Courses"], removes["Course colors"], removes["Custom course names"]) == (1, 1, 0)
    assert ran.status_code == 200, ran.text
    assert await _one(admin_client, select(func.count()).select_from(UserCourse)) == [0]
    logged = await _one(admin_client, select(UserChangeLog.operation))
    assert logged == ["delete"]


async def test_shared_sync_data_is_counted_under_the_sync_lock(admin_client, monkeypatch):
    user_id, _ = await _student(admin_client)
    calls: list[str] = []

    async def locked(session, user):
        calls.append("lock")
        return await lock_sync_state(session, user)

    async def counted(session, user):
        calls.append("count")
        return await count_shared_data(session, user)

    monkeypatch.setattr(student_interventions, "lock_sync_state", locked)
    monkeypatch.setattr(student_interventions, "count_shared_data", counted)

    await _preview(admin_client, user_id, {"action": "delete_sync_data"})

    assert calls == ["lock", "count"]


async def test_an_unknown_student_or_another_students_device_is_refused(admin_client):
    user_id, phone = await _student(admin_client)
    body = {"action": "test_push", "device_id": str(phone)}

    unknown = await admin_client.post(
        f"/admin/students/{uuid.uuid4()}/interventions/preview", json=body, headers=ACTOR
    )
    other = await admin_client.post(
        f"/admin/students/{user_id}/interventions/preview",
        json={**body, "device_id": str(uuid.uuid4())}, headers=ACTOR,
    )
    unreasoned = await admin_client.post(
        f"/admin/students/{user_id}/interventions",
        json={"request_id": str(uuid.uuid4())}, headers=ACTOR,
    )

    assert (unknown.status_code, other.status_code, unreasoned.status_code) == (404, 422, 422)


async def test_a_preview_runs_once_and_only_while_it_holds(admin_client):
    user_id, phone = await _student(admin_client)
    shown = await _preview(admin_client, user_id, {"action": "deregister_device", "device_id": str(phone)})
    late = await _preview(admin_client, user_id, {"action": "rerun_sync"})
    async with admin_client.app.state.session_factory() as s:
        held = await s.get(AdminPreview, uuid.UUID(late["request_id"]))
        held.expires_at = NOW - timedelta(minutes=1)
        await s.commit()

    first = await _take(admin_client, user_id, shown)
    again = await _take(admin_client, user_id, shown)
    other_reason = await _take(admin_client, user_id, shown, {**WHY, "reason": "Another"})
    other_student = await admin_client.post(
        f"/admin/students/{uuid.uuid4()}/interventions",
        json={"request_id": shown["request_id"], **WHY}, headers=ACTOR,
    )
    expired = await _take(admin_client, user_id, late)

    assert first.status_code == 200, first.text
    assert again.json() == first.json()
    assert (other_reason.status_code, other_student.status_code, expired.status_code) == (409, 404, 410)
    assert await _one(admin_client, select(func.count()).select_from(StudentIntervention)) == [1]
    assert await _one(admin_client, select(func.count()).select_from(AdminAuditLog)) == [1]


async def test_only_the_switches_the_server_acts_on_take_an_override(admin_client):
    user_id, phone = await _student(admin_client)

    refused = await admin_client.post(
        f"/admin/students/{user_id}/interventions/preview",
        json={"action": "sync_switch", "device_id": str(phone), "switch": "sync_courses", "value": False},
        headers=ACTOR,
    )

    assert refused.status_code == 422


async def test_a_test_push_goes_only_where_a_custom_push_would(admin_client):
    user_id, phone = await _student(admin_client)
    async with admin_client.app.state.session_factory() as s:
        token = (await s.execute(select(DevicePushToken))).scalars().one()
        token.status = "invalidated"
        await s.commit()

    no_token = await admin_client.post(
        f"/admin/students/{user_id}/interventions/preview",
        json={"action": "test_push", "device_id": str(phone)}, headers=ACTOR,
    )
    async with admin_client.app.state.session_factory() as s:
        (await s.execute(select(DevicePushToken))).scalars().one().status = "active"
        (await s.get(UserDevice, phone)).server_push_enabled = False
        await s.commit()
    push_off = await admin_client.post(
        f"/admin/students/{user_id}/interventions/preview",
        json={"action": "test_push", "device_id": str(phone)}, headers=ACTOR,
    )

    assert (no_token.status_code, push_off.status_code) == (422, 422)


async def test_a_server_push_override_takes_the_device_out_of_custom_pushes(admin_client):
    user_id, phone = await _student(admin_client)
    everyone = TargetFilter(target_classes=["iphone"], user_id=str(user_id))
    factory = admin_client.app.state.session_factory
    async with factory() as s:
        before = await resolve_signed_in_targets(s, everyone, NOW)

    _, ran = await _run(admin_client, user_id, {
        "action": "sync_switch", "device_id": str(phone), "switch": "server_push", "value": False,
    })

    assert ran.status_code == 200, ran.text
    async with factory() as s:
        after = await resolve_signed_in_targets(s, everyone, NOW)
        assert (await s.get(UserDevice, phone)).server_push_enabled is True
    assert ([t.device_id for t in before], after) == ([phone], [])


async def test_the_apps_own_routes_release_an_override(client, admin_client):
    login = await do_login(client)
    factory = admin_client.app.state.session_factory
    async with factory() as s:
        device = (await s.execute(select(UserDevice))).scalars().one()
        user_id, phone, app_sync = device.user_id, device.id, device.cloud_sync_enabled
    for switch in ("cloud_sync", "server_push"):
        _, ran = await _run(admin_client, user_id, {
            "action": "sync_switch", "device_id": str(phone), "switch": switch, "value": False,
        })
        assert ran.status_code == 200, ran.text

    changed = await client.patch(
        "/v3/devices/iphone-abc/preferences", headers=bearer(login),
        json={"cloud_sync_enabled": not app_sync},
    )
    signed_out = await client.delete("/v3/devices/iphone-abc", headers=bearer(login))

    assert (changed.status_code, signed_out.status_code) == (200, 204), changed.text
    released = await _one(admin_client, select(AdminSyncOverride).order_by(AdminSyncOverride.id))
    assert [(o.switch, o.released_by) for o in released] == [
        ("cloud_sync", "app_change"), ("server_push", "signed_out"),
    ]
