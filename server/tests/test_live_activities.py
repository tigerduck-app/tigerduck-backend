"""v3 Live Activity update-token registration tests.

The v2 device-scoped endpoint is retired; /v3/live-activities/register is
auth-scoped and upserts a DevicePushToken (kind=live_activity_update) plus
an "end" PushJob at countdown_target.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from server.auth.models import (
    DevicePushToken,
    PushDelivery,
    PushDeliveryStatus,
    PushJob,
    PushJobStatus,
)
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier
from server.db import build_session_factory

pytestmark = pytest.mark.asyncio(loop_scope="session")

ACTIVITY_ID = "classPreparing::slot-live"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _snapshot(countdown_target: datetime) -> dict:
    return {
        "scenario": "classPreparing",
        "title": "Algorithms",
        "subtitle": "10:10-12:00",
        "locationText": "T2-401",
        "instructor": "王小明",
        "countdownTarget": _iso(countdown_target),
        "progressStart": None,
        "accentHex": 0x4A90E2,
        "deepLink": None,
        "sourceId": "slot-live",
    }


def _register_body(target: datetime, token_hex: str, snapshot: dict | None = None) -> dict:
    return {
        "activity_id": ACTIVITY_ID,
        "source_id": "slot-live",
        "update_token_hex": token_hex,
        "countdown_target": _iso(target),
        "snapshot": snapshot if snapshot is not None else _snapshot(target),
        "environment": "development",
    }


async def _login(client) -> dict:
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="whatever")
    )
    response = await client.post(
        "/v3/auth/login",
        json={
            "student_id": "B11015000",
            "password": "pw",
            "moodle_token": "tok",
            "device_info": {"client_device_id": "iphone-live", "platform": "ios"},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _bearer(login: dict) -> dict:
    return {"Authorization": f"Bearer {login['access_token']}"}


async def test_register_live_activity_requires_auth(client) -> None:
    target = datetime.now(timezone.utc) + timedelta(minutes=15)
    response = await client.post(
        "/v3/live-activities/register", json=_register_body(target, "b" * 128)
    )
    assert response.status_code == 401


async def test_register_live_activity_token_upserts(client) -> None:
    login = await _login(client)
    target = datetime.now(timezone.utc) + timedelta(minutes=15)

    first = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(target, "b" * 128),
    )
    assert first.status_code == 200, first.text
    assert first.json()["end_job_id"] is not None

    second_target = target + timedelta(minutes=5)
    second = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(second_target, "c" * 128),
    )
    assert second.status_code == 200, second.text

    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        tokens = (
            await s.execute(
                select(DevicePushToken).where(
                    DevicePushToken.token_kind == "live_activity_update",
                    DevicePushToken.scope_key == ACTIVITY_ID,
                )
            )
        ).scalars().all()
        by_status = {t.status: t for t in tokens}
        # Re-registering with a new token invalidates the previous one and
        # leaves exactly one active row pointing at the new token.
        assert set(by_status) == {"active", "invalidated"}
        assert (
            by_status["active"].token_hash
            == hashlib.sha256(b"c" * 128).hexdigest()
        )
        # Nothing invalidates the token when the activity ends by itself.
        assert by_status["active"].expires_at == second_target + timedelta(days=1)

        # The "end" push job is deduped per activity: the second register
        # moves fire_at instead of queueing a second job.
        jobs = (
            await s.execute(
                select(PushJob).where(
                    PushJob.dedupe_key.like(f"la_end:%:{ACTIVITY_ID}")
                )
            )
        ).scalars().all()
        assert len(jobs) == 1
        assert jobs[0].fire_at == second_target
        assert jobs[0].payload["kind"] == "live_activity_end"


async def test_an_update_token_outlives_its_end_push(client) -> None:
    login = await _login(client)
    now = datetime.now(timezone.utc)

    async def expiry_after_registering(target: datetime) -> datetime | None:
        response = await client.post(
            "/v3/live-activities/register", headers=_bearer(login), json=_register_body(target, "b" * 128)
        )
        assert response.status_code == 200, response.text
        async with build_session_factory(client.app.state.engine)() as s:
            return await s.scalar(
                select(DevicePushToken.expires_at).where(
                    DevicePushToken.token_kind == "live_activity_update",
                    DevicePushToken.status == "active",
                )
            )

    later = now + timedelta(hours=2)
    assert await expiry_after_registering(now + timedelta(minutes=15)) is not None
    assert await expiry_after_registering(later) == later + timedelta(days=1)
    # Arriving late, its countdown over: the end job stays at `later`.
    assert await expiry_after_registering(now - timedelta(minutes=5)) == later + timedelta(days=1)
    # Further ahead than an activity lasts: the end job still fires then.
    assert await expiry_after_registering(now + timedelta(days=9)) is None


async def test_re_registering_moves_an_older_end_job_to_the_front(client) -> None:
    # An end job filed before Live Activity jobs went out first carries the
    # column default; the register that updates it brings it forward too.
    login = await _login(client)
    target = datetime.now(timezone.utc) + timedelta(minutes=15)
    first = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(target, "b" * 128),
    )
    assert first.status_code == 200, first.text
    end_job_id = first.json()["end_job_id"]

    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        await s.execute(
            text("UPDATE push_jobs SET priority = 100 WHERE id = :id"),
            {"id": end_job_id},
        )
        await s.commit()

    second = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(target + timedelta(minutes=5), "b" * 128),
    )
    assert second.status_code == 200, second.text

    from server.push.dedupe import LIVE_ACTIVITY_JOB_PRIORITY

    async with factory() as s:
        job = await s.get(PushJob, end_job_id)
        assert job.priority == LIVE_ACTIVITY_JOB_PRIORITY


async def test_end_job_source_id_comes_from_top_level_field(client) -> None:
    """The end-push payload must reference the top-level source_id even if
    the client snapshot carries a divergent sourceId — the cancel_by_source
    and end-push flows key off source_id, so divergence would strand the
    activity (the invariant the old v2 endpoint enforced with a 422)."""
    login = await _login(client)
    target = datetime.now(timezone.utc) + timedelta(minutes=15)
    snapshot = _snapshot(target)
    snapshot["sourceId"] = "slot-other"  # deliberately mismatched

    response = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(target, "b" * 128, snapshot=snapshot),
    )
    assert response.status_code == 200, response.text

    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        job = (
            await s.execute(
                select(PushJob).where(
                    PushJob.dedupe_key.like(f"la_end:%:{ACTIVITY_ID}")
                )
            )
        ).scalar_one()
        assert job.payload["source_id"] == "slot-live"


async def test_register_refuses_an_activity_id_that_is_not_the_composed_one(client) -> None:
    """The pipeline files the start under "{scenario}::{source_id}" and looks
    the running activity up by the same id; a client that registered under
    any other could be started twice and never ended."""
    login = await _login(client)
    target = datetime.now(timezone.utc) + timedelta(minutes=15)
    body = _register_body(target, "d" * 128)
    body["activity_id"] = "classPreparing::somewhere-else"
    response = await client.post(
        "/v3/live-activities/register", headers=_bearer(login), json=body
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "activity_id_mismatch"


async def test_register_refuses_a_countdown_target_without_a_zone(client) -> None:
    """The end job's time is compared with the server's clock, which has a
    zone, so a time without one cannot be placed against it."""
    login = await _login(client)
    target = datetime.now(timezone.utc) + timedelta(minutes=15)
    body = _register_body(target, "e" * 128)
    body["countdown_target"] = target.replace(tzinfo=None).isoformat()

    response = await client.post(
        "/v3/live-activities/register", headers=_bearer(login), json=body
    )
    assert response.status_code == 422
    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        tokens = await s.execute(
            select(DevicePushToken).where(
                DevicePushToken.token_kind == "live_activity_update"
            )
        )
        assert tokens.first() is None


async def test_full_sync_leaves_the_devices_own_jobs_alone(client) -> None:
    """A full sync must not cancel a job addressed to this one device.

    Every such job is a Live Activity start or end, or an operator's push,
    and none of them goes stale because the device now holds fresh data.
    The sweep used to cancel them all. Ends went first: the app full-syncs
    on every foreground, so the Dynamic Island sat on an expired countdown
    until iOS's own cleanup (six consecutive end jobs, all cancelled, none
    sent). Starts went next: a refresh whose full sync finished after its
    schedule sync, or an app closed mid-refresh, left the device with no
    start job at all, and the next class began with no Live Activity.

    The control is what the sweep is still for: this device's queued copy
    of an account-wide sync trigger is skipped, since the sync it asks for
    has just happened.
    """
    login = await _login(client)
    device_id = uuid.UUID(login["device_id"])
    now = datetime.now(timezone.utc)

    # A pending start job for this device.
    schedule = await client.post(
        "/v3/schedule/sync",
        headers=_bearer(login),
        json={
            "events": [
                {
                    "source_id": "slot-sweep",
                    "scenario": "classPreparing",
                    "fire_at": _iso(now + timedelta(minutes=30)),
                    "snapshot": _snapshot(now + timedelta(minutes=45)),
                }
            ]
        },
    )
    assert schedule.status_code == 200, schedule.text

    # A pending end job for a running activity.
    target = now + timedelta(minutes=15)
    register = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(target, "e" * 128),
    )
    assert register.status_code == 200, register.text
    end_job_id = register.json()["end_job_id"]
    assert end_job_id is not None

    # An operator's push to this device, and this device's queued copy of
    # an account-wide sync trigger. Both due later, so no pipeline tick
    # touches them first.
    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        user_id = (await s.get(PushJob, end_job_id)).user_id
        custom = PushJob(
            user_id=user_id,
            device_id=device_id,
            dedupe_key=f"custom:sweep-test:{device_id}",
            channel="custom",
            scenario="custom",
            fire_at=now + timedelta(minutes=5),
            payload={"title": "Operator", "body": "hello"},
        )
        trigger = PushJob(
            user_id=user_id,
            dedupe_key="sync_trigger:sweep-test",
            channel="system",
            scenario="sync_trigger",
            fire_at=now + timedelta(minutes=5),
            payload={"kind": "sync_trigger", "source_device_id": None},
        )
        s.add_all([custom, trigger])
        await s.flush()
        delivery = PushDelivery(
            push_job_id=trigger.id,
            user_id=user_id,
            device_id=device_id,
            provider="apns",
            token_kind="standard",
            token_hash="h" * 64,
        )
        s.add(delivery)
        await s.commit()
        custom_id, delivery_id = custom.id, delivery.id

    full = await client.get("/v3/sync/full", headers=_bearer(login))
    assert full.status_code == 200, full.text

    async with factory() as s:
        end_job = await s.get(PushJob, end_job_id)
        assert end_job.status == PushJobStatus.pending.value
        assert end_job.cancelled_at is None
        assert end_job.fire_at == target

        start_jobs = (
            await s.execute(
                select(PushJob).where(
                    PushJob.dedupe_key.like("schedule:%:slot-sweep:%")
                )
            )
        ).scalars().all()
        assert start_jobs, "expected the schedule sync to have filed a start job"
        assert all(
            j.status == PushJobStatus.pending.value for j in start_jobs
        ), [j.status for j in start_jobs]

        assert (await s.get(PushJob, custom_id)).status == PushJobStatus.pending.value

        skipped = await s.get(PushDelivery, delivery_id)
        assert skipped.status == PushDeliveryStatus.skipped.value
        assert skipped.failure_code == "device_already_synced"


@pytest.mark.parametrize(
    "finished", [PushJobStatus.sent, PushJobStatus.partial_failed]
)
async def test_an_end_job_already_sent_does_not_block_the_next_one(
    client, finished
) -> None:
    """An activity whose id already had its end push sent still gets an
    end job when it runs again.

    `ux_push_jobs_dedupe_active` covers sent and partial_failed rows as
    well as pending ones, so the earlier end held the key: the upsert
    conflicted with it, its update only applies to pending rows, and the
    route answered 200 having filed nothing. The activity then stayed on
    screen past its countdown. Seen after a class was run early under the
    debug clock and then again on the day; an assignment id repeats the
    same way whenever that assignment gets a second activity.
    """
    login = await _login(client)
    now = datetime.now(timezone.utc)
    first = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(now + timedelta(minutes=15), "f" * 128),
    )
    assert first.status_code == 200, first.text
    earlier_id = first.json()["end_job_id"]

    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        earlier = await s.get(PushJob, earlier_id)
        end_key = earlier.dedupe_key
        earlier.status = finished.value
        await s.commit()

    target = now + timedelta(minutes=45)
    second = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(target, "g" * 128),
    )
    assert second.status_code == 200, second.text
    end_job_id = second.json()["end_job_id"]
    assert end_job_id is not None
    assert end_job_id != earlier_id

    async with factory() as s:
        end_job = await s.get(PushJob, end_job_id)
        assert end_job.status == PushJobStatus.pending.value
        assert end_job.fire_at == target
        # The pipeline's already-running check looks the end job up by this
        # exact key, so the new one has to hold it.
        assert end_job.dedupe_key == end_key
        earlier = await s.get(PushJob, earlier_id)
        assert earlier.status == finished.value
        assert earlier.dedupe_key != end_key


async def _wait_for_a_lock_waiter(engine) -> None:
    """Return once some connection is blocked on a row lock.

    Asked on a fresh connection each time: inside one transaction
    `pg_stat_activity` answers from a snapshot taken at its first read.
    """
    for _ in range(200):
        async with engine.connect() as conn:
            waiting = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity"
                        " WHERE datname = current_database()"
                        " AND wait_event_type = 'Lock'"
                    )
                )
            ).scalar_one()
        if waiting:
            return
        await asyncio.sleep(0.025)
    raise AssertionError("the register never reached the row lock")


async def test_an_end_job_mid_delivery_does_not_block_the_next_one(client) -> None:
    """The same, when the earlier end is still being delivered as the
    activity registers again.

    The pipeline holds its row lock on a job for the whole delivery, and
    the job reads `processing` until that commits. Looking only for sent
    and partial_failed rows passed it by; the upsert then waited on the
    same lock, found the row `sent` once the delivery committed, and filed
    nothing.
    """
    login = await _login(client)
    now = datetime.now(timezone.utc)
    first = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(now + timedelta(minutes=15), "f" * 128),
    )
    assert first.status_code == 200, first.text
    earlier_id = first.json()["end_job_id"]

    engine = client.app.state.engine
    factory = build_session_factory(engine)
    async with factory() as s:
        earlier = await s.get(PushJob, earlier_id)
        end_key = earlier.dedupe_key
        earlier.status = PushJobStatus.processing.value
        await s.commit()

    target = now + timedelta(minutes=45)
    async with factory() as pipeline:
        # What `_process_job` holds while it delivers.
        delivering = (
            await pipeline.execute(
                select(PushJob).where(PushJob.id == earlier_id).with_for_update()
            )
        ).scalar_one()
        second = asyncio.create_task(
            client.post(
                "/v3/live-activities/register",
                headers=_bearer(login),
                json=_register_body(target, "g" * 128),
            )
        )
        await _wait_for_a_lock_waiter(engine)
        delivering.status = PushJobStatus.sent.value
        await pipeline.commit()

    response = await second
    assert response.status_code == 200, response.text
    end_job_id = response.json()["end_job_id"]
    assert end_job_id is not None
    assert end_job_id != earlier_id

    async with factory() as s:
        end_job = await s.get(PushJob, end_job_id)
        assert end_job.status == PushJobStatus.pending.value
        assert end_job.fire_at == target
        assert end_job.dedupe_key == end_key
        earlier = await s.get(PushJob, earlier_id)
        assert earlier.status == PushJobStatus.sent.value
        assert earlier.dedupe_key != end_key


async def _backlog(session, *, user_id, device_id, count: int) -> None:
    """`count` bulletin pushes for the device, due well before now — the
    pile a class period's end leaves in the queue."""
    session.add(
        DevicePushToken(
            device_id=device_id,
            provider="apns",
            token_kind="standard",
            token_hash="hash-standard",
            token_value="standard-token",
        )
    )
    due = datetime.now(timezone.utc) - timedelta(minutes=10)
    for i in range(count):
        session.add(
            PushJob(
                user_id=user_id,
                dedupe_key=f"bulletin:backlog:{i}",
                channel="bulletin",
                scenario="bulletin_matched",
                fire_at=due,
                available_at=due,
                payload={"kind": "bulletin", "title": "t", "body": "b", "bulletin_id": i},
            )
        )


