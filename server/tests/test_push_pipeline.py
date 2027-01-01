"""Push pipeline: stale recovery, claim, materialize, deliver, aggregate."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text

from server.academic_calendar.models import (
    AcademicHoliday,
    CourseChange,
    SemesterTerm,
    UserHolidayOverride,
)
from server.auth.crypto import CredentialCipher
from server.auth.models import (
    DevicePushToken,
    PushAttempt,
    PushDelivery,
    PushJob,
    User,
    UserDevice,
)
from server.auth.models import push as push_models_module
from server.db import build_engine, build_session_factory
from server.push import class_starts as class_starts_module
from server.push import pipeline as pipeline_module
from server.push.apns_client import SendResult
from server.push.dedupe import activity_end_key, schedule_key
from server.push.pipeline import PushPipelineWorker, run_push_tick
from server.push.reminders import CHANNEL as REMINDER_CHANNEL
from server.push.router import PushRouter
from server.sync.models import UserCourse
from server.tests.conftest import SubmissionStatusStub

pytestmark = pytest.mark.asyncio(loop_scope="session")


class ScriptedSender:
    """PushSender double returning queued results (last one repeats)."""

    def __init__(self, results=None):
        self.results = list(results or [])
        self.requests = []

    async def send(self, request):
        self.requests.append(request)
        if len(self.results) > 1:
            return self.results.pop(0)
        return (
            self.results[0]
            if self.results
            else SendResult(success=True, status="200")
        )

    async def send_multi(self, requests):
        return [await self.send(r) for r in requests]

    async def close(self):
        pass


def _worker(prepared_engine, test_settings, apple=None, android=None):
    return PushPipelineWorker(
        session_factory=build_session_factory(prepared_engine),
        settings=test_settings,
        router=PushRouter(
            apple=apple or ScriptedSender(), android=android or ScriptedSender()
        ),
        worker_id="push-test-worker",
        # Every assignment Moodle is asked about is open.
        cipher=CredentialCipher.from_settings(test_settings),
        fetcher=SubmissionStatusStub(),
    )


async def _setup_user_device_token(
    session,
    *,
    platform="ios",
    provider="apns",
    token_value="tok-1",
    token_kwargs=None,
):
    user = User(student_id="b11203058")
    session.add(user)
    await session.flush()
    device = UserDevice(
        user_id=user.id, client_device_id="dev-1", platform=platform
    )
    session.add(device)
    await session.flush()
    token = DevicePushToken(
        device_id=device.id,
        provider=provider,
        token_kind="standard",
        token_hash=f"hash-{token_value}",
        token_value=token_value,
        bundle_id="org.ntust.app.TigerDuck",
        **(token_kwargs or {}),
    )
    session.add(token)
    await session.flush()
    return user, device, token


def _job(user, **kwargs):
    defaults = dict(
        user_id=user.id,
        dedupe_key=f"system:test:{kwargs.get('scenario', 's')}",
        channel="system",
        scenario="reauth_required",
        # Explicit, COMFORTABLY past values. The column's server_default
        # now() is the INSERT transaction timestamp (can land after the
        # tick's claim cutoff), and a 1-second margin proved flaky when the
        # host clock stepped backwards mid-run (NTP) — single-tick tests
        # can't self-heal from a missed claim the way the loop tests do.
        fire_at=datetime.now(UTC) - timedelta(minutes=5),
        available_at=datetime.now(UTC) - timedelta(minutes=5),
        payload={"title": "t", "body": "b"},
    )
    defaults.update(kwargs)
    return PushJob(**defaults)


async def test_due_job_claimed_and_sent(
    db_session, prepared_engine, test_settings
):
    user, _, _ = await _setup_user_device_token(db_session)
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert len(apple.requests) == 1
    await db_session.refresh(job)
    assert job.status == "sent"
    assert job.sent_at is not None
    delivery = (
        await db_session.execute(
            select(PushDelivery).where(PushDelivery.push_job_id == job.id)
        )
    ).scalar_one()
    assert delivery.status == "sent"
    assert delivery.provider == "apns"


class _SlowSender(ScriptedSender):
    def __init__(self, seconds):
        super().__init__()
        self.seconds = seconds

    async def send(self, request):
        await asyncio.sleep(self.seconds)
        return await super().send(request)


async def test_a_send_that_outlasts_the_idle_timeout_is_still_recorded(
    db_session, test_settings
):
    """A job's deliveries commit after they are sent. Cut off by the
    idle-in-transaction timeout, the commit would fail and the next round
    would send them all again."""
    settings = test_settings.model_copy(
        update={"database_idle_in_transaction_timeout_seconds": 0.5}
    )
    user, _, _ = await _setup_user_device_token(db_session)
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    engine = build_engine(settings)
    try:
        apple = _SlowSender(1.0)
        await run_push_tick(
            PushPipelineWorker(
                session_factory=build_session_factory(engine),
                settings=settings,
                router=PushRouter(apple=apple, android=ScriptedSender()),
                worker_id="push-test-worker",
                cipher=CredentialCipher.from_settings(settings),
                fetcher=SubmissionStatusStub(),
            )
        )
    finally:
        await engine.dispose()

    assert len(apple.requests) == 1
    await db_session.refresh(job)
    assert job.status == "sent"


class _ConnectionDropsOnce(ScriptedSender):
    """Raises for `token` the first time, as aioapns does when its
    connection drops, and sends everything else."""

    def __init__(self, token):
        super().__init__()
        self.token = token

    async def send(self, request):
        if request.device_token == self.token:
            self.token = None
            self.requests.append(request)
            raise ConnectionError("connection lost")
        return await super().send(request)


async def test_a_connection_error_resends_only_the_deliveries_that_did_not_go_out(
    db_session, prepared_engine, test_settings
):
    user, _, _ = await _setup_user_device_token(db_session)
    device2 = UserDevice(user_id=user.id, client_device_id="dev-2", platform="ios")
    db_session.add(device2)
    await db_session.flush()
    db_session.add(
        DevicePushToken(
            device_id=device2.id,
            provider="apns",
            token_kind="standard",
            token_hash="hash-tok-2",
            token_value="tok-2",
        )
    )
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    apple = _ConnectionDropsOnce("tok-2")
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    await db_session.refresh(job)
    assert job.status == "pending"
    deliveries = (
        (
            await db_session.execute(
                select(PushDelivery).where(PushDelivery.push_job_id == job.id)
            )
        )
        .scalars()
        .all()
    )
    assert {d.token_hash: d.status for d in deliveries} == {
        "hash-tok-1": "sent",
        "hash-tok-2": "pending",
    }

    job.available_at = datetime.now(UTC) - timedelta(minutes=5)
    for delivery in deliveries:
        delivery.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()
    await run_push_tick(worker)

    await db_session.refresh(job)
    assert job.status == "sent"
    assert sorted(r.device_token for r in apple.requests) == ["tok-1", "tok-2", "tok-2"]


@pytest.mark.parametrize(
    "database_clock_lead",
    [timedelta(seconds=-5), timedelta(0), timedelta(seconds=5)],
    ids=["database-behind", "clocks-agree", "database-ahead"],
)
async def test_a_delivery_made_this_tick_goes_out_whichever_way_the_clocks_disagree(
    db_session, prepared_engine, test_settings, monkeypatch, database_clock_lead
):
    """A tick materializes a job's deliveries, then sends each one whose
    `next_retry_at` has come by the pipeline's own clock. A delivery made
    moments earlier in the same tick must qualify. Stamped instead by the
    database's clock, one running even a few milliseconds ahead (a Docker
    VM's clock drifts against its host's) leaves every fresh delivery
    waiting out a retry round while the job spends an attempt sending
    nothing.

    Pinned by running the pipeline on a clock that lags the database's and
    on one that leads it: the push goes out on the first tick either way."""
    user, _, _ = await _setup_user_device_token(db_session)
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    real_datetime = pipeline_module.datetime

    class SkewedDatetime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime.now(tz) - database_clock_lead

    monkeypatch.setattr(pipeline_module, "datetime", SkewedDatetime)
    apple = ScriptedSender([SendResult(success=True, status="200")])
    await run_push_tick(_worker(prepared_engine, test_settings, apple=apple))

    assert len(apple.requests) == 1
    await db_session.refresh(job)
    assert job.status == "sent"


@pytest.mark.parametrize(
    "database_clock_lead",
    [timedelta(seconds=-5), timedelta(0), timedelta(seconds=5)],
    ids=["database-behind", "clocks-agree", "database-ahead"],
)
async def test_a_job_queued_without_available_at_is_claimed_whichever_way_the_clocks_disagree(
    db_session, prepared_engine, test_settings, monkeypatch, database_clock_lead
):
    """Every `pg_insert(PushJob)` call site in product code omits
    `available_at` and takes the column's default. Left to the database's
    `now()`, a database clock even a few milliseconds ahead of the app
    host's (a Docker VM's drifts against its host's) stamps it later than
    the claim's own `now`, and `_trigger_push_tick` firing immediately
    after the job is queued (as it does from `enqueue_sync_trigger`) can
    miss the job for a whole retry round.

    Pinned by constructing the job on a clock that lags the claim's and on
    one that leads it: the job is claimed on its very first tick either
    way, because the default and the claim read the same clock."""
    real_datetime = pipeline_module.datetime

    class SkewedDatetime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime.now(tz) - database_clock_lead

    monkeypatch.setattr(pipeline_module, "datetime", SkewedDatetime)
    monkeypatch.setattr(push_models_module, "datetime", SkewedDatetime)

    user, _, _ = await _setup_user_device_token(db_session)
    job = PushJob(
        user_id=user.id,
        dedupe_key="system:test:no-available-at",
        channel="system",
        scenario="reauth_required",
        fire_at=datetime.now(UTC) - timedelta(minutes=5),
        payload={"title": "t", "body": "b"},
        # available_at deliberately omitted -- exercises the column default.
    )
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    await run_push_tick(_worker(prepared_engine, test_settings, apple=apple))

    assert len(apple.requests) == 1


async def test_one_tick_sends_every_job_that_is_due(
    db_session, prepared_engine, test_settings
):
    # A class period's end puts every phone's Live Activity end, next-class
    # start and reminders due in the same minute. Taking one batch per tick
    # left the rest for later ticks, and the last of them went out minutes
    # after they were due.
    user, _, _ = await _setup_user_device_token(db_session)
    burst = test_settings.push_pipeline_batch_size * 2 + 5
    jobs = [_job(user, dedupe_key=f"system:burst:{i}") for i in range(burst)]
    db_session.add_all(jobs)
    await db_session.commit()

    apple = ScriptedSender()
    worker = _worker(prepared_engine, test_settings, apple=apple)
    processed = await run_push_tick(worker)

    assert processed == burst
    assert len(apple.requests) == burst
    for job in jobs:
        await db_session.refresh(job)
    assert {job.status for job in jobs} == {"sent"}


async def test_a_job_due_again_mid_tick_is_left_pending_for_the_next(
    db_session, prepared_engine, test_settings
):
    # A tick that drains for longer than the retry round delay meets a job
    # it already sent once and returned to pending. Claimed and then passed
    # over, it sat in `processing` until stale recovery — minutes late, and
    # a round down. A zero delay makes it due again at once.
    user, _, _ = await _setup_user_device_token(db_session)
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    settings = test_settings.model_copy(update={"push_retry_round_delay_seconds": 0})
    apple = ScriptedSender([SendResult(success=False, status="500", description="x")])
    processed = await run_push_tick(_worker(prepared_engine, settings, apple=apple))

    await db_session.refresh(job)
    assert processed == 1
    assert len(apple.requests) == 1
    assert (job.status, job.locked_by) == ("pending", None)


async def test_a_job_that_comes_due_mid_batch_goes_before_the_rest_it_outranks(
    db_session, prepared_engine, test_settings, monkeypatch
):
    # A batch is sent one job at a time. A Live Activity end that came due
    # while ordinary jobs were going out waited behind every one of them,
    # up to a provider timeout each.
    user, _, _ = await _setup_user_device_token(db_session)
    ordinary = [_job(user, dedupe_key=f"system:ordinary:{i}") for i in range(3)]
    db_session.add_all(ordinary)
    await db_session.commit()
    ordinary_ids = [job.id for job in ordinary]

    factory = build_session_factory(prepared_engine)
    real_process_job = pipeline_module._process_job
    order: list[int] = []
    urgent_ids: list[int] = []

    async def process_job(worker, *, job_id, **kwargs):
        if not urgent_ids:
            async with factory() as session:
                urgent = _job(user, dedupe_key="system:urgent", priority=10)
                session.add(urgent)
                await session.commit()
                urgent_ids.append(urgent.id)
        order.append(job_id)
        await real_process_job(worker, job_id=job_id, **kwargs)

    monkeypatch.setattr(pipeline_module, "_process_job", process_job)
    processed = await run_push_tick(_worker(prepared_engine, test_settings))

    assert processed == 4
    assert order == [ordinary_ids[0], urgent_ids[0], *ordinary_ids[1:]]
    for job in ordinary:
        await db_session.refresh(job)
    assert {(job.status, job.attempts) for job in ordinary} == {("sent", 0)}


async def test_future_or_unavailable_jobs_not_claimed(
    db_session, prepared_engine, test_settings
):
    user, _, _ = await _setup_user_device_token(db_session)
    db_session.add(
        _job(user, fire_at=datetime.now(UTC) + timedelta(hours=1), scenario="f")
    )
    db_session.add(
        _job(
            user,
            available_at=datetime.now(UTC) + timedelta(minutes=5),
            scenario="a",
            dedupe_key="system:test:a2",
        )
    )
    await db_session.commit()

    apple = ScriptedSender()
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)
    assert apple.requests == []


async def test_stale_processing_job_recovered_with_backoff(
    db_session, prepared_engine, test_settings
):
    user, _, _ = await _setup_user_device_token(db_session)
    job = _job(
        user,
        status="processing",
        locked_by="dead",
        locked_at=datetime.now(UTC) - timedelta(minutes=6),
        available_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    db_session.add(job)
    await db_session.commit()

    worker = _worker(prepared_engine, test_settings)
    await run_push_tick(worker)

    await db_session.refresh(job)
    # attempts++ and pushed back to pending with future available_at...
    # then NOT claimed this tick (available_at in the future).
    assert job.attempts == 1
    assert job.status == "pending"
    assert job.available_at > datetime.now(UTC)


async def test_stale_processing_exhausted_goes_failed(
    db_session, prepared_engine, test_settings
):
    user, _, _ = await _setup_user_device_token(db_session)
    job = _job(
        user,
        status="processing",
        locked_by="dead",
        locked_at=datetime.now(UTC) - timedelta(minutes=6),
        attempts=2,
        max_attempts=3,
    )
    db_session.add(job)
    await db_session.commit()

    worker = _worker(prepared_engine, test_settings)
    await run_push_tick(worker)
    await db_session.refresh(job)
    assert job.status == "failed"


async def test_fanout_to_all_devices_and_partial_failed(
    db_session, prepared_engine, test_settings
):
    user, _, _ = await _setup_user_device_token(db_session)
    device2 = UserDevice(
        user_id=user.id, client_device_id="dev-2", platform="android"
    )
    db_session.add(device2)
    await db_session.flush()
    db_session.add(
        DevicePushToken(
            device_id=device2.id,
            provider="fcm",
            token_kind="standard",
            token_hash="hash-fcm-1",
            token_value="fcm-1",
        )
    )
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    android = ScriptedSender(
        [SendResult(success=False, status="UNKNOWN", description="boom")] * 4
    )
    worker = _worker(prepared_engine, test_settings, apple=apple, android=android)

    # Round 1: apns sent, fcm transient-pending → job re-queued.
    await run_push_tick(worker)
    await db_session.refresh(job)
    assert job.status == "pending"
    assert job.attempts == 1

    # Exhaust remaining rounds (delivery max_attempts=3, job max_attempts=3).
    # Each round must also pull pending deliveries' retry backoff into the
    # past — a round that attempts nothing no longer burns job attempts.
    for _ in range(4):
        job.available_at = datetime.now(UTC) - timedelta(minutes=5)
        for d in (
            (
                await db_session.execute(
                    select(PushDelivery).where(
                        PushDelivery.push_job_id == job.id,
                        PushDelivery.status == "pending",
                    )
                )
            )
            .scalars()
            .all()
        ):
            d.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
        await db_session.commit()
        await run_push_tick(worker)
        await db_session.refresh(job)
        if job.status != "pending":
            break
    assert job.status == "partial_failed"
    deliveries = (
        (
            await db_session.execute(
                select(PushDelivery)
                .where(PushDelivery.push_job_id == job.id)
                # The loop above loaded these rows into the identity map;
                # refresh them past expire_on_commit=False staleness.
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert {d.status for d in deliveries} == {"sent", "failed"}
    # Each provider send, for the Student page's push queue.
    attempts = (
        await db_session.execute(
            select(PushAttempt.provider, PushAttempt.attempt, PushAttempt.result, PushAttempt.code)
            .where(PushAttempt.push_job_id == job.id)
        )
    ).all()
    assert sorted(attempts, key=lambda a: (a.provider, a.attempt)) == [
        ("apns", 1, "accepted", None),
        ("fcm", 1, "rejected", "UNKNOWN"),
        ("fcm", 2, "rejected", "UNKNOWN"),
        ("fcm", 3, "rejected", "UNKNOWN"),
    ]


@pytest.mark.parametrize("platform", ["macos", "windows", "linux"])
async def test_a_retry_does_not_follow_the_token_to_a_computer(
    db_session, prepared_engine, test_settings, platform,
):
    user, _, token = await _setup_user_device_token(db_session)
    job = _job(user)
    computer = UserDevice(user_id=user.id, client_device_id="pc", platform=platform)
    db_session.add_all([job, computer])
    await db_session.commit()
    apple = ScriptedSender([
        SendResult(success=False, status="503", description="ServiceUnavailable"),
        SendResult(success=True, status="200"),
    ])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)
    delivery = (await db_session.execute(select(PushDelivery))).scalar_one()
    assert (delivery.status, len(apple.requests)) == ("pending", 1)

    token.device_id = computer.id
    job.available_at = delivery.next_retry_at = datetime.now(UTC) - timedelta(minutes=5)
    await db_session.commit()
    await run_push_tick(worker)

    await db_session.refresh(delivery)
    assert (delivery.status, delivery.failure_code) == ("skipped", "token_gone")
    assert len(apple.requests) == 1


async def test_unregistered_token_invalidated(
    db_session, prepared_engine, test_settings
):
    user, _, token = await _setup_user_device_token(db_session)
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender(
        [SendResult(success=False, status="410", description="Unregistered")]
    )
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    await db_session.refresh(job)
    assert job.status == "failed"
    await db_session.refresh(token)
    assert token.status == "invalidated"
    delivery = (
        await db_session.execute(
            select(PushDelivery).where(PushDelivery.push_job_id == job.id)
        )
    ).scalar_one()
    assert delivery.failure_code == "unregistered"
    attempt = await db_session.scalar(
        select(PushAttempt.code).where(PushAttempt.push_job_id == job.id)
    )
    assert attempt == "Unregistered"


@pytest.mark.parametrize(
    ("status", "description", "dead"),
    [
        ("SENDER_ID_MISMATCH", "SenderId mismatch", True),
        (
            "INVALID_ARGUMENT",
            "The registration token is not a valid FCM registration token",
            True,
        ),
        ("INVALID_ARGUMENT", "Message is too big", False),
    ],
)
async def test_an_fcm_token_fcm_calls_dead_is_invalidated(
    db_session, prepared_engine, test_settings, status, description, dead
):
    """Not retried on every later push (#91). An INVALID_ARGUMENT about the
    payload says nothing about the token."""
    user, _, token = await _setup_user_device_token(
        db_session, platform="android", provider="fcm"
    )
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    android = ScriptedSender(
        [SendResult(success=False, status=status, description=description)]
    )
    await run_push_tick(_worker(prepared_engine, test_settings, android=android))

    await db_session.refresh(token)
    assert token.status == ("invalidated" if dead else "active")


@pytest.mark.parametrize("kind", ["custom", "countdown_start"])
async def test_a_device_push_whose_device_row_is_gone_reaches_no_other_device(
    db_session, prepared_engine, test_settings, kind
):
    """Another account signing in on a phone deletes this account's row of
    it, and `push_jobs.device_id` is ON DELETE SET NULL: the pipeline sent
    such a job to every device of the user."""
    user = User(student_id="b11203058")
    db_session.add(user)
    await db_session.flush()
    devices = {}
    for name in ("gone", "kept"):
        devices[name] = UserDevice(
            user_id=user.id, client_device_id=f"iphone-{name}", platform="ios"
        )
        db_session.add(devices[name])
        await db_session.flush()
        for token_kind in ("standard", "push_to_start"):
            db_session.add(
                DevicePushToken(
                    device_id=devices[name].id,
                    provider="apns",
                    token_kind=token_kind,
                    token_hash=f"hash-{token_kind}-{name}",
                    token_value=f"{token_kind}-{name}",
                    bundle_id="org.ntust.app.TigerDuck",
                )
            )
    gone = devices["gone"]
    if kind == "custom":
        job = _job(
            user,
            device_id=gone.id,
            dedupe_key=f"custom:req-1:{gone.id}",
            channel="custom",
            scenario="custom",
            payload={
                "title": "t",
                "body": "b",
                "force_ring": False,
                "kind": "custom_push_popup",
                "notification_id": "req-1",
            },
        )
    else:
        job = _job(
            user,
            device_id=gone.id,
            dedupe_key=schedule_key(gone.id, "71", "assignmentUrgent"),
            channel="schedule",
            scenario="assignmentUrgent",
            priority=10,
            payload={
                "kind": "schedule",
                "scenario": "assignmentUrgent",
                "source_id": "71",
                "activity_id": "assignmentUrgent::71",
                "title": "HW",
                "countdownTarget": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        )
    db_session.add(job)
    await db_session.commit()
    await db_session.delete(gone)
    await db_session.commit()

    apple = ScriptedSender()
    await run_push_tick(_worker(prepared_engine, test_settings, apple=apple))

    await db_session.refresh(job)
    assert apple.requests == []
    assert (job.status, job.last_error) == ("cancelled", "device_gone")


@pytest.mark.parametrize("retried", [False, True])
async def test_a_class_reminder_an_older_worker_files_is_cancelled_unsent(
    db_session, prepared_engine, test_settings, retried
):
    user, device, token = await _setup_user_device_token(db_session)
    job = _job(
        user,
        dedupe_key="course:test",
        channel="course",
        scenario="course_reminder",
        payload={"kind": "course_reminder", "title": "t", "body": "b"},
    )
    db_session.add(job)
    await db_session.flush()
    if retried:
        db_session.add(
            PushDelivery(
                push_job_id=job.id,
                user_id=user.id,
                device_id=device.id,
                push_token_id=token.id,
                provider="apns",
                token_kind="standard",
                token_hash=token.token_hash,
                scope_key=token.scope_key,
                next_retry_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
    await db_session.commit()

    apple = ScriptedSender()
    await run_push_tick(_worker(prepared_engine, test_settings, apple=apple))

    await db_session.refresh(job)
    assert apple.requests == []
    assert (job.status, job.last_error) == ("cancelled", "class_reminders_retired")
    deliveries = (
        await db_session.execute(
            select(PushDelivery.status, PushDelivery.failure_code).where(
                PushDelivery.push_job_id == job.id
            )
        )
    ).all()
    assert deliveries == ([("skipped", "class_reminders_retired")] if retried else [])


async def test_no_active_tokens_fails_job(
    db_session, prepared_engine, test_settings
):
    user, _, token = await _setup_user_device_token(
        db_session, token_kwargs={"status": "invalidated"}
    )
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    worker = _worker(prepared_engine, test_settings)
    await run_push_tick(worker)
    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.last_error == "no_active_tokens"


async def test_device_targeted_job_only_hits_that_device(
    db_session, prepared_engine, test_settings
):
    user, device1, _ = await _setup_user_device_token(db_session)
    device2 = UserDevice(
        user_id=user.id, client_device_id="dev-2", platform="ios"
    )
    db_session.add(device2)
    await db_session.flush()
    db_session.add(
        DevicePushToken(
            device_id=device2.id,
            provider="apns",
            token_kind="standard",
            token_hash="hash-tok-2",
            token_value="tok-2",
        )
    )
    job = _job(user, device_id=device2.id)
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert len(apple.requests) == 1
    assert apple.requests[0].device_token == "tok-2"


async def test_live_activity_tokens_excluded(
    db_session, prepared_engine, test_settings
):
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(
        DevicePushToken(
            device_id=device.id,
            provider="apns",
            token_kind="live_activity_update",
            token_hash="hash-la",
            token_value="la-tok",
            scope_key="assignment:1",
        )
    )
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)
    assert len(apple.requests) == 1  # standard token only


async def test_all_skipped_after_token_dies_between_rounds(
    db_session, prepared_engine, test_settings
):
    user, _, token = await _setup_user_device_token(db_session)
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender(
        [SendResult(success=False, status="UNKNOWN", description="blip")] * 2
    )
    worker = _worker(prepared_engine, test_settings, apple=apple)

    # Round 1: transient failure → delivery stays pending, job re-queued.
    await run_push_tick(worker)
    await db_session.refresh(job)
    assert job.status == "pending"

    # Token dies between rounds; drive remaining rounds (also pull the
    # delivery's retry backoff into the past so the round attempts it).
    token.status = "invalidated"
    pending_delivery = (
        await db_session.execute(
            select(PushDelivery).where(PushDelivery.push_job_id == job.id)
        )
    ).scalar_one()
    for _ in range(4):
        job.available_at = datetime.now(UTC) - timedelta(minutes=5)
        pending_delivery.next_retry_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
        await db_session.commit()
        await run_push_tick(worker)
        await db_session.refresh(job)
        await db_session.refresh(pending_delivery)
        if job.status != "pending":
            break

    assert job.status == "failed"
    assert job.last_error == "all_tokens_skipped"
    delivery = (
        await db_session.execute(
            select(PushDelivery).where(PushDelivery.push_job_id == job.id)
        )
    ).scalar_one()
    assert delivery.status == "skipped"


async def test_exhausted_delivery_keeps_last_transport_error(
    db_session, prepared_engine, test_settings
):
    user, _, _ = await _setup_user_device_token(db_session)
    job = _job(user)
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender(
        [SendResult(success=False, status="UNKNOWN", description="boom")] * 5
    )
    worker = _worker(prepared_engine, test_settings, apple=apple)
    for _ in range(5):
        job.available_at = datetime.now(UTC) - timedelta(minutes=5)
        for d in (
            (
                await db_session.execute(
                    select(PushDelivery).where(
                        PushDelivery.push_job_id == job.id,
                        PushDelivery.status == "pending",
                    )
                )
            )
            .scalars()
            .all()
        ):
            d.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
        await db_session.commit()
        await run_push_tick(worker)
        await db_session.refresh(job)
        if job.status != "pending":
            break

    assert job.status == "failed"
    delivery = (
        await db_session.execute(
            select(PushDelivery)
            .where(PushDelivery.push_job_id == job.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert delivery.status == "failed"
    # The real transport error survives — not overwritten by
    # retries_exhausted bookkeeping.
    assert delivery.failure_code == "UNKNOWN"


async def test_zero_work_round_does_not_burn_final_attempt(
    db_session, prepared_engine, test_settings
):
    """A round where every pending delivery's next_retry_at is still in
    the future must not consume the job's last attempt and force-fail
    deliveries that never used theirs."""
    user, _, _ = await _setup_user_device_token(db_session)
    job = _job(user, attempts=2, max_attempts=3)
    db_session.add(job)
    await db_session.flush()
    delivery = PushDelivery(
        push_job_id=job.id,
        user_id=user.id,
        device_id=(
            await db_session.execute(select(UserDevice.id))
        ).scalar_one(),
        push_token_id=(
            await db_session.execute(select(DevicePushToken.id))
        ).scalar_one(),
        provider="apns",
        token_kind="standard",
        token_hash="hash-tok-1",
        next_retry_at=datetime.now(UTC) + timedelta(minutes=30),
    )
    db_session.add(delivery)
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    await db_session.refresh(job)
    assert job.status == "pending"  # not failed
    assert job.attempts == 2  # final attempt not burned
    assert apple.requests == []

    # Once the retry time arrives the delivery still gets its real shot.
    delivery.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
    job.available_at = datetime.now(UTC) - timedelta(minutes=5)
    await db_session.commit()
    await run_push_tick(worker)
    await db_session.refresh(job)
    assert job.status == "sent"


# A Live Activity that is already running can only be updated or ended
# through its own update token. A push-to-start token starts activities and
# nothing else, so addressing one leaves the running activity untouched —
# which is what kept the Dynamic Island up after a class ended.


async def _add_activity_token(session, device, *, scope_key, token_value):
    token = DevicePushToken(
        device_id=device.id,
        provider="apns",
        token_kind="live_activity_update",
        token_hash=f"hash-{token_value}",
        token_value=token_value,
        bundle_id="org.ntust.app.TigerDuck",
        scope_key=scope_key,
    )
    session.add(token)
    await session.flush()
    return token


def _activity_job(user, device, *, activity_id="inClass::c1"):
    return _job(
        user,
        device_id=device.id,
        channel="schedule",
        scenario="activityEnd",
        dedupe_key=activity_end_key(device.id, activity_id),
        payload={
            "kind": "live_activity_end",
            "activity_id": activity_id,
            "source_id": "c1",
            "scenario": "inClass",
            "title": "Math",
        },
    )


async def test_activity_job_uses_the_activity_update_token(
    db_session, prepared_engine, test_settings
):
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(
        DevicePushToken(
            device_id=device.id,
            provider="apns",
            token_kind="push_to_start",
            token_hash="hash-pts",
            token_value="pts-tok",
            bundle_id="org.ntust.app.TigerDuck",
        )
    )
    await _add_activity_token(
        db_session, device, scope_key="inClass::c1", token_value="la-tok"
    )
    db_session.add(_activity_job(user, device))
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert [r.device_token for r in apple.requests] == ["la-tok"]


async def test_activity_job_does_not_end_a_sibling_activity(
    db_session, prepared_engine, test_settings
):
    """Two activities on one device hold two update tokens. Only the one the
    job names may be ended."""
    user, device, _ = await _setup_user_device_token(db_session)
    await _add_activity_token(
        db_session, device, scope_key="inClass::c1", token_value="la-c1"
    )
    await _add_activity_token(
        db_session, device, scope_key="inClass::c2", token_value="la-c2"
    )
    db_session.add(_activity_job(user, device, activity_id="inClass::c1"))
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert [r.device_token for r in apple.requests] == ["la-c1"]


async def test_activity_job_without_activity_id_sends_nothing(
    db_session, prepared_engine, test_settings
):
    """Better a job that fails loudly than one that dismisses the wrong
    activity."""
    user, device, _ = await _setup_user_device_token(db_session)
    await _add_activity_token(
        db_session, device, scope_key="inClass::c1", token_value="la-tok"
    )
    job = _activity_job(user, device)
    job.payload = {"kind": "live_activity_end", "scenario": "inClass"}
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert apple.requests == []
    await db_session.refresh(job)
    assert job.status == "failed"
    # Named for what it is: a malformed job, not a device with no token.
    assert job.last_error == "missing_activity_id"


# A schedule job starts an activity that is not running yet, so it goes to
# the device's push-to-start token — the one kind that can start one. Unless
# the app already started that activity itself: it does so whenever it is in
# the foreground at fire time, and registers the update token as it does,
# which files the end job. While that end job is waiting, a start push would
# put a second copy on the lock screen and ring the alert for it.


def _start_job(user, device, *, scenario="inClass", source_id="c1"):
    return _job(
        user,
        device_id=device.id,
        channel="schedule",
        scenario=scenario,
        dedupe_key=schedule_key(device.id, source_id, scenario),
        payload={
            "kind": "schedule",
            "scenario": scenario,
            "source_id": source_id,
            "activity_id": f"{scenario}::{source_id}",
            "title": "Math",
            "subtitle": "09:10-10:00",
            "accentHex": 1,
            "sourceId": source_id,
        },
    )


async def _deadline_start(session, user, device, make_assignment, store_moodle_token):
    """An assignment's countdown start the pre-send check lets through: the
    assignment is due tomorrow, and Moodle can be asked about it."""
    await make_assignment(
        user_id=user.id,
        moodle_assignment_id=501,
        due_at=datetime.now(UTC) + timedelta(days=1),
    )
    await store_moodle_token(user.id)
    job = _start_job(user, device, scenario="assignmentUrgent", source_id="501")
    session.add(job)
    return job


def _push_to_start_token(device, *, token_value="pts-tok", scope_key="RenamedAttributes"):
    # `scope_key` deliberately differs from the builder's default so a test
    # can tell "taken from the token" from "fell back to the constant".
    return DevicePushToken(
        device_id=device.id,
        provider="apns",
        token_kind="push_to_start",
        token_hash=f"hash-{token_value}",
        token_value=token_value,
        bundle_id="org.ntust.app.TigerDuck",
        scope_key=scope_key,
    )


def _end_job(user, device, *, activity_id, fire_at, status="pending"):
    return _job(
        user,
        device_id=device.id,
        channel="schedule",
        scenario="activityEnd",
        dedupe_key=activity_end_key(device.id, activity_id),
        fire_at=fire_at,
        status=status,
        payload={"kind": "live_activity_end", "activity_id": activity_id},
    )


async def test_start_job_uses_the_push_to_start_token(
    db_session, prepared_engine, test_settings
):
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    await _add_activity_token(
        db_session, device, scope_key="inClass:other", token_value="la-other"
    )
    db_session.add(_start_job(user, device))
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert [r.device_token for r in apple.requests] == ["pts-tok"]
    aps = apple.requests[0].message["aps"]
    assert aps["event"] == "start"
    # Taken from the token row, which is where the client says which
    # ActivityAttributes type the token starts.
    assert aps["attributes-type"] == "RenamedAttributes"
    assert aps["attributes"] == {"activityId": "inClass::c1"}


async def test_start_job_falls_back_to_the_default_attributes_type(
    db_session, prepared_engine, test_settings
):
    """A push-to-start token registered before the client filed the type
    name under scope_key still starts the app's one attributes type."""
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device, scope_key=""))
    db_session.add(_start_job(user, device))
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert apple.requests[0].message["aps"]["attributes-type"] == "TigerDuckActivityAttributes"


