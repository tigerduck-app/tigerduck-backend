"""The portal's push check on the admin listener (Q18): the pipeline's own
recipient rules for one device and one kind, the first that fails named,
and when such a push is next due."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from server.admin_audit import AdminAuditLog
from server.auth.models import (
    AdminSyncOverride,
    DevicePushToken,
    PushJob,
    User,
    UserDevice,
)
from server.auth.schemas import ScheduleScenario
from server.feed_access import KEY as FEEDS_REQUIRE_SESSION
from server.push import pipeline
from server.push.dedupe import activity_end_key
from server.sync.models import UserBulletinSubscription
from server.system_settings import SystemSetting

pytestmark = pytest.mark.asyncio(loop_scope="session")

ACTOR = {"X-Admin-Actor": "ops@example.com"}
NOW = datetime.now(UTC)


async def _device(admin_client, *, platform="ios", app_version="4.1.0", token=True) -> tuple[uuid.UUID, uuid.UUID]:
    async with admin_client.app.state.session_factory() as s:
        user = User(student_id="B11000001", display_name="Wang")
        s.add(user)
        await s.flush()
        device = UserDevice(
            user_id=user.id, client_device_id="C-1", platform=platform, app_version=app_version,
            cloud_sync_enabled=True, sync_assignment_reminders=True,
        )
        s.add(device)
        await s.flush()
        if token:
            s.add(DevicePushToken(
                device_id=device.id, provider="apns", token_kind="standard",
                environment="production", token_hash="h1", token_value="t", status="active",
            ))
        await s.commit()
        return user.id, device.id


async def _check(admin_client, user_id, device_id, kind):
    resp = await admin_client.post(
        f"/admin/students/{user_id}/push-check",
        json={"device_id": str(device_id), "kind": kind}, headers=ACTOR,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _sync_wake(user_id, *, at: datetime, key: str) -> PushJob:
    return PushJob(
        user_id=user_id, dedupe_key=key, channel="system", scenario="sync_trigger",
        fire_at=at, available_at=at, payload={"kind": "sync_trigger"},
    )


async def test_a_wake_that_is_due_would_go_out(admin_client):
    user_id, device_id = await _device(admin_client)
    async with admin_client.app.state.session_factory() as s:
        s.add(_sync_wake(user_id, at=NOW + timedelta(hours=1), key="sync:x"))
        await s.commit()

    result = await _check(admin_client, user_id, device_id, "sync_wake")

    assert (result["verdict"], result["blocked_by"]) == ("would_send", None)
    assert [c["id"] for c in result["checks"]] == ["device", "token", "cloud_sync", "due"]
    assert result["next_at"] is not None
    async with admin_client.app.state.session_factory() as s:
        audit = (await s.execute(select(AdminAuditLog))).scalars().one()
    assert (audit.action, audit.target_device_id, audit.detail) == ("push.check", device_id, {"kind": "sync_wake"})


async def test_the_first_failing_rule_is_named(admin_client):
    user_id, android = await _device(admin_client, platform="android")

    result = await _check(admin_client, user_id, android, "assignment_reminder")

    assert (result["verdict"], result["blocked_by"]) == ("blocked", "iPhone or iPad")
    assert [c["id"] for c in result["checks"] if not c["ok"]][0] == "platform"


async def test_a_bulletin_needs_a_session_once_the_feeds_do(admin_client):
    user_id, device = await _device(admin_client)
    before = await _check(admin_client, user_id, device, "bulletin")
    async with admin_client.app.state.session_factory() as s:
        s.add(SystemSetting(key=FEEDS_REQUIRE_SESSION, value={"on": True}))
        await s.commit()

    after = await _check(admin_client, user_id, device, "bulletin")

    assert "session" not in [c["id"] for c in before["checks"]]
    assert (after["verdict"], after["blocked_by"]) == ("blocked", "Signed in")


async def test_an_operators_override_and_a_missing_token_block_as_the_pipeline_would(admin_client):
    user_id, device_id = await _device(admin_client, token=False)
    async with admin_client.app.state.session_factory() as s:
        s.add(AdminSyncOverride(
            user_id=user_id, device_id=device_id, switch="cloud_sync", value=False,
            app_value_before=True, created_by="ops",
        ))
        await s.commit()

    result = await _check(admin_client, user_id, device_id, "assignment_reminder")

    assert result["blocked_by"] == "Push token"
    failed = [c["id"] for c in result["checks"] if not c["ok"]]
    assert failed == ["token", "cloud_sync", "due"]


async def test_a_denied_notification_permission_blocks_what_shows_a_notification(admin_client):
    user_id, device_id = await _device(admin_client)
    async with admin_client.app.state.session_factory() as s:
        (await s.get(UserDevice, device_id)).notification_permission = "denied"
        await s.commit()

    reminder = await _check(admin_client, user_id, device_id, "assignment_reminder")
    wake = await _check(admin_client, user_id, device_id, "sync_wake")

    assert reminder["blocked_by"] == "Notifications allowed"
    assert "notifications" not in [c["id"] for c in wake["checks"]]


async def test_another_students_device_is_refused(admin_client):
    user_id, _ = await _device(admin_client)

    resp = await admin_client.post(
        f"/admin/students/{user_id}/push-check",
        json={"device_id": str(uuid.uuid4()), "kind": "bulletin"}, headers=ACTOR,
    )

    assert resp.status_code == 422


async def test_a_due_job_waiting_for_its_round_counts(admin_client):
    user_id, device_id = await _device(admin_client)
    async with admin_client.app.state.session_factory() as s:
        s.add(_sync_wake(user_id, at=NOW - timedelta(minutes=1), key="sync:due"))
        await s.commit()

    result = await _check(admin_client, user_id, device_id, "sync_wake")

    assert result["verdict"] == "would_send"


async def test_a_wake_from_the_device_itself_and_an_activity_end_are_not_its_push(admin_client):
    user_id, device_id = await _device(admin_client)
    async with admin_client.app.state.session_factory() as s:
        s.add_all([
            PushJob(
                user_id=user_id, dedupe_key="system:sync:1", channel="system", scenario="sync_trigger",
                fire_at=NOW, available_at=NOW, payload={"source_device_id": str(device_id)},
            ),
            PushJob(
                user_id=user_id, device_id=device_id, dedupe_key="schedule:end:1", channel="schedule",
                scenario="live_activity", fire_at=NOW, available_at=NOW,
                payload={"kind": "live_activity_end"},
            ),
        ])
        await s.commit()

    wake = await _check(admin_client, user_id, device_id, "sync_wake")
    activity = await _check(admin_client, user_id, device_id, "live_activity")

    assert wake["checks"][-1] == {"id": "due", "label": "Something to send", "ok": False, "detail": "Nothing scheduled"}
    assert activity["checks"][-1]["ok"] is False


async def test_a_start_for_a_running_activity_is_named_and_a_delay_moves_the_time(admin_client):
    user_id, device_id = await _device(admin_client)
    later = NOW + timedelta(hours=1)
    async with admin_client.app.state.session_factory() as s:
        s.add_all([
            PushJob(
                user_id=user_id, device_id=device_id, dedupe_key="schedule:start:a1", channel="schedule",
                scenario="live_activity", fire_at=NOW, available_at=NOW,
                payload={"kind": "live_activity_start", "activity_id": "a1"},
            ),
            PushJob(
                user_id=user_id, device_id=device_id, dedupe_key=activity_end_key(device_id, "a1"),
                channel="schedule", scenario="live_activity", fire_at=later, available_at=later,
                payload={"kind": "live_activity_end", "activity_id": "a1"},
            ),
            PushJob(
                user_id=user_id, dedupe_key="system:sync:2", channel="system", scenario="sync_trigger",
                fire_at=NOW, available_at=later, payload={},
            ),
        ])
        await s.commit()

    activity = await _check(admin_client, user_id, device_id, "live_activity")
    wake = await _check(admin_client, user_id, device_id, "sync_wake")

    assert activity["checks"][-1]["detail"] == "activity_already_running"
    assert activity["verdict"] == "blocked"
    assert datetime.fromisoformat(wake["next_at"]) == later


async def test_a_moved_class_start_is_due_when_its_class_begins(admin_client, monkeypatch):
    user_id, device_id = await _device(admin_client)
    fire_at = NOW - timedelta(minutes=1)

    async def meets(session, **_):
        return None

    async def moved(session, job, **_):
        return job.payload, timedelta(minutes=30)

    monkeypatch.setattr(pipeline, "_classes_quiet", meets)
    monkeypatch.setattr(pipeline, "_rechecked", moved)
    async with admin_client.app.state.session_factory() as s:
        s.add(PushJob(
            user_id=user_id, device_id=device_id, dedupe_key="schedule:start:c1", channel="schedule",
            scenario=ScheduleScenario.class_preparing.value, fire_at=fire_at, available_at=fire_at,
            payload={"kind": "live_activity_start", "activity_id": "c1"},
        ))
        await s.commit()

    result = await _check(admin_client, user_id, device_id, "live_activity")

    assert datetime.fromisoformat(result["next_at"]) == fire_at + timedelta(minutes=30)


async def test_a_start_held_past_a_later_one_is_not_the_next(admin_client, monkeypatch):
    user_id, device_id = await _device(admin_client)
    held, later = NOW - timedelta(minutes=1), NOW + timedelta(hours=1)

    async def meets(session, **_):
        return None

    async def moved(session, job, **_):
        return job.payload, timedelta(hours=2) if job.fire_at == held else timedelta(0)

    monkeypatch.setattr(pipeline, "_classes_quiet", meets)
    monkeypatch.setattr(pipeline, "_rechecked", moved)
    async with admin_client.app.state.session_factory() as s:
        s.add_all([
            PushJob(
                user_id=user_id, device_id=device_id, dedupe_key=f"schedule:start:{name}", channel="schedule",
                scenario=ScheduleScenario.class_preparing.value, fire_at=at, available_at=at,
                payload={"kind": "live_activity_start", "activity_id": name},
            )
            for name, at in (("c1", held), ("c2", later))
        ])
        await s.commit()

    result = await _check(admin_client, user_id, device_id, "live_activity")

    assert datetime.fromisoformat(result["next_at"]) == later


async def test_an_assignment_reminder_its_rows_or_its_grace_cancel_is_named(admin_client):
    user_id, device_id = await _device(admin_client)
    async with admin_client.app.state.session_factory() as s:
        job = PushJob(
            user_id=user_id, dedupe_key="reminder:79:1h", channel="assignment", scenario="reminder_1h",
            fire_at=NOW + timedelta(hours=1), available_at=NOW + timedelta(hours=1),
            payload={"moodle_assignment_id": 79},
        )
        s.add(job)
        await s.commit()
        job_id = job.id

    no_row = await _check(admin_client, user_id, device_id, "assignment_reminder")
    async with admin_client.app.state.session_factory() as s:
        late = NOW - timedelta(minutes=11)
        await s.execute(update(PushJob).where(PushJob.id == job_id).values(fire_at=late, available_at=late))
        await s.commit()
    past_grace = await _check(admin_client, user_id, device_id, "assignment_reminder")

    assert [r["checks"][-1]["detail"] for r in (no_row, past_grace)] == ["no_row", "past_grace"]


async def test_a_bulletin_needs_a_subscription(admin_client):
    user_id, device_id = await _device(admin_client)
    async with admin_client.app.state.session_factory() as s:
        s.add(UserBulletinSubscription(user_id=user_id, device_id=device_id, deleted_at=NOW))
        await s.commit()

    result = await _check(admin_client, user_id, device_id, "bulletin")

    assert (result["blocked_by"], result["checks"][-1]["detail"]) == ("Bulletin subscriptions", "0")
