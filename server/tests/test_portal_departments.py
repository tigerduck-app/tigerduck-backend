"""The departments the Student page shows beside a student id. In the server suite
for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from portal.app.departments import DEPARTMENTS, shown_departments  # noqa: E402
from portal.app.routes import student as routes  # noqa: E402
from server.sync.models import UserDepartment  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _request  # noqa: E402
from server.tests.test_portal_student import _student  # noqa: E402


@pytest.mark.asyncio(loop_scope="session")
async def test_the_page_shows_what_the_app_sent_with_the_major_first(pool, db_session):
    user, _ = await _student(db_session)
    guessed = await routes.student(user.id, _request(), pool=pool)
    db_session.add_all([
        UserDepartment(user_id=user.id, kind=kind, name=name)
        for kind, name in (("minor", "應用外語系"), ("double_major", "設計系"), ("major", "資訊工程系"))
    ])
    await db_session.commit()
    sent = await routes.student(user.id, _request(), pool=pool)

    assert guessed["departments"] == []
    assert [(d["kind"], d["name"], d["guessed"]) for d in sent["departments"]] == [
        ("major", "資訊工程系", False), ("double_major", "設計系", False), ("minor", "應用外語系", False),
    ]


def test_a_student_whose_app_sent_no_major_gets_the_one_their_id_names():
    minor = {"kind": "minor", "name": "設計系"}

    assert shown_departments("B19915042", []) == [{"kind": "major", "name": "資訊工程系", "guessed": True}]
    assert [(d["kind"], d["guessed"]) for d in shown_departments("M19915042", [minor])] == [
        ("major", True), ("minor", False),
    ]


@pytest.mark.parametrize("student_id", ["B19999042", "A19915042", "B1991504", "B199150421", "demo", None])
def test_an_id_that_names_no_department_shows_none(student_id):
    assert shown_departments(student_id, []) == []


def test_the_names_are_the_ones_the_apps_show():
    strings = json.loads((ROOT / "app-translation/generated/backend/zh-Hant.json").read_text(encoding="utf-8"))
    prefix = "course_member_department_"
    named = {v for k, v in strings.items() if k.startswith(prefix) and "_" not in k.removeprefix(prefix)}

    assert set(DEPARTMENTS.values()) == named