async def test_start_job_is_cancelled_while_the_activity_is_registered(
    db_session, prepared_engine, test_settings
):
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    db_session.add(
        _end_job(
            user,
            device,
            activity_id="inClass::c1",
            fire_at=datetime.now(UTC) + timedelta(minutes=40),
        )
    )
    job = _start_job(user, device)
    db_session.add(job)
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert apple.requests == []
    await db_session.refresh(job)
    assert job.status == "cancelled"
    assert job.last_error == "activity_already_running"


async def _start_fires_despite(db_session, prepared_engine, test_settings, end_job):
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    db_session.add(end_job(user, device))
    db_session.add(_start_job(user, device))
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)
    assert [r.device_token for r in apple.requests] == ["pts-tok"]


async def test_start_job_fires_once_the_earlier_end_has_been_sent(
    db_session, prepared_engine, test_settings
):
    """A sent end job says the activity is gone."""
    await _start_fires_despite(
        db_session, prepared_engine, test_settings,
        lambda user, device: _end_job(
            user, device, activity_id="inClass::c1",
            fire_at=datetime.now(UTC) + timedelta(minutes=40), status="sent",
        ),
    )


async def test_start_job_fires_once_the_earlier_countdown_has_passed(
    db_session, prepared_engine, test_settings
):
    """An end job whose countdown has passed says the activity is over,
    whatever its status — a stale pending one, left by a push that never
    went out, must not block a start."""
    await _start_fires_despite(
        db_session, prepared_engine, test_settings,
        lambda user, device: _end_job(
            user, device, activity_id="inClass::c1",
            fire_at=datetime.now(UTC) - timedelta(days=7),
        ),
    )


