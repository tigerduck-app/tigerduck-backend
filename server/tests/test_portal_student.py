"""The Student page's reads (docs/portal/MOCK-SPEC.md 2.7) against the
server's tables: the account and its devices, a deleted account's receipt,
the timeline, and the Sync, Push queue and Sessions tabs. In the server suite
for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes import student as routes  # noqa: E402
from portal.app.routes.moodle import manual_tests  # noqa: E402
from server.auth.models import (  # noqa: E402
    NO_PUSH_PLATFORMS,
    AuthSession,
    DevicePushToken,
    ExternalAccount,
    PushAttempt,
    PushJob,
    User,
    UserDevice,
)
from server.syncjobs.models import SyncJob, SyncRun  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _request  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)


async def _student(db_session) -> tuple[User, UserDevice]:
    user = User(student_id="B11000001", display_name="Wang", created_at=NOW - timedelta(days=30))
    db_session.add(user)
    await db_session.flush()
    phone = UserDevice(
        user_id=user.id, client_device_id="C-1", platform="ios", app_version="4.1.0",
        app_build="134", device_model="iPhone17,1", cloud_sync_enabled=True,
    )
    gone = UserDevice(
        user_id=user.id, client_device_id="C-2", platform="android", deleted_at=NOW,
    )
    db_session.add_all([phone, gone])
    await db_session.flush()
    db_session.add(DevicePushToken(
        device_id=phone.id, provider="apns", token_kind="standard", environment="production",
        token_hash="h1", token_value="t", status="active",
    ))
    await db_session.commit()
    return user, phone


async def _views(pool) -> list[str]:
    return [r["action"] for r in await pool.fetch("SELECT action FROM admin_audit_log")]


async def test_a_student_shows_their_account_and_devices_once_audited(pool, db_session):
    user, phone = await _student(db_session)

    shown = await routes.student(user.id, _request(), pool=pool)
    await routes.student(user.id, _request(), pool=pool)

    assert (shown["student_id"], shown["deleted"], shown["account"]["failure"]) == (
        "B11000001", None, None,
    )
    assert [d["device_id"] for d in shown["devices"]] == [str(phone.id)]
    device = shown["devices"][0]
    assert device["push_token"] == {"provider": "apns", "environment": "production"}
    assert (device["model"], device["app_build"], device["switches"]["cloud_sync"]) == (
        "iPhone17,1", "134", True,
    )
    assert await _views(pool) == ["student.view"]


async def test_a_deleted_student_answers_the_receipt_only(pool, db_session):
    user, _ = await _student(db_session)
    await pool.execute("DELETE FROM users WHERE id = $1", user.id)
    await pool.execute(
        "INSERT INTO admin_audit_log (actor, action, target_user_id, detail)"
        " VALUES ('ops', 'user.deregister', $1, $2::jsonb)",
        user.id,
        # As deregister_student writes it (portal/app/routes/deregister.py).
        json.dumps({"devices": 2, "reference": "hmac", "receipt": "r-1",
                    "deleted_counts": {"users": 1, "user_devices": 2}, "detached_counts": {},
                    "reason": "Asked to"}),
    )

    shown = await routes.student(user.id, _request(), pool=pool)

    assert shown == {
        "id": str(user.id),
        "deleted": {"at": shown["deleted"]["at"], "by": "admin", "receipt": "r-1",
                    "devices": 2, "rows": 3},
    }
    assert await _views(pool) == ["user.deregister", "student.view"]
    with pytest.raises(HTTPException) as missing:
        await routes.timeline(user.id, _request(), pool=pool)
    assert missing.value.status_code == 404


async def _history(db_session, user: User, phone: UserDevice) -> None:
    account = ExternalAccount(user_id=user.id, provider="ntust_sso", external_user_id="b1")
    db_session.add(account)
    await db_session.flush()
    job = SyncJob(user_id=user.id, external_account_id=account.id, job_type="ntust_courses")
    db_session.add(job)
    await db_session.flush()
    first = AuthSession(
        user_id=user.id, device_id=phone.id, refresh_token_hash="a",
        issued_at=NOW - timedelta(days=3), signed_in_at=NOW - timedelta(days=3),
        expires_at=NOW + timedelta(days=27),
        revoked_at=NOW - timedelta(days=2), revoked_reason="rotated",
    )
    db_session.add(first)
    await db_session.flush()
    second = AuthSession(
        user_id=user.id, device_id=phone.id, refresh_token_hash="b",
        issued_at=NOW - timedelta(days=2), signed_in_at=NOW - timedelta(days=3),
        expires_at=NOW + timedelta(days=28),
    )
    ended = AuthSession(
        user_id=user.id, device_id=phone.id, refresh_token_hash="c",
        issued_at=NOW - timedelta(days=10), signed_in_at=NOW - timedelta(days=10),
        expires_at=NOW + timedelta(days=20),
        revoked_at=NOW - timedelta(days=9), revoked_reason="logout",
    )
    db_session.add_all([
        second, ended,
        SyncRun(sync_job_id=job.id, user_id=user.id, status="succeeded", fetched_count=5,
                changed_count=1, started_at=NOW - timedelta(hours=1),
                finished_at=NOW - timedelta(hours=1) + timedelta(seconds=4)),
        SyncRun(sync_job_id=job.id, user_id=user.id, status="failed", error="invalid_token",
                started_at=NOW - timedelta(days=1), finished_at=NOW - timedelta(days=1)),
    ])
    await db_session.flush()
    first.replaced_by_session_id = second.id
    await db_session.commit()


async def test_the_timeline_merges_its_sources_newest_first_by_pages(
    pool, db_session, monkeypatch
):
    user, phone = await _student(db_session)
    await _history(db_session, user, phone)
    monkeypatch.setattr(routes, "PAGE", 3)

    first = await routes.timeline(user.id, _request(), pool=pool)
    rest = await routes.timeline(
        user.id, _request(), pool=pool, before=first["next_before"]
    )
    synced = await routes.timeline(user.id, _request(), pool=pool, kinds="sync,crash")

    seen = [(e["kind"], e["title"], e["status"]) for e in first["entries"] + rest["entries"]]
    # The rotation is routine and not shown; the sign-in it continued is.
    assert seen == [
        ("sync", "Moodle sync: ntust_courses", "OK"),
        ("sync", "Moodle sync: ntust_courses", "Failed"),
        ("sign_in", "Signed in", "OK"),
        ("session", "Signed out", "Signed out"),
        ("sign_in", "Signed in", "OK"),
        ("sign_in", "Account created", "Created"),
    ]
    assert rest["next_before"] is None
    assert first["entries"][0]["detail"] == "5 fetched, 1 changed"
    assert [e["kind"] for e in synced["entries"]] == ["sync", "sync"]


async def test_entries_of_one_instant_are_split_across_pages_without_loss(
    pool, db_session, monkeypatch
):
    user, _ = await _student(db_session)
    devices = [
        UserDevice(user_id=user.id, client_device_id=f"T-{i}", platform="ios") for i in range(3)
    ]
    db_session.add_all(devices)
    await db_session.flush()
    db_session.add_all(
        AuthSession(
            user_id=user.id, device_id=device.id, refresh_token_hash=f"t{i}",
            issued_at=NOW - timedelta(hours=1), signed_in_at=NOW - timedelta(hours=1),
            expires_at=NOW + timedelta(days=30),
        )
        for i, device in enumerate(devices)
    )
    await db_session.commit()
    monkeypatch.setattr(routes, "PAGE", 2)

    pages, before = [], None
    while True:
        page = await routes.timeline(user.id, _request(), pool=pool, before=before)
        pages.append([e["title"] for e in page["entries"]])
        if not (before := page["next_before"]):
            break

    assert pages == [["Signed in", "Signed in"], ["Signed in", "Account created"]]


async def test_a_missing_student_or_a_foreign_cursor_is_refused(pool, db_session):
    user, _ = await _student(db_session)
    for read in (
        routes.student(uuid.uuid4(), _request(), pool=pool),
        routes.timetable(uuid.uuid4(), _request(), pool=pool),
        routes.timeline(user.id, _request(), pool=pool, before="yesterday"),
        routes.timeline(user.id, _request(), pool=pool, before=NOW.isoformat()),
        routes.timeline(user.id, _request(), pool=pool, before=f"{NOW.isoformat()}~x1"),
    ):
        with pytest.raises(HTTPException) as refused:
            await read
        assert refused.value.status_code in (404, 422)

    empty = await routes.timetable(user.id, _request(), pool=pool)
    assert (empty["courses"], empty["changes"]) == ([], [])


async def test_the_sync_tab_names_each_job_state(pool, db_session):
    user, phone = await _student(db_session)
    await _history(db_session, user, phone)
    await pool.execute(
        "UPDATE sync_jobs SET status = 'running', locked_at = now() - interval '11 minutes'"
    )

    tab = await routes.sync(user.id, _request(), pool=pool)

    assert [(j["job_type"], j["status"]) for j in tab["jobs"]] == [("ntust_courses", "stuck")]
    assert [(r["status"], r["seconds"], r["error_code"]) for r in tab["runs"]] == [
        ("ok", 4, None), ("failed", 0, "invalid_token"),
    ]
    assert tab["shared"] == {
        "courses": 0, "assignments": 0, "colors": 0, "names": 0, "tombstones": 0,
    }


async def test_sessions_list_the_live_ones_from_their_first_sign_in(pool, db_session):
    user, phone = await _student(db_session)
    await _history(db_session, user, phone)

    tab = await routes.sessions(user.id, _request(), pool=pool)

    assert len(tab["sessions"]) == 1
    live = tab["sessions"][0]
    assert (live["device_id"], live["reuse_detected"]) == (str(phone.id), False)
    assert abs(live["created_at"] - (NOW - timedelta(days=3))) < timedelta(seconds=1)

    # Auth marks a reuse on the rotated token presented again, not the live one.
    await pool.execute("UPDATE auth_sessions SET reuse_detected_at = now() WHERE refresh_token_hash = 'a'")
    await pool.execute("DELETE FROM user_devices WHERE id = $1", phone.id)
    again = (await routes.sessions(user.id, _request(), pool=pool))["sessions"]
    assert [(s["device_id"], s["reuse_detected"]) for s in again] == [(None, True)]


async def test_sessions_linked_both_ways_by_a_retried_refresh_still_list(pool, db_session):
    user, phone = await _student(db_session)
    a, b = (
        AuthSession(user_id=user.id, device_id=phone.id, refresh_token_hash=h,
                    issued_at=NOW - timedelta(minutes=5), expires_at=NOW + timedelta(days=30))
        for h in ("ra", "rb")
    )
    db_session.add_all([a, b])
    await db_session.flush()
    a.replaced_by_session_id, b.replaced_by_session_id = b.id, a.id
    await db_session.commit()

    tab = await routes.sessions(user.id, _request(), pool=pool)

    assert len(tab["sessions"]) == 2


async def test_the_push_queue_lists_queued_pushes_and_sent_ones(pool, db_session):
    user, phone = await _student(db_session)
    job = PushJob(
        user_id=user.id, dedupe_key="system:test:a", channel="system", scenario="reauth_required",
        fire_at=NOW + timedelta(hours=1), available_at=NOW + timedelta(hours=1),
        payload={"title": "Sign in again", "body": "b", "kind": "reauth"},
    )
    sent = PushJob(
        user_id=user.id, dedupe_key="system:test:b", channel="system", scenario="reauth_required",
        fire_at=NOW - timedelta(hours=1), available_at=NOW - timedelta(hours=1),
        payload={"title": "t", "body": "b"}, status="sent",
    )
    went = PushJob(
        user_id=user.id, dedupe_key="system:test:c", channel="system", scenario="reauth_required",
        fire_at=NOW - timedelta(hours=2), available_at=NOW - timedelta(hours=2),
        payload={"title": "t", "body": "b"}, status="sent",
    )
    db_session.add_all([job, sent, went])
    await db_session.flush()
    db_session.add_all([
        PushAttempt(
            push_job_id=sent.id, user_id=user.id, device_id=phone.id, provider="apns",
            attempt=1, result="rejected", code="BadDeviceToken", at=NOW - timedelta(hours=1),
        ),
        PushAttempt(
            push_job_id=went.id, user_id=user.id, device_id=phone.id, provider="apns",
            attempt=1, result="accepted", at=NOW - timedelta(hours=2),
        ),
    ])
    await db_session.commit()

    tab = await routes.push_queue(user.id, _request(), pool=pool)

    assert [(q["title"], q["kind"]) for q in tab["queued"]] == [("Sign in again", "reauth")]
    assert tab["queued"][0]["recipients"] == [{"device_id": str(phone.id), "token_ready": True}]
    assert [(a["result"], a["code"], a["device_id"]) for a in tab["attempts"]] == [
        ("rejected", "BadDeviceToken", str(phone.id)), ("accepted", None, str(phone.id)),
    ]

    # Signing the device in as another student removes it from this account.
    await pool.execute("DELETE FROM user_devices WHERE id = $1", phone.id)
    after = await routes.push_queue(user.id, _request(), pool=pool)
    assert [a["device_id"] for a in after["attempts"]] == [None, None]


async def test_a_queued_pen_pal_push_names_the_devices_that_take_it(pool, db_session):
    user, phone = await _student(db_session)
    db_session.add(PushJob(
        user_id=user.id, dedupe_key="pen_pal:test", channel="system", scenario="pen_pal_request",
        fire_at=NOW + timedelta(hours=1), available_at=NOW + timedelta(hours=1), payload={"kind": "pen_pal_request"},
    ))
    await db_session.commit()

    async def named() -> list[str]:
        (push,) = (await routes.push_queue(user.id, _request(), pool=pool))["queued"]
        assert push["title"] == "Pen pal request"
        return [r["device_id"] for r in push["recipients"]]

    assert await named() == []
    await pool.execute("UPDATE user_devices SET pen_pal_push_enabled = true WHERE id = $1", phone.id)
    assert await named() == [str(phone.id)]


async def test_a_computer_is_no_recipient_of_a_queued_push(pool, db_session, monkeypatch):
    async def no_tick(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(manual_tests, "run_pipeline_now", no_tick)
    user, phone = await _student(db_session)
    for platform in NO_PUSH_PLATFORMS:
        computer = UserDevice(user_id=user.id, client_device_id=platform, platform=platform)
        db_session.add(computer)
        await db_session.flush()
        db_session.add(DevicePushToken(
            device_id=computer.id, provider="apns", token_kind="standard",
            token_hash=platform, token_value=platform, status="active",
        ))
    await db_session.commit()

    sent = await manual_tests.send_test_reauth_push(_request(), student_id="B11000001", pool=pool)
    tab = await routes.push_queue(user.id, _request(), pool=pool)

    assert json.loads(sent.body)["devices"] == 1
    [queued] = tab["queued"]
    assert queued["recipients"] == [{"device_id": str(phone.id), "token_ready": True}]


async def test_an_override_shows_as_the_switch_and_its_intervention_on_the_timeline(
    pool, db_session
):
    user, phone = await _student(db_session)
    override = await pool.fetchval(
        "INSERT INTO admin_sync_overrides (user_id, device_id, switch, value, app_value_before,"
        " created_by) VALUES ($1, $2, 'cloud_sync', false, true, 'ops') RETURNING id",
        user.id, phone.id,
    )
    await pool.execute(
        "INSERT INTO student_interventions (user_id, device_id, override_id, action, reason_code,"
        " reason, before, after, actor) VALUES ($1, $2, $3, 'sync_switch', 'test', 'Check',"
        " $4::jsonb, $5::jsonb, 'ops')",
        user.id, phone.id, override,
        json.dumps({"title": "Set Cloud sync Off", "target": "iPhone17,1 C-1", "value": "On (app)"}),
        json.dumps({"value": "Off (admin)", "switch": "cloud_sync"}),
    )

    shown = await routes.student(user.id, _request(), pool=pool)
    held = (await routes.timeline(user.id, _request(), pool=pool, kinds="intervention"))["entries"]
    await pool.execute("UPDATE admin_sync_overrides SET released_at = now(), released_by = 'app_report'")
    released = (await routes.timeline(user.id, _request(), pool=pool, kinds="intervention"))["entries"]
    await pool.execute("UPDATE admin_sync_overrides SET released_by = 'signed_out'")
    signed_out = (await routes.timeline(user.id, _request(), pool=pool, kinds="intervention"))["entries"]

    device = shown["devices"][0]
    assert device["switches"]["cloud_sync"] is False
    assert (device["overrides"]["cloud_sync"]["value"], device["overrides"]["cloud_sync"]["by"]) == (False, "ops")
    assert [(e["title"], e["status"], e["intervention"]["undo"]) for e in held] == [
        ("Set Cloud sync Off", "Done", "available"),
    ]
    assert held[0]["intervention"]["switch"] == "cloud_sync"
    assert [(e["status"], e["intervention"]["undo"]) for e in released] == [
        ("Released: the app reported", "released"),
    ]
    assert signed_out[0]["status"] == "Released: signed out"


async def test_the_records_show_on_the_student_page(pool, db_session):
    user, phone = await _student(db_session)
    await pool.execute(
        "UPDATE users SET last_login_at = $2 WHERE id = $1", user.id, NOW - timedelta(days=2)
    )
    await pool.execute(
        "UPDATE user_devices SET notification_permission = 'denied' WHERE id = $1", phone.id
    )
    job = await pool.fetchval(
        "INSERT INTO push_jobs (user_id, dedupe_key, channel, scenario, fire_at, available_at,"
        " payload, status) VALUES ($1, 'system:x', 'system', 'reauth_required', now(), now(),"
        " '{\"kind\": \"reauth\"}'::jsonb, 'sent') RETURNING id",
        user.id,
    )
    # Before the last sign-in; answered by a later session; routine; and two that count.
    for at, stage, code in (
        (NOW - timedelta(days=3), "login", "old"),
        (NOW - timedelta(hours=3), "refresh", "session_revoked"),
        (NOW - timedelta(hours=2), "login", "moodle_verification_failed"),
        (NOW - timedelta(minutes=90), "refresh", "refresh_duplicate"),
        (NOW - timedelta(hours=1), "login", "moodle_invalid_token"),
        # Answered by the token Moodle accepted since.
        (NOW - timedelta(minutes=30), "credentials", "moodle_invalid_token"),
    ):
        await pool.execute(
            "INSERT INTO auth_attempts (user_id, device_id, stage, code, at)"
            " VALUES ($1, $2, $3, $4, $5)", user.id, phone.id, stage, code, at,
        )
    db_session.add(AuthSession(
        user_id=user.id, device_id=phone.id, refresh_token_hash="r",
        issued_at=NOW - timedelta(hours=2, minutes=30), expires_at=NOW + timedelta(days=30),
    ))
    db_session.add(ExternalAccount(
        user_id=user.id, provider="ntust_sso", external_user_id="b11000001",
        last_auth_success_at=NOW - timedelta(minutes=10),
    ))
    await db_session.commit()
    await pool.execute(
        "INSERT INTO device_switch_changes (user_id, device_id, switch, value)"
        " VALUES ($1, $2, 'cloud_sync_enabled', false)", user.id, phone.id,
    )
    await pool.execute(
        "INSERT INTO device_sync_applies (user_id, device_id, result, code, at)"
        " VALUES ($1, $2, 'applied', NULL, $3)", user.id, phone.id, NOW - timedelta(days=1),
    )
    await pool.execute(
        "INSERT INTO device_sync_applies (user_id, device_id, result, code)"
        " VALUES ($1, $2, 'failed', 'decode')", user.id, phone.id,
    )
    await pool.execute(
        "INSERT INTO push_attempts (push_job_id, user_id, device_id, provider, attempt, result, code)"
        " VALUES ($1, $2, $3, 'apns', 1, 'rejected', 'exception')", job, user.id, phone.id,
    )

    shown = await routes.student(user.id, _request(), pool=pool)
    entries = (await routes.timeline(user.id, _request(), pool=pool, kinds="sign_in,switch,sync"))["entries"]
    sync = await routes.sync(user.id, _request(), pool=pool)
    queue = await routes.push_queue(user.id, _request(), pool=pool)

    failure = shown["account"]["failure"]
    assert (failure["stage"], failure["code"], failure["count"]) == ("login", "moodle_invalid_token", 2)
    assert shown["devices"][0]["notifications"] == "denied"
    titled = {(e["kind"], e["title"], e["status"]) for e in entries}
    assert {
        ("sign_in", "Sign-in refused", "Refused"),
        ("switch", "Cloud sync Off", "Changed in the app"),
        ("sync", "Apply failed on the device", "Failed"),
    } <= titled
    assert [(a["result"], a["error_code"]) for a in sync["applies"]] == [("failed", "decode")]
    assert [(a["provider"], a["result"], a["code"]) for a in queue["attempts"]] == [
        ("apns", "error", "exception"),
    ]
    # A cursor at one of the new entries pages on.
    cursor = routes.next_cursor(entries)
    assert routes.parse_cursor(cursor)[1] == entries[-1]["id"]
