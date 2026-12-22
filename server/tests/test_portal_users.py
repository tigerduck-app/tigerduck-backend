"""The portal's Status numbers and a student's week, run against the
server's tables. In the server suite for the reason
test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import _asyncpg_dsn  # noqa: E402
from portal.app.routes.student import timetable  # noqa: E402
from portal.app.routes.users import user_stats  # noqa: E402
from server.academic_calendar.models import CourseChange, SemesterTerm  # noqa: E402
from server.auth.models import (  # noqa: E402
    AuthSession,
    DeviceActiveDay,
    ExternalAccount,
    ExternalAccountCredential,
    PushDelivery,
    PushJob,
    User,
    UserDevice,
)
from server.bulletins.models import Bulletin, BulletinDispatch  # noqa: E402
from server.models import DeviceRegistration  # noqa: E402
from server.sync.models import (  # noqa: E402
    UserCourse,
    UserCourseSkippedDate,
    UserSettingsDocument,
)
from server.syncjobs.models import SyncJob  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

_REQUEST = SimpleNamespace(
    state=SimpleNamespace(actor="ops@example.com"),
    url=SimpleNamespace(path="/api/users"),
)
_TAIPEI = ZoneInfo("Asia/Taipei")


@pytest_asyncio.fixture(loop_scope="session")
async def portal_pool(test_settings, db_session):
    pool = await asyncpg.create_pool(
        _asyncpg_dsn(test_settings.database_url), min_size=1, max_size=2
    )
    yield pool
    await pool.close()


def _today() -> date:
    return datetime.now(_TAIPEI).date()


async def _user(
    db_session, student_id: str, *, account: str | None = "active", credential: bool = True, **fields
) -> User:
    """A user, with a school account holding a stored credential unless told otherwise."""
    user = User(student_id=student_id, **fields)
    db_session.add(user)
    await db_session.flush()
    if account is not None:
        ea = ExternalAccount(
            user_id=user.id,
            provider="ntust_sso",
            external_user_id=student_id,
            credential_status=account,
        )
        db_session.add(ea)
        if credential:
            await db_session.flush()
            db_session.add(
                ExternalAccountCredential(
                    external_account_id=ea.id, encryption_key_id="v1", ciphertext=b"c", nonce=b"n", aad="a"
                )
            )
    return user


async def _sync_job(db_session, user: User, status: str) -> None:
    account_id = await db_session.scalar(
        select(ExternalAccount.id).where(ExternalAccount.user_id == user.id)
    )
    db_session.add(
        SyncJob(user_id=user.id, external_account_id=account_id, job_type="moodle_assignments", status=status)
    )


def _job(user: User, channel: str, *, status: str = "sent", **fields) -> PushJob:
    now = datetime.now(UTC)
    return PushJob(
        user_id=user.id,
        dedupe_key=f"{channel}-{now.timestamp()}-{status}-{fields.get('payload')}",
        channel=channel,
        scenario=channel,
        fire_at=now,
        payload=fields.pop("payload", {}),
        status=status,
        **fields,
    )


def _delivery(job: PushJob, status: str, *, device: UserDevice | None = None) -> PushDelivery:
    return PushDelivery(
        push_job_id=job.id,
        user_id=job.user_id,
        device_id=device.id if device else None,
        provider="apns",
        token_kind="standard",
        token_hash=f"{job.id}-{status}",
        status=status,
        sent_at=datetime.now(UTC) if status == "sent" else None,
    )


async def test_daily_active_users_count_the_days_their_devices_were_seen(
    db_session, portal_pool
):
    now = datetime.now(UTC)
    active = await _user(db_session, "a1")
    earlier = await _user(db_session, "a2")
    gone = await _user(db_session, "a3", deleted_at=now)
    for user, days_ago, devices in ((active, 0, 2), (earlier, 10, 1), (gone, 0, 1)):
        for n in range(devices):
            device = UserDevice(user_id=user.id, client_device_id=f"d{n}", platform="ios")
            db_session.add(device)
            await db_session.flush()
            seen = now - timedelta(days=days_ago)
            db_session.add(DeviceActiveDay(
                device_id=device.id, day=_today() - timedelta(days=days_ago), first_at=seen, last_at=seen,
            ))
    # Another student signed in on this one's device, which deleted it.
    left = await _user(db_session, "a4")
    db_session.add(AuthSession(
        user_id=left.id, device_id=None, refresh_token_hash="left", issued_at=now,
        expires_at=now + timedelta(days=90), revoked_at=now, revoked_reason="logout",
    ))
    await db_session.commit()

    stats = await user_stats(pool=portal_pool)

    daily = stats["active"]["daily"]
    assert len(daily) == 90
    assert daily[-1] == {"day": _today(), "users": 2}
    assert {"day": _today() - timedelta(days=10), "users": 1} in daily
    assert stats["active"]["last_7d"] == 2
    assert stats["users"]["total"] == 3
    assert stats["users"]["new_7d"] == 3
    weekly = stats["users"]["weekly"]
    assert len(weekly) == 12
    assert weekly[-1]["users"] == 3
    assert weekly[-1]["week"].isoweekday() == 1


async def test_school_accounts_split_signed_in_needs_sign_in_and_failing(
    db_session, portal_pool
):
    await _user(db_session, "s1")
    await _user(db_session, "s2", account="invalid")
    failing = await _user(db_session, "s3")
    await _sync_job(db_session, failing, "failed")
    await _user(db_session, "s4", account=None)
    await db_session.commit()

    stats = await user_stats(pool=portal_pool)

    assert stats["accounts"] == {"signed_in": 1, "needs_sign_in": 1, "failing": 1}


async def test_a_school_account_without_a_stored_credential_needs_sign_in(db_session, portal_pool):
    """Deregistering a student's last device drops the credential but leaves the
    status active, and no sync job runs to correct it."""
    await _user(db_session, "s1")
    await _user(db_session, "s2", credential=False)
    await db_session.commit()

    stats = await user_stats(pool=portal_pool)

    assert stats["accounts"] == {"signed_in": 1, "needs_sign_in": 1, "failing": 0}


async def test_devices_by_version_feature_share_and_daily_count(db_session, portal_pool):
    user = await _user(db_session, "d1")
    off = await _user(db_session, "d2")
    now = datetime.now(UTC)
    db_session.add_all(
        [
            UserDevice(user_id=user.id, client_device_id="p1", platform="ios", app_version="2.8.2"),
            UserDevice(
                user_id=off.id,
                client_device_id="p2",
                platform="android",
                app_version="2.4.0",
                bulletin_push_enabled=False,
                cloud_sync_enabled=False,
            ),
            UserDevice(
                user_id=user.id,
                client_device_id="p3",
                platform="ios",
                app_version="2.8.1",
                created_at=now - timedelta(days=5),
                deleted_at=now - timedelta(days=2),
            ),
            UserSettingsDocument(
                user_id=off.id, namespace="notification", document={"courses": {"enabled": False}}
            ),
            DeviceRegistration(
                device_id="anon-1",
                user_id="anon-1",
                pts_token_hex="",
                bundle_id="",
                attrs_type="",
                apns_env="",
            ),
        ]
    )
    await db_session.commit()

    stats = await user_stats(pool=portal_pool)

    devices = stats["devices"]
    assert devices["versions"] == [
        {"platform": "android", "app_version": "2.4.0", "devices": 1},
        {"platform": "ios", "app_version": "2.8.2", "devices": 1},
    ]
    assert devices["features"] == {
        "bulletin_push": 1,
        "live_activity": 2,
        "assignment_reminders": 2,
        "cloud_sync": 1,
        "course_name_sync": 2,
    }
    daily = devices["daily"]
    assert len(daily) == 20
    assert [d["devices"] for d in daily[-7:]] == [0, 1, 1, 1, 0, 0, 2]
    assert stats["anonymous_devices"] == 1


async def test_pushes_count_sent_and_failed_by_channel(db_session, portal_pool):
    user = await _user(db_session, "p1")
    course = _job(user, "course")
    bulletin = _job(user, "bulletin")
    old = _job(user, "course")
    db_session.add_all([course, bulletin, old])
    await db_session.flush()
    db_session.add_all(
        [
            _delivery(course, "sent"),
            _delivery(course, "failed"),
            _delivery(bulletin, "sent"),
            _delivery(bulletin, "skipped"),
        ]
    )
    stale = _delivery(old, "sent")
    stale.sent_at = datetime.now(UTC) - timedelta(days=2)
    db_session.add(stale)
    registration = DeviceRegistration(
        device_id="anon-2", user_id="anon-2", pts_token_hex="", bundle_id="", attrs_type="", apns_env=""
    )
    post = Bulletin(external_id="x1", source_url="https://example.com/x1", title="t")
    db_session.add_all([registration, post])
    await db_session.flush()
    db_session.add(
        BulletinDispatch(
            bulletin_id=post.id, device_id="anon-2", status="sent", sent_at=datetime.now(UTC)
        )
    )
    await db_session.commit()

    stats = await user_stats(pool=portal_pool)

    channels = {c["channel"]: (c["sent"], c["failed"]) for c in stats["pushes"]["channels"]}
    assert channels == {"course": (1, 1), "bulletin": (2, 0)}
    daily = stats["pushes"]["daily"]
    assert len(daily) == 7
    assert daily[-1] == {"day": _today(), "sent": 3, "failed": 1}
    assert sum(d["sent"] for d in daily) == 4


async def test_the_students_week_has_the_terms_courses_and_this_weeks_skipped_dates(
    db_session, portal_pool
):
    today = _today()
    monday = today - timedelta(days=today.isoweekday() - 1)
    user = await _user(db_session, "u1")
    db_session.add_all([
        SemesterTerm(code="1151", start_date=today - timedelta(days=60), end_date=today + timedelta(days=60)),
        SemesterTerm(code="1142", start_date=today - timedelta(days=200), end_date=today - timedelta(days=90)),
    ])
    course = UserCourse(
        user_id=user.id, semester="1151", course_key="k1", course_no="CS1", course_name="資料結構",
        classroom="TR-412", schedule_json={"2": ["3", "4"]},
    )
    db_session.add_all([
        course,
        UserCourse(user_id=user.id, semester="1142", course_key="k0", course_no="CS0", course_name="舊課"),
        UserCourse(
            user_id=user.id, semester="1151", course_key="k2", course_no="CS2", course_name="退選",
            enrollment_status="dropped",
        ),
    ])
    await db_session.flush()
    db_session.add_all(
        UserCourseSkippedDate(user_id=user.id, user_course_id=course.id, skipped_on=monday + timedelta(days=d))
        for d in (1, -6)
    )
    await db_session.commit()

    week = await timetable(user.id, _REQUEST, pool=portal_pool)

    assert (week["term"], week["week_start"]) == ("1151", monday)
    assert week["courses"] == [
        {
            "id": course.id, "course_no": "CS1", "name": "資料結構", "classroom": "TR-412",
            "schedule": [{"day": 2, "periods": ["3", "4"]}], "skipped": [monday + timedelta(days=1)],
        }
    ]


async def test_the_students_week_drops_schedule_entries_that_are_not_objects(db_session, portal_pool):
    today = _today()
    user = await _user(db_session, "s1")
    db_session.add(
        SemesterTerm(code="1151", start_date=today - timedelta(days=60), end_date=today + timedelta(days=60))
    )
    db_session.add(
        UserCourse(
            user_id=user.id,
            semester="1151",
            course_key="k1",
            course_no="CS1",
            course_name="c",
            schedule_json=[None, 3, {"day": 2, "periods": ["3"]}],
        )
    )
    await db_session.commit()

    page = await timetable(user.id, _REQUEST, pool=portal_pool)

    assert page["courses"][0]["schedule"] == [{"day": 2, "periods": ["3"]}]


async def test_the_students_week_lists_the_school_changes_to_its_courses_from_this_week_on(
    db_session, portal_pool
):
    today = _today()
    monday = today - timedelta(days=today.isoweekday() - 1)
    tuesday = monday + timedelta(days=1)
    user = await _user(db_session, "s1")
    db_session.add(
        SemesterTerm(code="1151", start_date=monday - timedelta(days=60), end_date=monday + timedelta(days=60))
    )
    db_session.add(
        UserCourse(
            user_id=user.id,
            semester="1151",
            course_key="k1",
            course_no="CS1",
            course_name="c",
            schedule_json=[{"day": 2, "periods": ["3"]}],
        )
    )
    await db_session.flush()

    def change(course_no: str, first: date, last: date, room: str) -> CourseChange:
        mode = "day" if first == last else "range"
        return CourseChange(
            term_code="1151", course_no=course_no, kind="room", mode=mode,
            start_date=first, end_date=last, room=room, created_by="ops", updated_by="ops",
        )

    db_session.add_all(
        [
            change("CS1", tuesday - timedelta(days=7), tuesday - timedelta(days=7), "over"),
            change("CS1", tuesday - timedelta(days=7), tuesday + timedelta(days=7), "running"),
            change("CS1", tuesday + timedelta(days=14), tuesday + timedelta(days=14), "ahead"),
            change("CS9", tuesday, tuesday, "not taken"),
        ]
    )
    await db_session.commit()

    page = await timetable(user.id, _REQUEST, pool=portal_pool)

    assert [(c["course_no"], c["kind"], c["room"], c["class_days"]) for c in page["changes"]] == [
        ("CS1", "room", "running", [tuesday, tuesday + timedelta(days=7)]),
        ("CS1", "room", "ahead", [tuesday + timedelta(days=14)]),
    ]


async def test_the_students_week_falls_back_to_a_free_form_semester_while_no_term_is_published(
    db_session, portal_pool
):
    meets = [{"day": 2, "periods": ["3"]}]
    only_free = await _user(db_session, "t1")
    mixed = await _user(db_session, "t2")
    db_session.add_all(
        [
            UserCourse(
                user_id=only_free.id, semester="fall", course_key="a", course_name="a",
                source="user_added", schedule_json=meets,
            ),
            UserCourse(
                user_id=mixed.id, semester="zzz", course_key="b", course_name="b",
                source="user_added", schedule_json=meets,
            ),
            UserCourse(
                user_id=mixed.id, semester="1142", course_key="c", course_name="c",
                source="user_added", schedule_json=meets,
            ),
        ]
    )
    await db_session.commit()

    free_page = await timetable(only_free.id, _REQUEST, pool=portal_pool)
    mixed_page = await timetable(mixed.id, _REQUEST, pool=portal_pool)

    assert (free_page["term"], len(free_page["courses"])) == ("fall", 1)
    assert mixed_page["term"] == "1142"


async def test_pushes_count_a_job_that_failed_before_any_delivery_once(db_session, portal_pool):
    user = await _user(db_session, "f1")
    no_device = _job(user, "assignment", status="failed")
    every_device = _job(user, "course", status="failed")
    db_session.add_all([no_device, every_device])
    await db_session.flush()
    db_session.add(_delivery(every_device, "failed"))
    await db_session.commit()

    stats = await user_stats(pool=portal_pool)

    channels = {c["channel"]: (c["sent"], c["failed"]) for c in stats["pushes"]["channels"]}
    assert channels == {"assignment": (0, 1), "course": (0, 1)}
    assert stats["pushes"]["daily"][-1]["failed"] == 2