async def test_start_job_is_not_blocked_by_another_activity(
    db_session, prepared_engine, test_settings
):
    await _start_fires_despite(
        db_session, prepared_engine, test_settings,
        lambda user, device: _end_job(
            user, device, activity_id="classPreparing::c1",
            fire_at=datetime.now(UTC) + timedelta(minutes=40),
        ),
    )


async def test_start_job_is_not_blocked_by_another_devices_activity(
    db_session, prepared_engine, test_settings
):
    """The iPad registering the activity says nothing about the iPhone."""
    async def other_devices_end_job(user, device):
        tablet = UserDevice(
            user_id=user.id, client_device_id="dev-2", platform="ipados"
        )
        db_session.add(tablet)
        await db_session.flush()
        return _end_job(
            user, tablet, activity_id="inClass::c1",
            fire_at=datetime.now(UTC) + timedelta(minutes=40),
        )

    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    db_session.add(await other_devices_end_job(user, device))
    db_session.add(_start_job(user, device))
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)
    assert [r.device_token for r in apple.requests] == ["pts-tok"]


async def test_start_job_is_not_cancelled_on_a_retry_round(
    db_session, prepared_engine, test_settings
):
    """Once a delivery row exists the push may already have reached a
    token and started the activity the registration now describes;
    cancelling on the retry round would strand the other delivery as
    pending and record a sent push as never sent. The same goes for a
    holiday that turned up between the rounds."""
    user, device, token = await _setup_user_device_token(db_session)
    pts = _push_to_start_token(device)
    db_session.add(pts)
    await db_session.flush()
    job = _start_job(user, device)
    job.attempts = 1
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        PushDelivery(
            push_job_id=job.id,
            user_id=user.id,
            device_id=device.id,
            push_token_id=pts.id,
            provider="apns",
            token_kind="push_to_start",
            token_hash=pts.token_hash,
            scope_key=pts.scope_key,
            next_retry_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    db_session.add(
        _end_job(
            user, device, activity_id="inClass::c1",
            fire_at=datetime.now(UTC) + timedelta(minutes=40),
        )
    )
    db_session.add(_holiday_on(job.fire_at))
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)

    assert [r.device_token for r in apple.requests] == ["pts-tok"]
    await db_session.refresh(job)
    assert job.status == "sent"