async def test_a_live_activity_end_goes_out_ahead_of_other_due_pushes(
    client, test_settings
) -> None:
    # The end of a class period puts every phone's Live Activity end,
    # next-class start and reminders due in the same minute. An end that
    # waited its turn behind the rest left the finished class on screen.
    from server.push.pipeline import PushPipelineWorker, run_push_tick
    from server.push.router import PushRouter
    from server.push.apns_client import RecordingSender
    from server.push.fcm_client import RecordingFcmSender

    login = await _login(client)
    target = datetime.now(timezone.utc) + timedelta(minutes=15)
    response = await client.post(
        "/v3/live-activities/register",
        headers=_bearer(login),
        json=_register_body(target, "b" * 128),
    )
    assert response.status_code == 200, response.text

    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        end = (
            await s.execute(
                select(PushJob).where(PushJob.dedupe_key.like(f"la_end:%:{ACTIVITY_ID}"))
            )
        ).scalar_one()
        await _backlog(s, user_id=end.user_id, device_id=end.device_id, count=30)
        end.fire_at = datetime.now(timezone.utc) - timedelta(seconds=5)  # class over
        await s.commit()

    apple = RecordingSender()
    worker = PushPipelineWorker(
        session_factory=factory,
        settings=test_settings,
        router=PushRouter(apple=apple, android=RecordingFcmSender()),
        worker_id="la-priority-test",
    )
    await run_push_tick(worker)

    assert len(apple.requests) == 31
    assert apple.requests[0].message["aps"].get("event") == "end"
