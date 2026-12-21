"""The 1151 courses apps file under 1152 (server/sync/next_term_copies.py):
refused at upload, and replaced with tombstones by the data migration."""

from __future__ import annotations

import uuid
from datetime import date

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
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        session.add(SemesterTerm(code="1151", start_date=date(2026, 9, 14), end_date=date(2027, 1, 8)))
        await session.commit()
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


async def test_the_migration_statement_replaces_1152_copies_with_tombstones_once(client) -> None:
    factory = build_session_factory(client.app.state.engine)
    headers, user_id = await _sign_in(client)
    # No term published yet, so the upload refuses nothing.
    await _upload(client, headers, ("1151", "CS1"), ("1152", "CS1"), ("1152", "CS9"))
    await _upload(client, headers, ("1152", "CS3"), force_keys=["client:1152:CS3"])
    await _upload(client, headers, ("1151", "CS3"))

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
    assert tombstones == [("client:1152:CS1", False, False, None)]
    assert after > before and rerun == after