# A class that does not meet is not announced. The app files a class's
# starts up to a day ahead without consulting the school calendar, so the
# holiday is decided here, when the start fires — which is also what lets
# a holiday published since, or a "還要上課？" toggle flipped since, reach
# a job that was already waiting.


def _holiday_on(moment):
    day = moment.astimezone(ZoneInfo("Asia/Taipei")).date()
    return AcademicHoliday(
        name_zh="中秋節", name_en="Mid-Autumn", start_date=day, end_date=day
    )


async def _tick_start_on_a_holiday(
    db_session, prepared_engine, test_settings, *, scenario, opted_in=False
):
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    job = _start_job(user, device, scenario=scenario)
    holiday = _holiday_on(job.fire_at)
    db_session.add_all([job, holiday])
    await db_session.flush()
    if opted_in:
        db_session.add(
            UserHolidayOverride(user_id=user.id, holiday_id=holiday.id, notify=True)
        )
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)
    await db_session.refresh(job)
    return job, apple


@pytest.mark.parametrize("scenario", ["classPreparing", "inClass"])
async def test_class_start_is_cancelled_on_a_holiday(
    db_session, prepared_engine, test_settings, scenario
):
    job, apple = await _tick_start_on_a_holiday(
        db_session, prepared_engine, test_settings, scenario=scenario
    )

    assert apple.requests == []
    assert job.status == "cancelled"
    assert job.last_error == "holiday"


