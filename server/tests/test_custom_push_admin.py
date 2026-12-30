"""The portal's custom push, on the admin listener: the payload both apps
read, the audience it counts and holds, and the send to that audience."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text, update

from server.academic_calendar.models import SemesterTerm
from server.academic_calendar.terms import current_term_code
from server.admin_audit import AdminAuditLog, AdminPreview
from server.auth.models import (
    AuthSession,
    DevicePushToken,
    PushDelivery,
    PushJob,
    User,
    UserDevice,
)
from server.bulletins.dispatcher import dispatch_pending_bulletins
from server.bulletins.models import Bulletin, BulletinDispatch
from server.db import build_session_factory
from server.feed_access import KEY as FEEDS_REQUIRE_SESSION
from server.models import CustomPushSend, DeviceRegistration
from server.push.apns_client import RecordingSender
from server.push.fcm_client import RecordingFcmSender
from server.push.job_payloads import (
    build_apns_for_job,
    build_custom_push_payload,
    build_fcm_for_job,
)
from server.push.pipeline import run_push_tick
from server.push.router import PushRouter
from server.sync.models.courses import UserCourse
from server.system_settings import SystemSetting
from server.tests.test_push_pipeline import _worker

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NOW = datetime(2026, 10, 4, 2, 0, tzinfo=UTC)
_NOTIFICATION_ID = "ecc66bcb4a75f302"
ACTOR = {"X-Admin-Actor": "ops@example.com"}
_MESSAGE = {"title": "停課通知", "body": "明天停課", "force_ring": False, "reason": "Typhoon"}


def _popup(*, force_ring: bool = False) -> dict:
    return build_custom_push_payload(
        title="停課通知",
        body="明天停課",
        force_ring=force_ring,
        notification_id=_NOTIFICATION_ID,
    )


def _record(*, force_ring: bool = False) -> dict:
    return build_custom_push_payload(
        title="停課通知",
        body="明天停課",
        force_ring=force_ring,
        bulletin_id=77,
    )


def _fcm_data(payload: dict) -> dict:
    return build_fcm_for_job(
        payload=payload, channel="custom", token_value="fcm-tok"
    ).data


def _apns_message(payload: dict) -> dict:
    return build_apns_for_job(
        payload=payload,
        channel="custom",
        token_value="ab" * 32,
        bundle_id="org.ntust.app.TigerDuck",
        now=_NOW,
    ).message


def test_a_popup_reaches_android_as_a_popup_it_shows() -> None:
    # FcmService shows a custom_push_popup only when it carries a
    # notification_id; a message of any other kind without a bulletin_id is
    # dropped without a word.
    data = _fcm_data(_popup())

    assert data["kind"] == "custom_push_popup"
    assert data["notification_id"] == _NOTIFICATION_ID
    assert (data["title"], data["body"]) == ("停課通知", "明天停課")


def test_a_popup_on_an_iphone_carries_what_the_tap_handler_reads() -> None:
    # TigerDuckApp.routeServerPushTap opens the in-app popup only when
    # kind, notification_id, title and body are all top-level keys.
    message = _apns_message(_popup())

    assert message["kind"] == "custom_push_popup"
    assert message["notification_id"] == _NOTIFICATION_ID
    assert (message["title"], message["body"]) == ("停課通知", "明天停課")
    assert message["aps"]["alert"] == {"title": "停課通知", "body": "明天停課"}


def test_a_recorded_push_points_both_apps_at_its_bulletin() -> None:
    data = _fcm_data(_record())
    message = _apns_message(_record())

    assert data["kind"] == "custom_push_bulletin"
    assert data["bulletin_id"] == "77"
    assert message["kind"] == "custom_push_bulletin"
    assert int(message["bulletin_id"]) == 77


@pytest.mark.parametrize("build", [_popup, _record], ids=["popup", "record"])
@pytest.mark.parametrize("force_ring", [False, True])
def test_an_iphone_rings_only_when_the_operator_asked(build, force_ring) -> None:
    aps = _apns_message(build(force_ring=force_ring))["aps"]

    assert ("sound" in aps) is force_ring


@pytest.mark.parametrize("build", [_popup, _record], ids=["popup", "record"])
@pytest.mark.parametrize("force_ring", [False, True])
def test_android_is_told_to_ring_only_when_the_operator_asked(build, force_ring) -> None:
    # FcmService picks the audible or silent channel from force_ring; the
    # channel id alongside it has to say the same thing.
    data = _fcm_data(build(force_ring=force_ring))

    assert data["force_ring"] == ("true" if force_ring else "false")
    assert data["android_channel_id"] == (
        "bulletins_sound" if force_ring else "bulletins_silent"
    )


async def _device(
    session,
    student_id: str,
    *,
    platform: str = "ios",
    device_class: str = "iphone",
    token: dict | None = None,
    **device,
) -> UserDevice:
    user = User(student_id=student_id)
    session.add(user)
    await session.flush()
    phone = UserDevice(
        user_id=user.id,
        client_device_id=f"{platform}-{student_id}",
        platform=platform,
        device_class=device_class,
        **device,
    )
    session.add(phone)
    await session.flush()
    session.add(
        DevicePushToken(
            device_id=phone.id,
            provider="fcm" if platform == "android" else "apns",
            token_kind="standard",
            token_hash=f"tok-{student_id}",
            token_value=f"tok-{student_id}",
            **{"status": "active", **(token or {})},
        )
    )
    await session.flush()
    return phone


def _anonymous(device_id: str, platform: str, device_class: str, token, linked=None):
    apple = platform == "apple"
    return DeviceRegistration(
        device_id=device_id,
        user_id=f"u-{device_id}",
        platform=platform,
        device_class=device_class,
        pts_token_hex="" if apple else token,
        device_token_hex=token if apple else None,
        bundle_id="",
        attrs_type="",
        apns_env="",
        linked_user_id=linked,
    )


async def _recipients(db_session) -> UserDevice:
    """A signed-in iPhone, and anonymous devices a recorded push's filter
    takes (an iPhone, an Apple row from before device_class, a Pixel) or
    leaves out (one linked to the student, one without a token)."""
    phone = await _device(db_session, "B1")
    for device_id, platform, device_class, token, linked in (
        ("anon-iphone", "apple", "iphone", "ab", None),
        ("anon-legacy", "apple", "", "ab", None),
        ("anon-pixel", "android", "android", "fcm", None),
        ("ios-B1", "apple", "iphone", "ab", phone.user_id),
        ("anon-no-token", "apple", "iphone", None, None),
    ):
        db_session.add(_anonymous(device_id, platform, device_class, token, linked))
    await db_session.commit()
    return phone


async def _preview(admin_client, **req) -> dict:
    resp = await admin_client.post("/admin/custom-push/preview", json=req)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _hold(admin_client, **req) -> dict:
    resp = await admin_client.post("/admin/custom-push/audiences", json=req)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _send(admin_client, request_id: str, **message):
    return await admin_client.post(
        "/admin/custom-push",
        json={"request_id": request_id, **_MESSAGE, **message},
        headers=ACTOR,
    )


async def _count(session, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


async def _waiting_on_locks(factory, count: int) -> None:
    async with asyncio.timeout(10), factory() as session:
        while True:
            waiting = await session.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
            await session.rollback()
            if waiting >= count:
                return
            await asyncio.sleep(0.01)


async def test_a_send_reports_and_stores_every_device_it_reaches(admin_client, db_session):
    """The toast after a send and the Devices reached tile, which sums each
    send's total, count the anonymous devices a recorded push's audience
    holds too; a popup reaches none of them."""
    await _recipients(db_session)
    expected, queued = {}, {}
    for keeps_record in (True, False):
        kind = "record" if keeps_record else "popup"
        held = await _hold(admin_client, target_classes=["iphone"], keeps_record=keeps_record)
        expected[kind] = held["matched"]["total"]
        queued[kind] = (await _send(admin_client, held["request_id"])).json()["queued"]

    rows = (await db_session.execute(select(CustomPushSend.kind, CustomPushSend.total))).all()

    assert dict(rows) == expected
    assert queued == expected
    assert expected == {"record": 3, "popup": 1}


async def test_the_preview_counts_the_anonymous_devices_only_a_recorded_push_reaches(
    admin_client, db_session
):
    """tigerduck-backend#96: the bulletin dispatcher also sends a recorded
    push to the anonymous devices its filter matches; a popup goes to
    signed-in devices only."""
    await _recipients(db_session)
    classes = {"target_classes": ["iphone", "android"]}

    record = await _preview(admin_client, keeps_record=True, **classes)
    popup = await _preview(admin_client, keeps_record=False, **classes)

    assert record["matched"] == {"iphone": 3, "android": 1, "total": 4}
    assert record["anonymous"] == {"iphone": 2, "android": 1, "total": 3}
    assert popup["matched"] == {"iphone": 1, "android": 0, "total": 1}


async def test_a_record_counts_and_queues_only_sessions_once_the_feeds_need_one(
    admin_client, db_session
):
    phone = await _recipients(db_session)
    await _device(db_session, "B2")
    db_session.add(
        AuthSession(
            user_id=phone.user_id,
            device_id=phone.id,
            refresh_token_hash="hash",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    db_session.add(SystemSetting(key=FEEDS_REQUIRE_SESSION, value={"on": True}))
    await db_session.commit()
    classes = {"target_classes": ["iphone", "android"]}

    record = await _preview(admin_client, keeps_record=True, **classes)
    popup = await _preview(admin_client, keeps_record=False, **classes)
    held = await _hold(admin_client, keeps_record=True, **classes)
    sent = (await _send(admin_client, held["request_id"])).json()

    assert record["matched"] == {"iphone": 1, "android": 0, "total": 1}
    assert record["anonymous"]["total"] == 0
    assert popup["matched"] == {"iphone": 2, "android": 0, "total": 2}
    assert sent["queued"] == 1


async def test_the_preview_counts_only_the_devices_the_pipeline_sends_to(
    admin_client, db_session, prepared_engine, test_settings
):
    now = datetime.now(UTC)
    reached = {
        (await _device(db_session, "S1")).id,
        (await _device(db_session, "S2", token={"expires_at": now + timedelta(days=1)})).id,
        (await _device(db_session, "S3", platform="android", device_class="android")).id,
    }
    await _device(db_session, "S4", token={"expires_at": now - timedelta(minutes=1)})
    await _device(db_session, "S5", platform="macos", device_class="mac")
    await _device(db_session, "S6", token={"status": "invalidated"})
    await _device(db_session, "S7", server_push_enabled=False)
    await _device(db_session, "S8", deleted_at=now)
    await db_session.commit()
    everyone = ["iphone", "ipad", "mac", "android", "android_tablet"]

    held = await _hold(admin_client, target_classes=everyone)
    assert (await _send(admin_client, held["request_id"])).status_code == 200
    await run_push_tick(_worker(prepared_engine, test_settings))

    delivered = set(
        (await db_session.execute(select(PushDelivery.device_id))).scalars().all()
    )
    assert held["matched"]["total"] == len(reached)
    assert held["matched"]["mac"] == 0
    assert delivered == reached


async def test_a_send_goes_to_the_audience_held_and_no_one_since(
    admin_client, db_session, prepared_engine, test_settings
):
    phone = await _recipients(db_session)
    record = await _hold(admin_client, target_classes=["iphone"], keeps_record=True)
    popup = await _hold(admin_client, target_classes=["iphone"])
    await _device(db_session, "LATE")
    db_session.add(_anonymous("anon-late", "apple", "iphone", "ab"))
    await db_session.commit()

    await _send(admin_client, record["request_id"])
    await _send(admin_client, popup["request_id"])

    router = PushRouter(apple=RecordingSender(), android=RecordingFcmSender())
    try:
        await dispatch_pending_bulletins(
            build_session_factory(prepared_engine), router, test_settings
        )
    finally:
        await router.close()

    jobs = (await db_session.execute(select(PushJob.device_id))).scalars().all()
    reached = (await db_session.execute(select(BulletinDispatch.device_id))).scalars().all()
    assert jobs == [phone.id, phone.id]
    assert sorted(reached) == ["anon-iphone", "anon-legacy"]


async def test_the_public_bulletin_row_holds_no_device_of_the_audience(
    admin_client, db_session
):
    """`GET /v3/bulletins` reads every listed bulletin's row whole."""
    await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"], keeps_record=True)

    await _send(admin_client, held["request_id"])

    bulletin = await db_session.scalar(select(Bulletin))
    assert "anon-" not in json.dumps(bulletin.dispatch_filter_json)


