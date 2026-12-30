"""What an operator sees and does about a student's pen pals, on the admin
listener: the list without switches or nicknames, and ending one pairing as
an intervention with its reason."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from server.admin_audit import AdminAuditLog
from server.auth.models import StudentIntervention, User
from server.pen_pals import pairings
from server.pen_pals.models import PenPalPairing, PenPalSuspension
from server.tests.test_student_interventions import ACTOR, WHY, _one, _preview, _run, _take

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _students(admin_client, *student_ids: str) -> list[uuid.UUID]:
    async with admin_client.app.state.session_factory() as s:
        users = [User(student_id=student_id, display_name=f"Name of {student_id}") for student_id in student_ids]
        s.add_all(users)
        await s.commit()
        return [user.id for user in users]


async def _pair(admin_client, a: uuid.UUID, b: uuid.UUID) -> uuid.UUID:
    async with admin_client.app.state.session_factory() as s:
        pairing = await pairings.pair(s, a, b)
        await s.commit()
        return pairing.id


async def test_the_list_names_who_and_since_when_and_nothing_a_student_set(admin_client):
    me, first, second = await _students(admin_client, "B11000001", "B11000002", "B11000003")
    older = await _pair(admin_client, me, first)
    newer = await _pair(admin_client, second, me)

    mine = await admin_client.get(f"/admin/students/{me}/pen-pals", headers=ACTOR)
    theirs = await admin_client.get(f"/admin/students/{first}/pen-pals", headers=ACTOR)

    assert mine.status_code == 200, mine.text
    assert [(p["id"], p["user_id"], p["student_id"]) for p in mine.json()["pen_pals"]] == [
        (str(older), str(first), "B11000002"),
        (str(newer), str(second), "B11000003"),
    ]
    assert all(set(p) == {"id", "user_id", "student_id", "paired_at"} for p in mine.json()["pen_pals"])
    assert mine.json()["suspension"] is None
    assert "Name of" not in mine.text
    assert [(p["id"], p["student_id"]) for p in theirs.json()["pen_pals"]] == [(str(older), "B11000001")]


async def test_the_list_tells_of_the_suspension_that_holds(admin_client):
    (me,) = await _students(admin_client, "B11000001")
    async with admin_client.app.state.session_factory() as s:
        s.add(PenPalSuspension(student_id="B11000001", by="op@example.com", reason="Appealed", lifted_at=datetime.now(UTC)))
        s.add(PenPalSuspension(student_id="B11000001", by="op@example.com", reason="Repeated requests"))
        await s.commit()

    listed = (await admin_client.get(f"/admin/students/{me}/pen-pals", headers=ACTOR)).json()

    assert (listed["suspension"]["by"], listed["suspension"]["reason"]) == ("op@example.com", "Repeated requests")


async def test_the_list_of_an_unknown_student_is_not_found(admin_client):
    listed = await admin_client.get(f"/admin/students/{uuid.uuid4()}/pen-pals", headers=ACTOR)

    assert listed.status_code == 404


async def test_ending_a_pairing_removes_it_and_records_the_reason_without_the_other_student(admin_client):
    me, other, third = await _students(admin_client, "B11000001", "B11000002", "B11000003")
    ended = await _pair(admin_client, me, other)
    kept = await _pair(admin_client, me, third)

    shown, ran = await _run(admin_client, me, {"action": "end_pen_pal", "pairing_id": str(ended)})

    assert ran.status_code == 200, ran.text
    assert shown["rows"][0]["after"] == "Ended"
    assert await _one(admin_client, select(PenPalPairing.id)) == [kept]
    (history,) = await _one(admin_client, select(StudentIntervention))
    assert (history.user_id, history.action, history.reason_code) == (me, "end_pen_pal", "support_case")
    kept_text = json.dumps([history.before, history.after])
    assert str(other) not in kept_text and "B11000002" not in kept_text
    (audit,) = await _one(admin_client, select(AdminAuditLog))
    assert (audit.action, audit.target_user_id, audit.reason_code, audit.actor) == (
        "pen_pal.end", me, "support_case", "ops@example.com",
    )
    assert audit.detail == {}


async def test_another_students_pairing_is_refused(admin_client):
    me, other, third = await _students(admin_client, "B11000001", "B11000002", "B11000003")
    theirs = await _pair(admin_client, other, third)

    for body in ({"action": "end_pen_pal", "pairing_id": str(theirs)}, {"action": "end_pen_pal"}):
        refused = await admin_client.post(f"/admin/students/{me}/interventions/preview", json=body, headers=ACTOR)
        assert refused.status_code == 422

    assert await _one(admin_client, select(PenPalPairing.id)) == [theirs]


async def test_a_pairing_ended_since_the_preview_changes_nothing(admin_client):
    me, other = await _students(admin_client, "B11000001", "B11000002")
    pairing = await _pair(admin_client, me, other)
    shown = await _preview(admin_client, me, {"action": "end_pen_pal", "pairing_id": str(pairing)})
    async with admin_client.app.state.session_factory() as s:
        await pairings.end(s, pairing)
        await s.commit()

    late = await _take(admin_client, me, shown)

    assert late.status_code == 409
    assert await _one(admin_client, select(StudentIntervention)) == []
    assert await _one(admin_client, select(AdminAuditLog)) == []


async def test_an_ending_the_student_made_first_is_not_recorded_as_the_operators(admin_client, monkeypatch):
    me, other = await _students(admin_client, "B11000001", "B11000002")
    pairing = await _pair(admin_client, me, other)
    shown = await _preview(admin_client, me, {"action": "end_pen_pal", "pairing_id": str(pairing)})

    async def already_ended(session, pairing_id) -> bool:
        return False

    monkeypatch.setattr(pairings, "end", already_ended)

    late = await _take(admin_client, me, shown)

    assert late.status_code == 409
    assert await _one(admin_client, select(StudentIntervention)) == []
    assert await _one(admin_client, select(AdminAuditLog)) == []


async def test_a_repeated_run_answers_with_the_first(admin_client):
    me, other = await _students(admin_client, "B11000001", "B11000002")
    pairing = await _pair(admin_client, me, other)
    shown, ran = await _run(admin_client, me, {"action": "end_pen_pal", "pairing_id": str(pairing)})

    again = await _take(admin_client, me, shown)

    assert again.status_code == 200
    assert again.json()["entry"]["id"] == ran.json()["entry"]["id"]
    assert len(await _one(admin_client, select(AdminAuditLog))) == 1