async def test_class_start_fires_on_a_holiday_the_user_has_class_on(
    db_session, prepared_engine, test_settings
):
    job, apple = await _tick_start_on_a_holiday(
        db_session, prepared_engine, test_settings, scenario="inClass", opted_in=True
    )

    assert [r.device_token for r in apple.requests] == ["pts-tok"]
    assert job.status == "sent"


async def _tick_start_filed_a_day_ahead(
    db_session, prepared_engine, test_settings, *, holiday_on, target=None
):
    """A start firing now for tomorrow's class, which `/schedule/sync`
    accepts, with a holiday on the class's day or on the day it fires."""
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    job = _start_job(user, device, scenario="classPreparing")
    class_start = job.fire_at + timedelta(days=1)
    job.payload = {
        **job.payload,
        "countdownTarget": class_start.isoformat() if target is None else target,
    }
    holiday = _holiday_on(class_start if holiday_on == "class" else job.fire_at)
    db_session.add_all([job, holiday])
    await db_session.commit()

    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)
    await db_session.refresh(job)
    return job, apple


async def test_class_start_is_held_by_a_holiday_on_the_class_day(
    db_session, prepared_engine, test_settings
):
    job, apple = await _tick_start_filed_a_day_ahead(
        db_session, prepared_engine, test_settings, holiday_on="class"
    )

    assert apple.requests == []
    assert job.last_error == "holiday"


