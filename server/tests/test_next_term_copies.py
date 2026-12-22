"""The 1151 courses apps file under 1152 (server/sync/next_term_copies.py):
refused at upload, and replaced with tombstones by the data migration."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from server.academic_calendar.models import SemesterTerm
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier
from server.db import build_session_factory
from server.sync.models import UserChangeLog, UserCourse, UserCourseTombstone, UserSyncState
from server.sync.next_term_copies import COPIES_1152_DELETE, next_regular_term

pytestmark = pytest.mark.asyncio(loop_scope="session")

LOGIN_BODY = {
    "student_id": "B11015000",
    "password": "pw",
    "moodle_token": "tok",
    "device_info": {"client_device_id": "iphone-abc", "platform": "ios"},
}


async def _sign_in(client) -> tuple[dict, uuid.UUID]:
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="b11015000")
    )
    login = (await client.post("/v3/auth/login", json=LOGIN_BODY)).json()
    return {"Authorization": f"Bearer {login['access_token']}"}, uuid.UUID(login["user"]["id"])


async def _upload(client, headers, *courses: tuple[str, str], **extra) -> dict:
    answer = await client.post("/v3/sync/courses/upload", headers=headers, json={
        "courses": [{"semester": t, "course_no": no, "course_name": no} for t, no in courses],
        **extra,
    })
    assert answer.status_code == 200
    return answer.json()


async def _rows(factory, user_id) -> tuple[list, list]:
    async with factory() as session:
        courses = (await session.execute(
            select(UserCourse.semester, UserCourse.course_no, UserCourse.source)
            .where(UserCourse.user_id == user_id)
        )).all()
        tombstones = (await session.execute(
            select(
                UserCourseTombstone.course_key, UserCourseTombstone.user_added,
                UserCourseTombstone.deleted_by_reset, UserCourseTombstone.deleted_by_device_id,
            ).where(UserCourseTombstone.user_id == user_id)
        )).all()
    return sorted(courses), tombstones


async def test_the_next_regular_term_follows_fall_and_spring_only() -> None:
    assert [next_regular_term(c) for c in ("1151", "1152", "099 2", "115H", "abc1")] == [
        "1152", "1161", None, None, None
    ]


async def test_an_upload_tombstones_a_copy_of_the_term_in_session_and_keeps_the_rest(client) -> None:
    factory = await _with_term_in_session(client)
    headers, user_id = await _sign_in(client)
    await _upload(client, headers, ("1151", "CS1"), ("1151", "CS2"))

    answer = await _upload(
        client, headers, ("1152", "CS1"), ("1152", "CS2"), ("1152", "CS9"),
        force_keys=["client:1152:CS2"], roster_terms=["1152"],
    )
    again = await _upload(client, headers, ("1152", "CS1"), ("1152", "CS9"), roster_terms=["1152"])

    courses, tombstones = await _rows(factory, user_id)
    assert courses == [
        ("1151", "CS1", "ntust_portal"), ("1151", "CS2", "ntust_portal"),
        ("1152", "CS2", "user_added"), ("1152", "CS9", "ntust_portal"),
    ]
    assert tombstones == [("client:1152:CS1", False, False, None)]
    assert (answer["skipped_tombstoned"], answer["accepted_keys"]) == (
        1, ["client:1152:CS2", "client:1152:CS9"]
    )
    assert again["accepted_keys"] == ["client:1152:CS9"]
    async with factory() as session:
        deletes = await session.scalar(
            select(func.count()).select_from(UserChangeLog).where(
                UserChangeLog.user_id == user_id, UserChangeLog.operation == "delete"
            )
        )
    assert deletes == 1


async def _with_term_in_session(client):
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        session.add(SemesterTerm(code="1151", start_date=date(2026, 9, 14), end_date=date(2027, 1, 8)))
        await session.commit()
    return factory


async def test_a_hand_added_course_stays_when_a_later_upload_lists_it(client) -> None:
    factory = await _with_term_in_session(client)
    headers, user_id = await _sign_in(client)
    await _upload(client, headers, ("1151", "CS1"))
    await _upload(client, headers, ("1152", "CS1"), force_keys=["client:1152:CS1"])

    answer = await _upload(client, headers, ("1152", "CS1"))

    courses, tombstones = await _rows(factory, user_id)
    assert ("1152", "CS1", "user_added") in courses
    assert (tombstones, answer["accepted_keys"]) == ([], ["client:1152:CS1"])


async def test_a_copy_of_the_same_upload_or_of_a_hidden_course_is_refused(client) -> None:
    factory = await _with_term_in_session(client)
    headers, user_id = await _sign_in(client)
    async with factory() as session:
        session.add(UserCourseTombstone(
            user_id=user_id, course_key="client:1151:CS2", semester="1151", course_no="CS2"
        ))
        await session.commit()

    answer = await _upload(client, headers, ("1151", "CS1"), ("1152", "CS1"), ("1152", "CS2"))

    courses, tombstones = await _rows(factory, user_id)
    assert courses == [("1151", "CS1", "ntust_portal")]
    assert sorted(k for k, *_ in tombstones) == ["client:1151:CS2", "client:1152:CS1", "client:1152:CS2"]
    assert answer["accepted_keys"] == ["client:1151:CS1"]


async def test_a_reset_tombstone_of_a_copy_becomes_one_that_hides_it(client) -> None:
    factory = await _with_term_in_session(client)
    headers, user_id = await _sign_in(client)
    await _upload(client, headers, ("1151", "CS1"))
    async with factory() as session:
        session.add(UserCourseTombstone(
            user_id=user_id, course_key="client:1152:CS1", semester="1152", course_no="CS1",
            deleted_by_reset=True,
        ))
        await session.commit()
        before = (await session.get(UserSyncState, user_id)).current_revision

    await _upload(client, headers, ("1152", "CS1"))

    _, tombstones = await _rows(factory, user_id)
    async with factory() as session:
        after = (await session.get(UserSyncState, user_id)).current_revision
    assert tombstones == [("client:1152:CS1", False, False, None)]
    assert after > before


async def test_a_first_import_leaves_out_copies_and_keeps_hand_adds(client) -> None:
    factory = await _with_term_in_session(client)
    headers, user_id = await _sign_in(client)

    answer = await client.post("/v3/sync/initial-upload", headers=headers, json={"courses": [
        {"semester": t, "course_key": f"client:{t}:{no}", "course_no": no, "course_name": no, "source": s}
        for t, no, s in [
            ("1151", "CS1", "ntust_portal"), ("1151", "CS2", "ntust_portal"),
            ("1152", "CS1", "ntust_portal"), ("1152", "CS2", "user_added"),
        ]
    ] + [
        {"semester": "1152", "course_key": "portal-1152-CS1", "course_no": "CS1", "course_name": "CS1"},
        {"semester": "1152", "course_key": "mine-1152-CS2", "course_no": "CS2", "course_name": "CS2",
         "source": "user_added"},
    ]})

    assert answer.status_code == 200
    courses, tombstones = await _rows(factory, user_id)
    assert [c for c in courses if c[0] == "1152"] == [("1152", "CS2", "user_added")] * 2
    assert tombstones == [("client:1152:CS1", False, False, None)]


async def test_a_copy_brings_a_month_old_tombstone_back_to_the_released_apps(client) -> None:
    factory = await _with_term_in_session(client)
    headers, user_id = await _sign_in(client)
    await _upload(client, headers, ("1151", "CS1"))
    old = datetime.now(UTC) - timedelta(days=31)
    async with factory() as session:
        session.add(UserCourseTombstone(
            user_id=user_id, course_key="client:1152:CS1", semester="1152", course_no="CS1", deleted_at=old
        ))
        await session.commit()

    await _upload(client, headers, ("1152", "CS1"))

    async with factory() as session:
        deleted_at = await session.scalar(
            select(UserCourseTombstone.deleted_at).where(UserCourseTombstone.user_id == user_id)
        )
    assert deleted_at > old + timedelta(days=30)


async def test_the_migration_statement_replaces_1152_copies_with_tombstones_once(client) -> None:
    factory = build_session_factory(client.app.state.engine)
    headers, user_id = await _sign_in(client)
    # No term published yet, so the upload refuses nothing.
    await _upload(client, headers, ("1151", "CS1"), ("1152", "CS1"), ("1152", "CS9"))
    await _upload(client, headers, ("1152", "CS3"), force_keys=["client:1152:CS3"])
    await _upload(client, headers, ("1151", "CS3"), ("1152", "CS4"))
    async with factory() as session:
        session.add(UserCourseTombstone(
            user_id=user_id, course_key="client:1151:CS4", semester="1151", course_no="CS4"
        ))
        await session.commit()

    async with factory() as session:
        before = (await session.get(UserSyncState, user_id)).current_revision
        await session.execute(COPIES_1152_DELETE)
        await session.commit()
    async with factory() as session:
        after = (await session.get(UserSyncState, user_id)).current_revision
        await session.execute(COPIES_1152_DELETE)
        await session.commit()
    async with factory() as session:
        rerun = (await session.get(UserSyncState, user_id)).current_revision

    courses, tombstones = await _rows(factory, user_id)
    assert courses == [
        ("1151", "CS1", "ntust_portal"), ("1151", "CS3", "ntust_portal"),
        ("1152", "CS3", "user_added"), ("1152", "CS9", "ntust_portal"),
    ]
    assert sorted(k for k, *_ in tombstones) == ["client:1151:CS4", "client:1152:CS1", "client:1152:CS4"]
    assert after > before and rerun == after