async def test_an_audience_holds_no_account_and_once_sent_only_its_count(
    admin_client, db_session
):
    phone = await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"])
    row = await db_session.get(AdminPreview, uuid.UUID(held["request_id"]))

    assert str(phone.user_id) not in json.dumps(row.subject)
    assert (await _send(admin_client, held["request_id"])).status_code == 200
    await db_session.refresh(row)
    assert str(phone.id) not in json.dumps(row.subject)


async def test_a_send_counts_only_the_anonymous_devices_still_taking_pushes(
    admin_client, db_session
):
    await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"], keeps_record=True)
    await db_session.execute(
        update(DeviceRegistration)
        .where(DeviceRegistration.device_id == "anon-legacy")
        .values(server_push_enabled=False)
    )
    await db_session.commit()

    resp = await _send(admin_client, held["request_id"])

    assert held["matched"]["total"] == 3
    assert resp.json()["queued"] == 2
    assert await db_session.scalar(select(CustomPushSend.total)) == 2


async def test_a_send_skips_the_held_devices_that_stopped_taking_pushes(
    admin_client, db_session
):
    kept = await _device(db_session, "KEPT")
    off = await _device(db_session, "OFF")
    gone = await _device(db_session, "GONE")
    expired = await _device(db_session, "EXPIRED")
    await db_session.commit()
    held = await _hold(admin_client, target_classes=["iphone"])
    await db_session.execute(
        update(UserDevice).where(UserDevice.id == off.id).values(server_push_enabled=False)
    )
    await db_session.execute(delete(User).where(User.id == gone.user_id))
    await db_session.execute(
        update(DevicePushToken)
        .where(DevicePushToken.device_id == expired.id)
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await db_session.commit()

    resp = await _send(admin_client, held["request_id"])

    assert resp.status_code == 200, resp.text
    assert (resp.json()["matched"], resp.json()["queued"]) == (4, 1)
    assert (await db_session.execute(select(PushJob.device_id))).scalars().all() == [kept.id]


async def test_sending_a_request_again_answers_the_first_send(admin_client, db_session):
    await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"], keeps_record=True)

    first = await _send(admin_client, held["request_id"])
    again = await _send(admin_client, held["request_id"])
    changed = await _send(admin_client, held["request_id"], title="Edited", reason="Other")

    assert first.status_code == again.status_code == 200
    assert (changed.status_code, changed.json()["detail"]) == (
        409, "already sent with a different title, reason"
    )
    assert again.json() == first.json() == {
        "request_id": held["request_id"],
        "kind": "record",
        "matched": 1,
        "queued": 3,
    }
    assert await _count(db_session, PushJob) == 1
    assert await _count(db_session, Bulletin) == 1
    assert await _count(db_session, CustomPushSend) == 1
    assert await _count(db_session, AdminAuditLog) == 1


async def test_two_sends_of_one_request_at_once_send_it_once(
    admin_client, db_session, prepared_engine
):
    await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"], keeps_record=True)
    factory = build_session_factory(prepared_engine)

    async with factory() as holder:
        await holder.execute(
            select(AdminPreview)
            .where(AdminPreview.id == uuid.UUID(held["request_id"]))
            .with_for_update()
        )
        sends = [asyncio.create_task(_send(admin_client, held["request_id"])) for _ in range(2)]
        await _waiting_on_locks(factory, 2)
        await holder.rollback()
    first, second = await asyncio.gather(*sends)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert await _count(db_session, PushJob) == 1
    assert await _count(db_session, Bulletin) == 1
    assert await _count(db_session, CustomPushSend) == 1
    assert await _count(db_session, AdminAuditLog) == 1


@pytest.mark.parametrize("target", ["user", "device"])
async def test_a_send_refuses_a_reason_naming_the_student_it_targets(
    admin_client, db_session, target
):
    phone = await _device(db_session, "B11015001")
    await _device(db_session, "B22222222")
    await db_session.commit()
    by = {"user": {"user_id": "b11015001"}, "device": {"device_id": str(phone.id)}}
    held = await _hold(admin_client, target_classes=["iphone"], **by[target])

    resp = await _send(admin_client, held["request_id"], reason="Asked by b11015001")

    assert (resp.status_code, resp.json()["detail"]) == (422, "reason names the student id")
    assert await _count(db_session, PushJob) == 0


async def test_a_student_id_stored_in_lower_case_is_found_in_the_reason(
    admin_client, db_session
):
    phone = await _device(db_session, "b11015001")
    await db_session.commit()
    held = await _hold(admin_client, target_classes=["iphone"], device_id=str(phone.id))

    resp = await _send(admin_client, held["request_id"], reason="Asked by B11015001")

    assert resp.status_code == 422


async def test_a_push_to_everyone_takes_a_reason_holding_a_recipients_id(
    admin_client, db_session
):
    """Every recipient's id is no part of a broadcast's reason; a short one
    such as a test account's would refuse unrelated reasons."""
    await _device(db_session, "TEST")
    await db_session.commit()
    held = await _hold(admin_client, target_classes=["iphone"])

    resp = await _send(admin_client, held["request_id"], reason="Latest build")

    assert resp.status_code == 200, resp.text


async def test_the_state_of_a_request_waits_for_its_send_and_answers_it(
    admin_client, db_session, prepared_engine
):
    await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"])
    state = f"/admin/custom-push/{held['request_id']}"
    factory = build_session_factory(prepared_engine)

    before = await admin_client.get(state)
    async with factory() as holder:
        await holder.execute(
            select(AdminPreview)
            .where(AdminPreview.id == uuid.UUID(held["request_id"]))
            .with_for_update()
        )
        send = asyncio.create_task(_send(admin_client, held["request_id"]))
        await _waiting_on_locks(factory, 1)
        during = asyncio.create_task(admin_client.get(state))
        await _waiting_on_locks(factory, 2)
        await holder.rollback()
    sent, during = await asyncio.gather(send, during)
    unknown = await admin_client.get(f"/admin/custom-push/{uuid.uuid4().hex}")

    assert before.json() == {"sent": False}
    assert during.json() == {"sent": True, **sent.json()}
    assert unknown.status_code == 404


async def test_an_audience_held_too_long_sends_nothing(admin_client, db_session):
    await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"])
    await db_session.execute(
        update(AdminPreview).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await db_session.commit()

    resp = await _send(admin_client, held["request_id"])
    unknown = await _send(admin_client, "0" * 32)

    assert resp.status_code == 410
    assert unknown.status_code == 404
    assert await _count(db_session, PushJob) == 0
    assert await _count(db_session, CustomPushSend) == 0
    assert await _count(db_session, AdminAuditLog) == 0


async def test_a_send_takes_a_reason_the_portals_rule_keeps(admin_client, db_session):
    """The portal checks a reason by its rule (portal/app/operator_text.py),
    which keeps emoji sequences; the backend does not refuse them again."""
    await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"])

    resp = await _send(admin_client, held["request_id"], reason="family \U0001f468\u200d\U0001f469\u200d\U0001f467 trip")

    assert resp.status_code == 200, resp.text


async def test_a_send_takes_no_empty_reason(admin_client, db_session):
    await _recipients(db_session)
    held = await _hold(admin_client, target_classes=["iphone"])

    resp = await _send(admin_client, held["request_id"], reason="")

    assert resp.status_code == 422
    assert await _count(db_session, PushJob) == 0


async def test_a_class_named_twice_counts_once(admin_client, db_session):
    await _device(db_session, "LEGACY", device_class="")
    await db_session.commit()

    preview = await _preview(admin_client, target_classes=["iphone", "iphone"])

    assert preview["matched"] == {"iphone": 1, "total": 1}


async def test_a_list_id_past_bigint_is_refused(admin_client, db_session):
    resp = await admin_client.post(
        "/admin/custom-push/preview", json={"target_classes": ["iphone"], "list_id": 2**63}
    )

    assert resp.status_code == 422


async def test_nobody_to_send_to_holds_nothing(admin_client, db_session):
    resp = await admin_client.post(
        "/admin/custom-push/audiences", json={"target_classes": ["iphone"]}
    )

    assert resp.status_code == 422
    assert await _count(db_session, AdminPreview) == 0


async def _course_takers(db_session) -> list[UserDevice]:
    """Three published terms, the middle one current, and four students
    with an iPhone each: two take CS2001301 this term, one dropped it and
    one took it last term. The anonymous iPhones from `_recipients` take
    nothing."""
    await _recipients(db_session)
    today = date.today()
    db_session.add_all(
        [
            SemesterTerm(
                code="1142",
                start_date=today - timedelta(days=200),
                end_date=today - timedelta(days=100),
            ),
            SemesterTerm(
                code="1151",
                start_date=today - timedelta(days=30),
                end_date=today + timedelta(days=60),
            ),
            SemesterTerm(
                code="1152",
                start_date=today + timedelta(days=90),
                end_date=today + timedelta(days=180),
            ),
        ]
    )
    phones = []
    for student, term, status in (
        ("s1", "1151", "enrolled"),
        ("s2", "1151", "enrolled"),
        ("s3", "1151", "dropped"),
        ("s4", "1142", "enrolled"),
    ):
        phone = await _device(db_session, student)
        db_session.add(
            UserCourse(
                user_id=phone.user_id,
                semester=term,
                course_key="CS2001301",
                course_no="CS2001301",
                course_name="資料結構",
                enrollment_status=status,
            )
        )
        phones.append(phone)
    await db_session.commit()
    return phones


async def test_a_course_code_finds_its_takers_in_the_current_term(admin_client, db_session):
    await _course_takers(db_session)

    body = await _preview(admin_client, target_classes=["iphone"], course_code=" cs2001301 ")

    assert body["term"] == await current_term_code(db_session, datetime.now(UTC))
    assert body["term"] == "1151"
    assert body["course"] == {"code": "CS2001301", "name": "資料結構", "students": 2}
    # The two takers' iPhones; anonymous devices take no course.
    assert body["matched"] == {"iphone": 2, "total": 2}
    assert body["anonymous"] == {"iphone": 0, "total": 0}


async def test_a_course_nobody_takes_this_term_is_a_miss(admin_client, db_session):
    await _course_takers(db_session)

    body = await _preview(admin_client, target_classes=["iphone"], course_code="CS9999301")
    held = await admin_client.post(
        "/admin/custom-push/audiences",
        json={"target_classes": ["iphone"], "course_code": "CS9999301"},
    )

    assert body["course"] is None
    assert body["matched"]["total"] == 0
    assert held.status_code == 422
    assert held.json()["detail"] == "no student takes CS9999301 in 1151"
    assert await _count(db_session, AdminPreview) == 0


async def test_a_course_push_goes_to_its_takers_devices_only(admin_client, db_session):
    phones = await _course_takers(db_session)

    held = await _hold(
        admin_client, target_classes=["iphone", "android"], course_code="CS2001301"
    )
    resp = await _send(admin_client, held["request_id"])

    assert resp.json()["matched"] == 2
    jobs = (await db_session.execute(select(PushJob.device_id))).scalars().all()
    assert set(jobs) == {phones[0].id, phones[1].id}
    assert await _count(db_session, Bulletin) == 0


_TARGETS = [
    {"user_id": "b1"},
    {"device_id": "ios-B1"},
    {"list_id": 1},
    {"course_code": "CS2001301"},
    {"versions": {"apple": {"op": "lt", "versions": ["4.3.0"]}}},
]
_TARGET_IDS = ["user", "device", "list", "course", "version"]


@pytest.mark.parametrize("target", _TARGETS, ids=_TARGET_IDS)
async def test_a_targeted_push_cannot_keep_a_record(admin_client, db_session, target):
    """A recorded push becomes a bulletin every user's feed lists, which a
    push meant for one user, device, list, course or app version must not."""
    await _recipients(db_session)
    req = {"target_classes": ["iphone"], "keeps_record": True, **target}

    preview = await admin_client.post("/admin/custom-push/preview", json=req)
    held = await admin_client.post("/admin/custom-push/audiences", json=req)

    assert preview.status_code == held.status_code == 422
    assert await _count(db_session, AdminPreview) == 0
    # The same target as a popup still counts.
    assert "total" in (
        await _preview(admin_client, **{**req, "keeps_record": False})
    )["matched"]


async def test_a_student_id_targets_that_students_devices(admin_client, db_session):
    phone = await _recipients(db_session)
    await _device(db_session, "B2")
    await db_session.commit()

    held = await _hold(admin_client, target_classes=["iphone"], user_id=" b1 ")
    await _send(admin_client, held["request_id"])

    audit = await db_session.scalar(select(AdminAuditLog))
    assert held["matched"]["total"] == 1
    assert (audit.target_user_id, audit.target_device_id) == (phone.user_id, None)


async def test_a_course_push_is_audited_with_its_course_term_and_reason(
    admin_client, db_session
):
    await _course_takers(db_session)

    held = await _hold(admin_client, target_classes=["iphone"], course_code="CS2001301")
    await _send(admin_client, held["request_id"], force_ring=True)

    row = await db_session.scalar(select(AdminAuditLog))
    assert (row.actor, row.action) == ("ops@example.com", "push.custom.send")
    assert row.target_user_id is None
    assert row.detail["request_id"] == held["request_id"]
    assert row.detail["course_code"] == "CS2001301"
    assert row.detail["term"] == "1151"
    assert row.detail["matched"] == 2
    assert row.detail["reason"] == "Typhoon"


@pytest.mark.parametrize("code", ["", "   "])
async def test_a_blank_course_code_is_refused(admin_client, db_session, code) -> None:
    """Read as no course, a blank code would widen the push to every student."""
    await _recipients(db_session)
    req = {"target_classes": ["iphone"], "course_code": code}

    preview = await admin_client.post("/admin/custom-push/preview", json=req)
    held = await admin_client.post("/admin/custom-push/audiences", json=req)

    assert preview.status_code == held.status_code == 422
    assert await _count(db_session, AdminPreview) == 0


async def _versions(db_session) -> dict[str, UserDevice]:
    """Signed-in devices of both apps, by a name each, with the version each
    one reported."""
    devices = {}
    for name, platform, device_class, version in (
        ("iphone-old", "ios", "iphone", "4.1.1"),
        ("iphone-short", "ios", "iphone", "4.2"),
        ("iphone-ten", "ios", "iphone", "4.10.0"),
        ("iphone-silent", "ios", "iphone", None),
        ("iphone-odd", "ios", "iphone", "dev"),
        ("ipad-new", "ipados", "ipad", "4.3.0"),
        ("pixel-old", "android", "android", "4.1.1"),
        ("pixel-fdroid", "android", "android", "4.2.0-fdroid"),
        ("pixel-classless", "android", "", "4.3.0"),
    ):
        devices[name] = await _device(
            db_session, name, platform=platform, device_class=device_class, app_version=version
        )
    await db_session.commit()
    return devices


_IPHONES = {"iphone-old", "iphone-short", "iphone-ten", "iphone-silent", "iphone-odd"}
_ANDROIDS = {"pixel-old", "pixel-fdroid", "pixel-classless"}


@pytest.mark.parametrize(
    ("rules", "reached"),
    [
        # A family with no rule takes every version, an unreported one too.
        ({}, _IPHONES | {"ipad-new"} | _ANDROIDS),
        (
            {"apple": {"op": "in", "versions": ["4.2.0", "4.10"]}},
            {"iphone-short", "iphone-ten"} | _ANDROIDS,
        ),
        ({"apple": {"op": "lt", "versions": ["4.2.0"]}}, {"iphone-old"} | _ANDROIDS),
        ({"apple": {"op": "lte", "versions": ["4.2.0"]}}, {"iphone-old", "iphone-short"} | _ANDROIDS),
        ({"apple": {"op": "gt", "versions": ["4.2.0"]}}, {"iphone-ten", "ipad-new"} | _ANDROIDS),
        (
            {"apple": {"op": "gte", "versions": ["4.2.0"]}},
            {"iphone-short", "iphone-ten", "ipad-new"} | _ANDROIDS,
        ),
        # The F-Droid build of a version is that version.
        ({"android": {"op": "in", "versions": ["4.2.0"]}}, _IPHONES | {"ipad-new", "pixel-fdroid"}),
        (
            {
                "apple": {"op": "gte", "versions": ["4.3.0"]},
                "android": {"op": "lt", "versions": ["4.2.0"]},
            },
            {"iphone-ten", "ipad-new", "pixel-old"},
        ),
    ],
)
async def test_a_version_rule_reaches_its_app_versions_only(
    admin_client, db_session, rules, reached
) -> None:
    devices = await _versions(db_session)

    held = await _hold(
        admin_client, target_classes=["iphone", "ipad", "android"], versions=rules
    )
    resp = await _send(admin_client, held["request_id"])

    jobs = set((await db_session.execute(select(PushJob.device_id))).scalars())
    assert {name for name, device in devices.items() if device.id in jobs} == reached
    assert resp.json()["queued"] == held["matched"]["total"] == len(reached)


async def test_a_device_updated_after_the_audience_was_held_is_left_out(
    admin_client, db_session
) -> None:
    devices = await _versions(db_session)
    held = await _hold(
        admin_client,
        target_classes=["iphone"],
        versions={"apple": {"op": "lt", "versions": ["4.3.0"]}},
    )
    devices["iphone-old"].app_version = "4.3.0"
    await db_session.commit()

    resp = await _send(admin_client, held["request_id"])

    jobs = set((await db_session.execute(select(PushJob.device_id))).scalars())
    assert jobs == {devices["iphone-short"].id}
    assert (resp.json()["matched"], resp.json()["queued"]) == (2, 1)


async def test_a_version_rule_joins_the_other_targets(admin_client, db_session) -> None:
    for student, version in (("B1", "4.1.1"), ("B2", "4.3.0")):
        await _device(db_session, student, app_version=version)
    await db_session.commit()
    rule = {"apple": {"op": "lt", "versions": ["4.2.0"]}}

    totals = [
        (await _preview(admin_client, target_classes=["iphone"], user_id=u, versions=rule))[
            "matched"
        ]["total"]
        for u in ("b1", "b2")
    ]

    assert totals == [1, 0]


async def test_the_audit_row_names_the_version_rules_of_the_classes_sent_to(
    admin_client, db_session
) -> None:
    await _versions(db_session)
    apple = {"op": "in", "versions": ["4.1.1", "4.2"]}

    held = await _hold(
        admin_client,
        target_classes=["iphone"],
        versions={"apple": apple, "android": {"op": "lt", "versions": ["4.2.0"]}},
    )
    await _send(admin_client, held["request_id"])

    detail = await db_session.scalar(select(AdminAuditLog.detail))
    assert detail["versions"] == {"apple": apple}


@pytest.mark.parametrize(
    "rule",
    [
        {"op": "in", "versions": []},
        {"op": "lt", "versions": ["4.1.0", "4.2.0"]},
        {"op": "lt", "versions": []},
        {"op": "lt", "versions": [""]},
        {"op": "lt", "versions": ["4.2.0-fdroid"]},
        {"op": "lt", "versions": ["v4"]},
        {"op": "lt", "versions": ["\u0664.2"]},
        {"op": "about", "versions": ["4.2.0"]},
    ],
)
async def test_a_version_rule_that_names_no_version_is_refused(
    admin_client, db_session, rule
) -> None:
    """Read as no rule, it would send to every version."""
    await _versions(db_session)

    resp = await admin_client.post(
        "/admin/custom-push/audiences",
        json={"target_classes": ["iphone"], "versions": {"apple": rule}},
    )

    assert resp.status_code == 422
    assert await _count(db_session, AdminPreview) == 0


async def test_a_rule_for_an_unknown_app_or_a_misspelled_field_is_refused(
    admin_client, db_session
) -> None:
    await _versions(db_session)
    rule = {"op": "lt", "versions": ["4.2.0"]}

    for body in ({"versions": {"ios": rule}}, {"version": {"apple": rule}}):
        resp = await admin_client.post(
            "/admin/custom-push/audiences", json={"target_classes": ["iphone"], **body}
        )
        assert resp.status_code == 422, body