async def test_class_start_is_not_held_by_a_holiday_on_the_day_it_fires(
    db_session, prepared_engine, test_settings
):
    job, apple = await _tick_start_filed_a_day_ahead(
        db_session, prepared_engine, test_settings, holiday_on="fire"
    )

    assert [r.device_token for r in apple.requests] == ["pts-tok"]
    assert job.status == "sent"


@pytest.mark.parametrize("target", ["not a date", 1e300])
async def test_an_unusable_class_time_falls_back_to_the_day_it_fires(
    db_session, prepared_engine, test_settings, target
):
    job, apple = await _tick_start_filed_a_day_ahead(
        db_session, prepared_engine, test_settings, holiday_on="fire", target=target
    )

    assert apple.requests == []
    assert job.last_error == "holiday"


async def test_a_bad_school_timezone_holds_back_nothing_but_class_starts(
    db_session, prepared_engine, test_settings
):
    """The zone is only read for a class start's holiday check, so a typo
    in it must not stop every other push along with it."""
    user, _, _ = await _setup_user_device_token(db_session)
    db_session.add(_job(user))
    await db_session.commit()

    settings = test_settings.model_copy(
        update={"course_reminder_timezone": "Asia/Taipe"}
    )
    apple = ScriptedSender([SendResult(success=True, status="200")])
    worker = _worker(prepared_engine, settings, apple=apple)
    await run_push_tick(worker)

    assert len(apple.requests) == 1


async def test_assignment_start_fires_on_a_holiday(
    db_session, prepared_engine, test_settings, make_assignment, store_moodle_token
):
    """A deadline on a day off is still a deadline."""
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    job = await _deadline_start(
        db_session, user, device, make_assignment, store_moodle_token
    )
    db_session.add(_holiday_on(job.fire_at))
    await db_session.commit()

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert [r.device_token for r in apple.requests] == ["pts-tok"]
    assert job.status == "sent"


# Nor is a class on a day no published term runs on. A start does not say
# which term its class is in, so this asks what the apps ask before they
# file one: whether any term runs on the class's day.


def _taipei_day(moment):
    return moment.astimezone(ZoneInfo("Asia/Taipei")).date()


def _term(start, end, *, code="1151"):
    return SemesterTerm(code=code, start_date=start, end_date=end)


async def _tick(db_session, prepared_engine, test_settings, jobs):
    apple = ScriptedSender([SendResult(success=True, status="200")])
    await run_push_tick(_worker(prepared_engine, test_settings, apple=apple))
    for job in jobs:
        await db_session.refresh(job)
    return apple


@pytest.mark.parametrize("scenario", ["classPreparing", "inClass"])
async def test_class_start_is_cancelled_after_the_term(
    db_session, prepared_engine, test_settings, scenario
):
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    job = _start_job(user, device, scenario=scenario)
    day = _taipei_day(job.fire_at)
    db_session.add_all([job, _term(day - timedelta(days=120), day - timedelta(days=1))])
    await db_session.commit()

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert job.status == "cancelled"
    assert job.last_error == "outside_term"


async def test_only_class_starts_before_the_term_are_held(
    db_session, prepared_engine, test_settings, make_assignment, store_moodle_token
):
    """The term opens tomorrow: tomorrow's class starts, today's does not,
    and a deadline today still does."""
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    tomorrows = _start_job(user, device, scenario="classPreparing")
    tomorrows.payload = {
        **tomorrows.payload,
        "countdownTarget": (tomorrows.fire_at + timedelta(days=1)).isoformat(),
    }
    todays = _start_job(user, device, scenario="inClass")
    deadline = await _deadline_start(
        db_session, user, device, make_assignment, store_moodle_token
    )
    opening = _taipei_day(todays.fire_at) + timedelta(days=1)
    db_session.add_all(
        [tomorrows, todays, deadline, _term(opening, opening + timedelta(days=120))]
    )
    await db_session.commit()

    apple = await _tick(
        db_session, prepared_engine, test_settings, [tomorrows, todays, deadline]
    )

    assert [tomorrows.status, todays.status, deadline.status] == [
        "sent",
        "cancelled",
        "sent",
    ]
    assert todays.last_error == "outside_term"
    assert len(apple.requests) == 2


async def test_an_opted_in_holiday_does_not_start_a_class_outside_the_term(
    db_session, prepared_engine, test_settings
):
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    job = _start_job(user, device, scenario="inClass")
    holiday = _holiday_on(job.fire_at)
    day = _taipei_day(job.fire_at)
    db_session.add_all(
        [job, holiday, _term(day - timedelta(days=120), day - timedelta(days=1))]
    )
    await db_session.flush()
    db_session.add(
        UserHolidayOverride(user_id=user.id, holiday_id=holiday.id, notify=True)
    )
    await db_session.commit()

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert job.last_error == "outside_term"


# UserDevice.bulletin_push_enabled gates ONLY the bulletin channel. It is
# read in exactly one place -- the token_query built above, when
# job.channel == "bulletin" -- so a device that opted out of bulletins
# must keep every other channel exactly as it was, and a device that
# never touched the flag (or explicitly turned it back on) must keep
# receiving bulletins.


async def _bulletin_flag_device(
    db_session,
    *,
    bulletin_push_enabled: bool | None = None,
    client_device_id: str = "dev-bulletin-flag",
    app_version: str = "2.1.0",
):
    user = User(student_id="b11203058")
    db_session.add(user)
    await db_session.flush()
    device_kwargs = dict(
        user_id=user.id,
        client_device_id=client_device_id,
        platform="ios",
        app_version=app_version,
    )
    # Omitting the kwarg entirely (rather than passing False/True) is what
    # stands in for "a device that never sent this field" -- the column's
    # own default applies, exactly as it would for a pre-migration row.
    if bulletin_push_enabled is not None:
        device_kwargs["bulletin_push_enabled"] = bulletin_push_enabled
    device = UserDevice(**device_kwargs)
    db_session.add(device)
    await db_session.flush()
    db_session.add(
        DevicePushToken(
            device_id=device.id,
            provider="apns",
            token_kind="standard",
            token_hash=f"hash-{client_device_id}",
            token_value=f"tok-{client_device_id}",
            bundle_id="org.ntust.app.TigerDuck",
        )
    )
    db_session.add(_push_to_start_token(device, token_value=f"pts-{client_device_id}"))
    await db_session.flush()
    return user, device


async def _delivered_device_ids_for_job(session, job_id) -> set:
    rows = (
        await session.execute(
            select(PushDelivery.device_id).where(PushDelivery.push_job_id == job_id)
        )
    ).scalars().all()
    return set(rows)


async def test_bulletin_flag_false_blocks_only_the_bulletin_channel(
    db_session, prepared_engine, test_settings, make_assignment, store_moodle_token
):
    """One opted-out device, three jobs: the bulletin is withheld, and an
    assignment reminder and a server-started Live Activity still land."""
    user, device = await _bulletin_flag_device(db_session, bulletin_push_enabled=False)
    due_at = datetime.now(UTC) + timedelta(days=1)
    await make_assignment(user_id=user.id, moodle_assignment_id=502, due_at=due_at)
    await store_moodle_token(user.id)

    bulletin_job = _job(
        user,
        channel="bulletin",
        scenario="bulletin_matched",
        dedupe_key="bulletin:test:flag-false",
    )
    reminder_job = _job(
        user,
        channel=REMINDER_CHANNEL,
        scenario="reminder_24h",
        dedupe_key="assignment:test:flag-false",
        payload={
            "title": "t",
            "body": "b",
            "moodle_assignment_id": 502,
            "due_epoch": int(due_at.timestamp()),
        },
    )
    activity_job = _start_job(user, device)
    db_session.add_all([bulletin_job, reminder_job, activity_job])
    await db_session.commit()

    worker = _worker(prepared_engine, test_settings, apple=ScriptedSender())
    await run_push_tick(worker)

    assert await _delivered_device_ids_for_job(db_session, bulletin_job.id) == set()
    assert device.id in await _delivered_device_ids_for_job(db_session, reminder_job.id)
    assert device.id in await _delivered_device_ids_for_job(db_session, activity_job.id)


@pytest.mark.parametrize("bulletin_push_enabled", [True, None], ids=["true", "unset"])
async def test_bulletin_flag_true_or_unset_receives_bulletin(
    db_session, prepared_engine, test_settings, bulletin_push_enabled
):
    """True (explicitly re-enabled) and unset (a device that predates the
    column, or a pre-2.1.0 client that never sends the field) both resolve
    to "deliver" -- only an explicit false withholds the bulletin."""
    user, device = await _bulletin_flag_device(
        db_session,
        bulletin_push_enabled=bulletin_push_enabled,
        client_device_id=f"dev-bulletin-{bulletin_push_enabled}",
    )
    assert device.bulletin_push_enabled is True

    job = _job(
        user,
        channel="bulletin",
        scenario="bulletin_matched",
        dedupe_key=f"bulletin:test:flag-{bulletin_push_enabled}",
    )
    db_session.add(job)
    await db_session.commit()

    worker = _worker(prepared_engine, test_settings, apple=ScriptedSender())
    await run_push_tick(worker)

    assert device.id in await _delivered_device_ids_for_job(db_session, job.id)


async def test_bulletin_job_reaches_only_its_target_devices(
    db_session, prepared_engine, test_settings
):
    """Subscriptions belong to a device, so a bulletin job names the devices
    whose rules matched and lands on those alone. A job written before that
    names none and still goes to every device with bulletin push on."""
    user, phone = await _bulletin_flag_device(
        db_session, client_device_id="dev-target-phone"
    )
    ipad = UserDevice(
        user_id=user.id,
        client_device_id="dev-target-ipad",
        platform="ipados",
        app_version="2.1.0",
    )
    db_session.add(ipad)
    await db_session.flush()
    db_session.add(
        DevicePushToken(
            device_id=ipad.id,
            provider="apns",
            token_kind="standard",
            token_hash="hash-dev-target-ipad",
            token_value="tok-dev-target-ipad",
            bundle_id="org.ntust.app.TigerDuck",
        )
    )
    targeted = _job(
        user,
        channel="bulletin",
        scenario="bulletin_matched",
        dedupe_key="bulletin:test:targeted",
        payload={"title": "t", "body": "b", "target_device_ids": [str(phone.id)]},
    )
    legacy = _job(
        user,
        channel="bulletin",
        scenario="bulletin_matched",
        dedupe_key="bulletin:test:legacy",
    )
    db_session.add_all([targeted, legacy])
    await db_session.commit()

    worker = _worker(prepared_engine, test_settings, apple=ScriptedSender())
    await run_push_tick(worker)

    assert await _delivered_device_ids_for_job(db_session, targeted.id) == {phone.id}
    assert await _delivered_device_ids_for_job(db_session, legacy.id) == {phone.id, ipad.id}


async def test_the_stale_job_sweep_reads_an_index(db_session):
    # Every tick, every 5s, starts with this sweep. push_jobs keeps 7 days
    # of rows, nearly all of them finished; the sweep wants only the few
    # stuck in `processing`, and without an index each tick reads them all.
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    await db_session.execute(
        text(
            "INSERT INTO push_jobs (user_id, dedupe_key, channel, scenario, fire_at, payload, status)"
            " SELECT :user, 'sent-' || n, 'system', 'sync_trigger', now(), '{}', 'sent'"
            " FROM generate_series(1, 2000) AS n"
        ),
        {"user": user.id},
    )
    # On an empty table the planner picks any index, by whatever statistics earlier tests left.
    await db_session.execute(text("ANALYZE push_jobs"))
    plan = (
        await db_session.execute(
            text(
                "EXPLAIN SELECT id FROM push_jobs "
                "WHERE status = 'processing' "
                "AND locked_at < now() - interval '5 minutes' "
                "FOR UPDATE SKIP LOCKED"
            )
        )
    ).scalars().all()

    assert "idx_push_jobs_stale_lock" in "\n".join(plan)


# The school's course changes reach a class start the app filed
# (tigerduck-backend#177): its source id names the course, day and first
# period of the meeting it announces.

_TAIPEI = ZoneInfo("Asia/Taipei")


def _at(day, hhmm):
    return datetime.combine(day, time.fromisoformat(hhmm), tzinfo=_TAIPEI)


def _class_start(user, device, *, scenario, day, period="3", start="10:20", end="12:10"):
    job = _start_job(
        user, device, scenario=scenario, source_id=f"CS2001301_{day:%Y%m%d}_{period}"
    )
    preparing = scenario == "classPreparing"
    job.payload = {
        **job.payload,
        "title": "資料結構",
        "subtitle": f"{start} - {end}",
        "locationText": "TR-412",
        "countdownTarget": _at(day, start if preparing else end).isoformat(),
        "progressStart": None if preparing else _at(day, start).isoformat(),
    }
    return job


async def _changed_class_start(db_session, *, scenario, changes, period="3", days_ahead=1):
    """A class start for the periods 3-4 meeting `days_ahead` from today of a
    course that also meets in period 6, with `changes` (kind, fields) to that
    day. Tomorrow by default, so its times are still ahead whenever the test runs."""
    user, device, _ = await _setup_user_device_token(db_session)
    db_session.add(_push_to_start_token(device))
    day = datetime.now(_TAIPEI).date() + timedelta(days=days_ahead)
    db_session.add_all(
        [
            _term(day - timedelta(days=30), day + timedelta(days=30)),
            UserCourse(
                user_id=user.id,
                semester="1151",
                course_key="client:1151:CS2001301",
                course_no="CS2001301",
                course_name="資料結構",
                schedule_json=[
                    {"day": day.isoweekday(), "periods": ["3", "4"]},
                    {"day": day.isoweekday(), "periods": ["6"]},
                ],
            ),
        ]
    )
    await db_session.flush()
    db_session.add_all(
        CourseChange(
            term_code="1151",
            course_no="CS2001301",
            kind=kind,
            mode="day",
            start_date=day,
            end_date=day,
            excluded_weekdays=[],
            created_by="ops@example.com",
            updated_by="ops@example.com",
            **fields,
        )
        for kind, fields in changes
    )
    job = _class_start(user, device, scenario=scenario, day=day, period=period)
    db_session.add(job)
    await db_session.commit()
    return job, day


def _sent_snapshot(apple):
    (request,) = apple.requests
    return request.message["aps"]["content-state"]["snapshot"]


def _reference(moment):
    return moment.timestamp() - 978307200


@pytest.mark.parametrize("scenario", ["classPreparing", "inClass"])
@pytest.mark.parametrize("periods", [None, ["3", "4"]])
async def test_a_cancelled_class_starts_no_activity(
    db_session, prepared_engine, test_settings, scenario, periods
):
    job, _ = await _changed_class_start(
        db_session, scenario=scenario, changes=[("cancelled", {"periods": periods})]
    )

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert (job.status, job.last_error) == ("cancelled", "class_changed")


async def test_a_cancelled_meeting_leaves_the_other_meeting_of_the_day(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(
        db_session, scenario="inClass", changes=[("cancelled", {"periods": ["6"]})]
    )

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert job.status == "sent"
    assert _sent_snapshot(apple)["subtitle"] == "10:20 - 12:10"


async def test_a_class_start_shows_the_changed_room_and_times(
    db_session, prepared_engine, test_settings
):
    job, day = await _changed_class_start(
        db_session,
        scenario="inClass",
        changes=[
            ("room", {"room": "IB-302", "periods": ["3", "4"]}),
            ("start", {"start_time": "10:00", "periods": ["3", "4"]}),
            ("end", {"end_time": "12:30", "periods": ["3", "4"]}),
        ],
    )

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    snapshot = _sent_snapshot(apple)
    assert snapshot["locationText"] == "IB-302"
    assert snapshot["subtitle"] == "10:00 - 12:30"
    assert snapshot["progressStart"] == _reference(_at(day, "10:00"))
    assert snapshot["countdownTarget"] == _reference(_at(day, "12:30"))
    assert apple.requests[0].message["aps"]["stale-date"] == int(_at(day, "12:30").timestamp())


async def test_a_class_preparing_start_counts_down_to_the_changed_start(
    db_session, prepared_engine, test_settings
):
    job, day = await _changed_class_start(
        db_session,
        scenario="classPreparing",
        changes=[
            ("start", {"start_time": "10:00", "periods": ["3", "4"]}),
            ("end", {"end_time": "11:50", "periods": ["3", "4"]}),
        ],
    )

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    snapshot = _sent_snapshot(apple)
    assert snapshot["subtitle"] == "10:00 - 11:50"
    assert snapshot["countdownTarget"] == _reference(_at(day, "10:00"))


async def test_a_later_start_holds_the_class_start_for_as_long(
    db_session, prepared_engine, test_settings
):
    job, day = await _changed_class_start(
        db_session,
        scenario="classPreparing",
        changes=[("start", {"start_time": "10:50", "periods": ["3", "4"]})],
    )
    fire_at = job.fire_at

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert job.status == "pending"
    assert job.fire_at == fire_at
    assert datetime.now(UTC) < job.available_at <= datetime.now(UTC) + timedelta(minutes=5)
    assert job.payload["countdownTarget"] == _at(day, "10:20").isoformat()

    # Half an hour later, when the job is claimed again.
    job.fire_at -= timedelta(minutes=30)
    job.available_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()
    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert job.status == "sent"
    assert _sent_snapshot(apple)["subtitle"] == "10:50 - 12:10"


async def test_a_class_start_moved_again_while_held_waits_for_the_new_start(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(
        db_session,
        scenario="classPreparing",
        changes=[("start", {"start_time": "10:50", "periods": ["3", "4"]})],
    )
    await _tick(db_session, prepared_engine, test_settings, [job])
    change = await db_session.scalar(select(CourseChange))
    change.start_time = "11:20"
    # Half an hour later: the first move is due, the second one is not.
    job.fire_at -= timedelta(minutes=30)
    job.available_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert job.status == "pending"


async def test_a_held_class_start_goes_out_as_filed_once_its_change_is_removed(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(
        db_session,
        scenario="classPreparing",
        changes=[("start", {"start_time": "10:50", "periods": ["3", "4"]})],
    )
    await _tick(db_session, prepared_engine, test_settings, [job])
    await db_session.delete(await db_session.scalar(select(CourseChange)))
    # The recheck a few minutes later.
    job.available_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert job.status == "sent"
    assert _sent_snapshot(apple)["subtitle"] == "10:20 - 12:10"


async def test_a_class_start_whose_changed_start_has_passed_is_dropped(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(
        db_session,
        scenario="classPreparing",
        changes=[("start", {"start_time": "00:00", "periods": ["3", "4"]})],
        days_ahead=0,
    )

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert (job.status, job.last_error) == ("cancelled", "class_changed")


async def test_a_change_to_the_days_other_meeting_leaves_the_start_alone(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(
        db_session,
        scenario="inClass",
        changes=[("room", {"room": "IB-302", "periods": ["6"]})],
    )

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert _sent_snapshot(apple)["locationText"] == "TR-412"


_MIDTERM = {"note_zh": "期中考", "note_en": "Midterm exam"}


async def test_a_class_start_says_its_class_is_an_assessment(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(
        db_session,
        scenario="classPreparing",
        changes=[("assessment", _MIDTERM), ("room", {"room": "IB-101"})],
    )

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    snapshot = _sent_snapshot(apple)
    assert (snapshot["assessment"], snapshot["locationText"], snapshot["roomChanged"]) == (
        True, "IB-101", True,
    )


async def test_a_class_start_drops_an_assessment_the_school_no_longer_lists(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(db_session, scenario="inClass", changes=[])
    job.payload = {**job.payload, "assessment": True}
    await db_session.commit()

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    snapshot = _sent_snapshot(apple)
    assert "assessment" not in snapshot
    assert "roomChanged" not in snapshot


@pytest.mark.parametrize(("locale", "location"), [("en-US", "Online"), ("zh-Hant-TW", "線上")])
async def test_an_online_class_start_reads_online_in_the_devices_language(
    db_session, prepared_engine, test_settings, locale, location
):
    job, _ = await _changed_class_start(
        db_session, scenario="classPreparing", changes=[("online", {"note_zh": "同步視訊"})]
    )
    (await db_session.scalar(select(UserDevice))).locale = locale
    await db_session.commit()

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    snapshot = _sent_snapshot(apple)
    assert (snapshot["locationText"], snapshot["roomChanged"]) == (location, True)
    assert "online" not in snapshot and "assessment" not in snapshot


async def test_a_cancelled_assessment_starts_no_activity(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(
        db_session, scenario="classPreparing",
        changes=[("assessment", _MIDTERM), ("online", {}), ("cancelled", {})],
    )

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert (job.status, job.last_error) == ("cancelled", "class_changed")


async def test_a_class_start_is_dropped_when_its_check_fails(
    db_session, prepared_engine, test_settings, monkeypatch
):
    job, _ = await _changed_class_start(db_session, scenario="inClass", changes=[])

    async def unreachable(*args, **kwargs):
        raise ConnectionError("database gone")

    monkeypatch.setattr(class_starts_module, "load_course_changes", unreachable)
    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert (job.status, job.last_error) == ("cancelled", "unverified_before_send")


async def test_a_changed_class_start_without_its_times_is_dropped(
    db_session, prepared_engine, test_settings
):
    job, _ = await _changed_class_start(
        db_session,
        scenario="inClass",
        changes=[("end", {"end_time": "12:30", "periods": ["3", "4"]})],
    )
    job.payload = {**job.payload, "subtitle": "Periods 3-4"}
    await db_session.commit()

    apple = await _tick(db_session, prepared_engine, test_settings, [job])

    assert apple.requests == []
    assert (job.status, job.last_error) == ("cancelled", "unverified_before_send")
