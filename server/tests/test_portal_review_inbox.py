"""The review inbox (`portal/app/routes/review_inbox.py`): the announcements
waiting, approving an announcement's items together, the choices an item
waits on, and the decisions and change history each write appends. Every
announcement here is invented."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes.course_announcements import (  # noqa: E402
    approve_item,
    get_announcement,
    pending_count,
    reject_item,
)
from portal.app.routes.course_changes import (  # noqa: E402
    create_change,
    delete_change,
    update_change,
)
from portal.app.routes.review_inbox import (  # noqa: E402
    approve_announcement,
    inbox,
    resolve,
)
from server.academic_calendar.models import SemesterTerm  # noqa: E402
from server.tests.test_portal_course_announcements import (  # noqa: E402, F401
    COURSE,
    POSTED,
    THU,
    TUE,
    _announcement,
    _applied_change,
    _audit,
    _body,
    _change,
    _extraction,
    _item,
    _item_row,
    _request,
    pool,
    term,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

LEAD = "lead@example.com"


async def _decisions(pool, item_id: int) -> list[tuple]:
    rows = await pool.fetch(
        "SELECT decided_by, action, payload, reason_code, note"
        " FROM course_announcement_item_decisions WHERE item_id = $1 ORDER BY id",
        item_id,
    )
    return [
        (r["decided_by"], r["action"], r["payload"] and json.loads(r["payload"]),
         r["reason_code"], r["note"])
        for r in rows
    ]


async def _version(pool, item_id: int) -> int | None:
    return await pool.fetchval(
        "SELECT version FROM course_announcement_items WHERE id = $1", item_id
    )


async def _versions(pool, *item_ids: int) -> dict[str, int]:
    return {str(i): await _version(pool, i) or 1 for i in item_ids}


async def _until_waiting(conn, wait: str) -> None:
    """Until another connection waits on the lock `wait` describes."""
    async with asyncio.timeout(10):
        while True:
            await conn.execute("SELECT pg_stat_clear_snapshot()")
            if await conn.fetchval(
                f"SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND {wait}"
            ):
                return
            await asyncio.sleep(0.01)


def _detail_item(body: dict, item_id: int) -> dict:
    return next(i for i in body["items"] if i["id"] == item_id)


# --- The inbox ---------------------------------------------------------------


async def test_the_inbox_counts_what_each_announcement_waits_on(term, pool, db_session):
    room = await _applied_change(db_session, "room", room="IB-201")
    gone = await _applied_change(db_session, day=THU)
    older = await _announcement(db_session, "101-901")
    extraction = await _extraction(db_session, older)
    await _item(db_session, extraction)
    await _item(db_session, extraction, action="remove", change_id=gone)
    await _item(db_session, extraction, _change(day=THU), checks={"class_day": {"ok": False}})
    choice = await _item(
        db_session, extraction, _change("room", room="IB-305"), action="replace", change_id=room
    )
    choice.reextracted_payload = choice.payload
    await _item(db_session, extraction, state="rejected")
    await _item(
        db_session, extraction, {"kind": "midterm"}, action=None, kind="exam", state="info",
        course_no=None,
    )
    newer = await _announcement(db_session, "102-902", posted=POSTED + timedelta(hours=1))
    await _item(db_session, await _extraction(db_session, newer))
    decided = await _announcement(db_session, "103-903")
    await _item(db_session, await _extraction(db_session, decided), state="approved")
    await db_session.commit()

    body = _body(await inbox("1151", _request(path="/api/i"), pool=pool))

    assert body["auto_apply"] is False
    assert [
        (a["id"], a["pending"], a["removals"], a["held"], a["choices"])
        for a in body["announcements"]
    ] == [("102-902", 1, 0, 0, 0), ("101-901", 4, 1, 1, 1)]
    assert body["announcements"][1]["course_codes"] == [COURSE]
    assert (await inbox("1150", _request(), pool=pool)).status_code == 404
    assert await _audit(pool) == [("user.list", {"route": "/api/i", "count": 2})]


async def test_the_inbox_lists_another_terms_pending_items_too(term, pool, db_session):
    db_session.add(SemesterTerm(code="1152", start_date=date(2027, 2, 22), end_date=date(2027, 6, 25)))
    announcement = await _announcement(db_session)
    announcement.term_code = "1152"
    await _item(db_session, await _extraction(db_session, announcement))
    await db_session.commit()

    body = _body(await inbox("1151", _request(), pool=pool))

    assert [a["id"] for a in body["announcements"]] == [announcement.id]
    assert _body(await pending_count(pool=pool)) == {"pending": 1}


# --- Approving and rejecting -------------------------------------------------


async def test_approving_or_rejecting_one_item_appends_its_decision(term, pool, db_session):
    announcement = await _announcement(db_session)
    extraction = await _extraction(db_session, announcement)
    add = await _item(db_session, extraction)
    other = await _item(db_session, extraction, _change(day=THU))
    await db_session.commit()

    await approve_item(add.id, _request(), pool=pool)
    await reject_item(
        other.id, _request(LEAD), pool=pool,
        body={"reason_code": "duplicate", "note": "Same as 102", "handled_manually": False},
    )

    ((by, action, values, code, note),) = await _decisions(pool, add.id)
    assert (by, action, code, note) == ("ops@example.com", "approved", None, None)
    assert (values["kind"], values["start_date"]) == ("cancelled", TUE)
    assert await _decisions(pool, other.id) == [(LEAD, "rejected", None, "duplicate", "Same as 102")]
    detail = _body(await get_announcement(announcement.id, _request(), pool=pool))
    assert _detail_item(detail, other.id)["rejection"] == {
        "reason_code": "duplicate", "note": "Same as 102", "handled_manually": False,
    }
    assert [d["action"] for d in _detail_item(detail, add.id)["history"]] == ["approved"]


async def test_approving_an_announcement_approves_every_item_shown(term, pool, db_session):
    gone = await _applied_change(db_session, "room", day=THU, room="IB-201")
    announcement = await _announcement(db_session)
    extraction = await _extraction(db_session, announcement)
    add = await _item(db_session, extraction)
    remove = await _item(db_session, extraction, action="remove", change_id=gone)
    await db_session.commit()

    response = await approve_announcement(
        announcement.id, _request(), pool=pool,
        body={"item_ids": [add.id, remove.id], "versions": await _versions(pool, add.id, remove.id)},
    )

    assert _body(response) == {"approved": 2}
    assert [(await _item_row(pool, i))["state"] for i in (add.id, remove.id)] == ["approved"] * 2
    assert await pool.fetchval("SELECT count(*) FROM course_changes WHERE id = $1", gone) == 0
    assert [d[1] for d in await _decisions(pool, add.id)] == ["approved_batch"]
    assert (await _decisions(pool, remove.id))[0][1:3] == ("approved_batch", remove.payload)
    assert [a for a, _ in await _audit(pool)] == ["course_change.create", "course_change.delete"]


@pytest.mark.parametrize(
    ("refusal", "status", "detail"),
    [
        ("version", 409, "the item changed since it was shown"),
        ("hard_check", 409, "the item fails a hard check"),
        ("choice", 409, "the item waits on a choice"),
        ("clash", 409, None),
        ("other_announcement", 404, "item not found"),
        ("missing", 404, "item not found"),
    ],
)
async def test_a_batch_with_one_refused_item_approves_nothing(
    term, pool, db_session, refusal, status, detail
):
    await _applied_change(db_session, "room", day=THU, room="IB-201")
    announcement = await _announcement(db_session)
    extraction = await _extraction(db_session, announcement)
    first = await _item(db_session, extraction)
    payload = _change("room", day=THU, room="IB-302") if refusal == "clash" else _change(day=THU)
    checks = {"term": {"ok": False}} if refusal == "hard_check" else None
    last = await _item(db_session, extraction, payload, checks=checks)
    if refusal == "choice":
        last.deleted_change_id = 99
    other = await _announcement(db_session, "102-902")
    elsewhere = await _item(db_session, await _extraction(db_session, other), _change(day=THU))
    await db_session.commit()
    last_id = {"other_announcement": elsewhere.id, "missing": 2**40}.get(refusal, last.id)
    versions = await _versions(pool, first.id, last_id)
    if refusal == "version":
        await pool.execute(
            "UPDATE course_announcement_items SET checks = '{}' WHERE id = $1", last.id
        )

    response = await approve_announcement(
        announcement.id, _request(), pool=pool,
        body={"item_ids": [first.id, last_id], "versions": versions},
    )

    assert (response.status_code, _body(response)["item_id"]) == (status, last_id)
    if detail:
        assert _body(response)["detail"] == detail
    assert (await _item_row(pool, first.id))["state"] == "pending"
    assert await pool.fetchval("SELECT count(*) FROM course_changes") == 1
    assert await pool.fetchval("SELECT count(*) FROM course_announcement_item_decisions") == 0
    assert await _audit(pool) == []


async def test_a_batch_reads_each_version_under_its_lock(term, pool, db_session):
    """A write holding the item when the batch reads it: the batch waits for
    it and sees the version it left."""
    announcement = await _announcement(db_session)
    item = await _item(db_session, await _extraction(db_session, announcement))
    await db_session.commit()
    versions = await _versions(pool, item.id)

    async with pool.acquire() as holder:
        writing = holder.transaction()
        await writing.start()
        await holder.execute(
            "UPDATE course_announcement_items SET checks = '{}' WHERE id = $1", item.id
        )
        batch = asyncio.create_task(approve_announcement(
            announcement.id, _request(), pool=pool,
            body={"item_ids": [item.id], "versions": versions},
        ))
        await _until_waiting(holder, "wait_event_type = 'Lock'")
        await writing.commit()
    response = await batch

    assert (response.status_code, _body(response)["detail"]) == (
        409, "the item changed since it was shown",
    )
    assert (await _item_row(pool, item.id))["state"] == "pending"


@pytest.mark.parametrize("way", ["alone", "batch", "form"])
async def test_an_approval_refuses_once_another_announcement_was_read_meanwhile(
    term, pool, db_session, way
):
    """The extractor holds the course's lock while it stores a later
    announcement, and leaves the item the approval holds with its old check."""
    announcement = await _announcement(db_session)
    item = await _item(db_session, await _extraction(db_session, announcement))
    later = await _announcement(db_session, "102-902", posted=POSTED + timedelta(hours=1))
    running = await _extraction(db_session, later, status="running")
    await db_session.commit()
    versions = await _versions(pool, item.id)
    read_again = (409, "another announcement of the course was just read; look at the item again")

    def approval():
        if way == "alone":
            return approve_item(item.id, _request(), pool=pool)
        if way == "batch":
            return approve_announcement(
                announcement.id, _request(), pool=pool,
                body={"item_ids": [item.id], "versions": versions},
            )
        body = {
            "course_no": COURSE, "kind": "cancelled", "mode": "day", "day": TUE, "item_id": item.id,
        }
        return create_change("1151", _request(), pool=pool, body=body)

    async with pool.acquire() as extractor:
        storing = extractor.transaction()
        await storing.start()
        await extractor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('course_changes|1151|' || $1, 0))", COURSE
        )
        approving = asyncio.create_task(approval())
        await _until_waiting(extractor, "wait_event = 'advisory'")
        await extractor.execute(
            "UPDATE course_announcement_extractions SET status = 'done', raw_output = '{}'"
            " WHERE id = $1", running.id,
        )
        await storing.commit()
    refused = await approving

    assert (refused.status_code, _body(refused)["detail"]) == read_again
    assert (await _item_row(pool, item.id))["state"] == "pending"

    async with pool.acquire() as extractor, extractor.transaction():
        await extractor.execute(
            "SELECT pg_advisory_xact_lock_shared("
            "hashtextextended('course_announcement_item|' || $1::bigint, 0))", item.id
        )
        refused = await approval()
    assert (refused.status_code, _body(refused)["detail"]) == read_again
    assert (await approval()).status_code == 200


async def test_a_batch_locks_its_courses_in_order_before_the_first_write(
    term, pool, db_session,
):
    """Its first item's course held by another write: the batch already holds
    the course that sorts before it, as every other writer takes them."""
    later = "CS9001301"
    announcement = await _announcement(db_session)
    extraction = await _extraction(db_session, announcement)
    first = await _item(db_session, extraction, course_no=later)
    second = await _item(db_session, extraction)
    await db_session.commit()
    versions = await _versions(pool, first.id, second.id)
    lock = "SELECT {}(hashtextextended('course_changes|1151|' || $1, 0))"

    async with pool.acquire() as holder:
        writing = holder.transaction()
        await writing.start()
        await holder.execute(lock.format("pg_advisory_xact_lock"), later)
        batch = asyncio.create_task(approve_announcement(
            announcement.id, _request(), pool=pool,
            body={"item_ids": [first.id, second.id], "versions": versions},
        ))
        await _until_waiting(holder, "wait_event = 'advisory'")
        took_earlier = await holder.fetchval(lock.format("pg_try_advisory_xact_lock"), COURSE)
        await writing.rollback()
    await batch

    assert took_earlier is False


async def test_a_batch_refuses_a_removal_whose_change_was_edited_since_shown(
    term, pool, db_session,
):
    gone = await _applied_change(db_session, "room", day=THU, room="IB-201")
    announcement = await _announcement(db_session)
    remove = await _item(
        db_session, await _extraction(db_session, announcement), action="remove", change_id=gone
    )
    await db_session.commit()
    versions = await _versions(pool, remove.id)
    edited = await update_change(
        gone, _request(LEAD), pool=pool,
        body={"kind": "room", "mode": "day", "day": TUE, "room": "IB-202"},
    )
    assert edited.status_code == 200, _body(edited)

    response = await approve_announcement(
        announcement.id, _request(), pool=pool,
        body={"item_ids": [remove.id], "versions": versions},
    )

    assert (response.status_code, _body(response)["detail"]) == (
        409, "the item changed since it was shown",
    )
    assert await pool.fetchval("SELECT room FROM course_changes WHERE id = $1", gone) == "IB-202"
    payload = await pool.fetchval(
        "SELECT payload FROM course_announcement_items WHERE id = $1", remove.id
    )
    assert json.loads(payload)["room"] == "IB-202"


async def test_a_batch_refuses_a_removal_whose_change_an_approval_rewrote_since_shown(
    term, pool, db_session,
):
    gone = await _applied_change(db_session, "room", day=THU, room="IB-201")
    removing = await _announcement(db_session)
    remove = await _item(
        db_session, await _extraction(db_session, removing), action="remove", change_id=gone
    )
    replacing = await _announcement(db_session, "101-902")
    replace = await _item(
        db_session, await _extraction(db_session, replacing),
        _change("room", day=THU, room="IB-202"), action="replace", change_id=gone,
    )
    await db_session.commit()
    versions = await _versions(pool, remove.id)
    approved = await approve_item(replace.id, _request(LEAD), pool=pool)
    assert approved.status_code == 200, _body(approved)

    response = await approve_announcement(
        removing.id, _request(), pool=pool,
        body={"item_ids": [remove.id], "versions": versions},
    )

    assert (response.status_code, _body(response)["detail"]) == (
        409, "the item changed since it was shown",
    )
    assert await pool.fetchval("SELECT room FROM course_changes WHERE id = $1", gone) == "IB-202"


async def test_an_approval_on_its_own_refuses_a_version_no_longer_shown(
    term, pool, db_session,
):
    gone = await _applied_change(db_session, "room", day=THU, room="IB-201")
    announcement = await _announcement(db_session)
    remove = await _item(
        db_session, await _extraction(db_session, announcement), action="remove", change_id=gone
    )
    await db_session.commit()
    shown = await _version(pool, remove.id) or 1
    edited = await update_change(
        gone, _request(LEAD), pool=pool,
        body={"kind": "room", "mode": "day", "day": TUE, "room": "IB-202"},
    )
    assert edited.status_code == 200, _body(edited)

    stale = await approve_item(remove.id, _request(), pool=pool, body={"version": shown})
    malformed = await approve_item(remove.id, _request(), pool=pool, body={"version": "1"})

    assert (stale.status_code, _body(stale)["detail"]) == (
        409, "the item changed since it was shown",
    )
    assert malformed.status_code == 422
    assert await pool.fetchval("SELECT room FROM course_changes WHERE id = $1", gone) == "IB-202"
    current = await approve_item(
        remove.id, _request(), pool=pool, body={"version": await _version(pool, remove.id)},
    )
    assert current.status_code == 200, _body(current)
    assert await pool.fetchval("SELECT count(*) FROM course_changes WHERE id = $1", gone) == 0


async def test_a_batch_names_each_item_once_with_its_version(term, pool, db_session):
    announcement = await _announcement(db_session)
    item = await _item(db_session, await _extraction(db_session, announcement))
    await db_session.commit()
    key = str(item.id)

    bodies = [
        {}, {"item_ids": [], "versions": {}}, {"item_ids": [item.id]},
        {"item_ids": [item.id, item.id], "versions": {key: 1}},
        {"item_ids": [item.id], "versions": {}}, {"item_ids": [item.id], "versions": {key: True}},
        {"item_ids": [str(item.id)], "versions": {key: 1}},
        {"item_ids": list(range(1, 102)), "versions": {str(i): 1 for i in range(1, 102)}},
    ]
    for body in bodies:
        response = await approve_announcement(announcement.id, _request(), pool=pool, body=body)
        assert response.status_code == 422, body
    assert (await _item_row(pool, item.id))["state"] == "pending"


async def test_an_item_that_waits_on_a_choice_is_not_approved_alone(term, pool, db_session):
    announcement = await _announcement(db_session)
    item = await _item(db_session, await _extraction(db_session, announcement))
    item.deleted_change_id = 99
    await db_session.commit()

    response = await approve_item(item.id, _request(), pool=pool)

    assert (response.status_code, _body(response)["detail"]) == (409, "the item waits on a choice")
    assert await pool.fetchval("SELECT count(*) FROM course_changes") == 0


async def test_saving_a_replace_that_waits_on_a_choice_from_its_form_is_refused(
    term, pool, db_session,
):
    _, change_id, _, replace_id = await _edited_by_hand(pool, db_session)

    response = await update_change(
        change_id, _request(), pool=pool,
        body={"kind": "room", "mode": "day", "day": TUE, "room": "IB-303", "item_id": replace_id},
    )

    assert (response.status_code, _body(response)["detail"]) == (409, "the item waits on a choice")
    assert await pool.fetchval("SELECT room FROM course_changes WHERE id = $1", change_id) == (
        "IB-305"
    )
    assert (await _item_row(pool, replace_id))["state"] == "pending"


async def test_saving_an_add_that_waits_on_a_choice_from_its_form_is_refused(
    term, pool, db_session,
):
    _, _, add_id = await _deleted_by_hand(pool, db_session)

    response = await create_change(
        "1151", _request(), pool=pool,
        body={"course_no": COURSE, "kind": "cancelled", "mode": "day", "day": TUE,
              "item_id": add_id},
    )

    assert (response.status_code, _body(response)["detail"]) == (409, "the item waits on a choice")
    assert await pool.fetchval("SELECT count(*) FROM course_changes") == 0


async def test_an_items_version_rises_with_what_a_reviewer_sees(term, pool, db_session):
    announcement = await _announcement(db_session)
    item = await _item(db_session, await _extraction(db_session, announcement))
    await db_session.commit()
    seen = [await _version(pool, item.id)]

    for change in ("checks = '{}'", "evidence = 'x', updated_at = now()", "state = 'superseded'"):
        await pool.execute(
            f"UPDATE course_announcement_items SET {change} WHERE id = $1", item.id
        )
        seen.append(await _version(pool, item.id))

    assert seen == [1, 2, 2, 3]


# --- Choices ------------------------------------------------------------------


async def _edited_by_hand(pool, db_session) -> tuple[str, int, int, int]:
    """An announcement whose room change an operator approved and LEAD then
    edited by hand, and a later extraction's replace item stating another
    room, waiting on LEAD's choice. Returns the announcement, the change, the
    approved item and the replace item."""
    announcement = await _announcement(db_session)
    approved = await _item(
        db_session, await _extraction(db_session, announcement, model="m1"),
        _change("room", room="IB-302"),
    )
    await db_session.commit()
    change_id = _body(await approve_item(approved.id, _request(), pool=pool))["change_id"]
    edited = await update_change(
        change_id, _request(LEAD), pool=pool,
        body={"kind": "room", "mode": "day", "day": TUE, "room": "IB-305"},
    )
    assert edited.status_code == 200, _body(edited)
    reextracted = _change("room", room="IB-303")
    replace = await _item(
        db_session, await _extraction(db_session, announcement, model="m2"), reextracted,
        action="replace", change_id=change_id,
    )
    replace.reextracted_payload = reextracted
    replace.edited_by = LEAD
    await db_session.commit()
    return announcement.id, change_id, approved.id, replace.id


async def test_an_edit_by_hand_keeps_its_history_and_the_choice_it_leaves(
    term, pool, db_session
):
    announcement_id, change_id, approved, replace = await _edited_by_hand(pool, db_session)

    detail = _body(await get_announcement(announcement_id, _request(), pool=pool))

    item = _detail_item(detail, replace)
    assert (item["edited_by"], item["reextracted"]["room"]) == (LEAD, "IB-303")
    assert [(d["by"], d["action"]) for d in item["history"]] == [
        ("ops@example.com", "approved"), (LEAD, "edited"),
    ]
    assert item["history"][1]["values"]["room"] == "IB-305"
    assert (await _item_row(pool, approved))[:3] == ("edited", change_id, LEAD)
    before = await pool.fetch(
        "SELECT changed_by, action, before FROM course_change_history WHERE change_id = $1",
        change_id,
    )
    assert [(r["changed_by"], r["action"], json.loads(r["before"])["room"]) for r in before] == [
        (LEAD, "edited", "IB-302"),
    ]


@pytest.mark.parametrize(
    ("choice", "state", "room", "decision", "edited_by"),
    [
        ("keep_edited", "rejected", "IB-305", (LEAD, "kept_edited", "superseded",
                                               f"Kept {LEAD}'s edit"), LEAD),
        ("take_reextracted", "approved", "IB-303", (LEAD, "took_reextracted", None, None), None),
    ],
)
async def test_choosing_on_an_edited_change(
    term, pool, db_session, choice, state, room, decision, edited_by
):
    _, change_id, approved, replace = await _edited_by_hand(pool, db_session)

    response = await resolve(replace, _request(LEAD), pool=pool, body={"choice": choice})
    again = await resolve(replace, _request(LEAD), pool=pool, body={"choice": choice})

    assert _body(response) == {"id": replace, "choice": choice}
    assert again.status_code == 409
    assert (await _item_row(pool, replace))["state"] == state
    assert await pool.fetchval("SELECT room FROM course_changes WHERE id = $1", change_id) == room
    by, action, _, code, note = (await _decisions(pool, replace))[-1]
    assert (by, action, code, note) == decision
    # Once the change holds the item's values, a later re-extraction meets no hand edit.
    assert await pool.fetchval(
        "SELECT edited_by FROM course_announcement_items WHERE id = $1", approved
    ) == edited_by


async def test_a_hand_edit_puts_a_waiting_replace_to_the_choice(term, pool, db_session):
    announcement = await _announcement(db_session)
    approved = await _item(
        db_session, await _extraction(db_session, announcement, model="m1"),
        _change("room", room="IB-302"),
    )
    await db_session.commit()
    change_id = _body(await approve_item(approved.id, _request(), pool=pool))["change_id"]
    replace = await _item(
        db_session, await _extraction(db_session, announcement, model="m2"),
        _change("room", room="IB-303"), action="replace", change_id=change_id,
    )
    await db_session.commit()
    shown = await _version(pool, replace.id)

    edited = await update_change(
        change_id, _request(LEAD), pool=pool,
        body={"kind": "room", "mode": "day", "day": TUE, "room": "IB-305"},
    )
    refused = await approve_item(replace.id, _request(), pool=pool)

    assert edited.status_code == 200, _body(edited)
    assert (refused.status_code, _body(refused)["detail"]) == (409, "the item waits on a choice")
    row = await pool.fetchrow(
        "SELECT edited_by, reextracted_payload, payload, version FROM course_announcement_items"
        " WHERE id = $1",
        replace.id,
    )
    assert row["edited_by"] == LEAD
    assert json.loads(row["reextracted_payload"]) == json.loads(row["payload"])
    assert row["version"] > shown
    assert _body(await inbox("1151", _request(), pool=pool))["announcements"][0]["choices"] == 1
    assert await pool.fetchval("SELECT room FROM course_changes WHERE id = $1", change_id) == "IB-305"


async def _deleted_by_hand(pool, db_session) -> tuple[str, int, int]:
    """An announcement whose cancellation an operator approved and LEAD then
    deleted by hand, and a later extraction's add item stating it again.
    Returns the announcement, the deleted change and the add item."""
    announcement = await _announcement(db_session)
    approved = await _item(db_session, await _extraction(db_session, announcement, model="m1"))
    await db_session.commit()
    change_id = _body(await approve_item(approved.id, _request(), pool=pool))["change_id"]
    assert (await delete_change(change_id, _request(LEAD), pool=pool)).status_code == 200
    add = await _item(db_session, await _extraction(db_session, announcement, model="m2"))
    add.deleted_change_id = change_id
    await db_session.commit()
    assert (await _item_row(pool, approved.id))[:3] == ("removed", None, LEAD)
    return announcement.id, change_id, add.id


async def test_a_delete_by_hand_keeps_its_history_and_who_deleted_it(term, pool, db_session):
    announcement_id, change_id, add = await _deleted_by_hand(pool, db_session)

    detail = _body(await get_announcement(announcement_id, _request(), pool=pool))

    item = _detail_item(detail, add)
    assert item["deleted_before"]["by"] == LEAD
    assert [(d["by"], d["action"]) for d in item["history"]] == [
        ("ops@example.com", "approved"), (LEAD, "deleted"),
    ]
    before = await pool.fetchrow(
        "SELECT changed_by, action, before FROM course_change_history WHERE change_id = $1",
        change_id,
    )
    assert (before["changed_by"], before["action"]) == (LEAD, "deleted")
    assert json.loads(before["before"])["start_date"] == TUE


@pytest.mark.parametrize(
    ("choice", "state", "changes", "decision"),
    [
        ("keep_deleted", "rejected", 0, (LEAD, "kept_deleted", "superseded", "Kept deleted")),
        ("recreate", "approved", 1, (LEAD, "recreated", None, None)),
    ],
)
async def test_choosing_on_a_deleted_change(term, pool, db_session, choice, state, changes, decision):
    announcement_id, _, add = await _deleted_by_hand(pool, db_session)

    wrong = await resolve(add, _request(LEAD), pool=pool, body={"choice": "keep_edited"})
    response = await resolve(add, _request(LEAD), pool=pool, body={"choice": choice})

    assert wrong.status_code == 409
    assert _body(response) == {"id": add, "choice": choice}
    assert (await _item_row(pool, add))["state"] == state
    assert await pool.fetchval("SELECT count(*) FROM course_changes") == changes
    by, action, _, code, note = (await _decisions(pool, add))[-1]
    assert (by, action, code, note) == decision
    detail = _body(await get_announcement(announcement_id, _request(), pool=pool))
    assert [d["action"] for d in _detail_item(detail, add)["history"]] == [
        "approved", "deleted", decision[1],
    ]


async def test_resolve_takes_a_known_choice_of_a_known_item(term, pool, db_session):
    announcement = await _announcement(db_session)
    item = await _item(db_session, await _extraction(db_session, announcement))
    await db_session.commit()

    responses = [
        await resolve(item.id, _request(), pool=pool, body={"choice": "approve"}),
        await resolve(2**40, _request(), pool=pool, body={"choice": "recreate"}),
        await resolve(2**63, _request(), pool=pool, body={"choice": "recreate"}),
        await resolve(item.id, _request(), pool=pool, body={"choice": "recreate"}),
    ]

    assert [r.status_code for r in responses] == [422, 404, 404, 409]
    assert (await _item_row(pool, item.id))["state"] == "pending"


async def test_the_detail_lists_changes_added_by_hand_from_the_announcement(
    term, pool, db_session
):
    announcement = await _announcement(db_session)
    item = await _item(db_session, await _extraction(db_session, announcement))
    await db_session.commit()
    await approve_item(item.id, _request(), pool=pool)
    by_hand = await _applied_change(
        db_session, "room", day=THU, room="IB-401", source_announcement_id=announcement.id
    )
    await db_session.commit()

    detail = _body(await get_announcement(announcement.id, _request(), pool=pool))

    assert [c["id"] for c in detail["added"]] == [by_hand]


async def test_another_announcements_removal_leaves_a_change_added_by_hand_listed(
    term, pool, db_session
):
    announcement = await _announcement(db_session)
    await _extraction(db_session, announcement)
    by_hand = await _applied_change(
        db_session, "room", day=THU, room="IB-401", source_announcement_id=announcement.id
    )
    other = await _announcement(db_session, "101-902")
    await _item(
        db_session, await _extraction(db_session, other), action="remove", change_id=by_hand
    )
    await db_session.commit()

    detail = _body(await get_announcement(announcement.id, _request(), pool=pool))

    assert [c["id"] for c in detail["added"]] == [by_hand]


async def test_a_change_added_by_hand_stays_listed_after_its_edit_is_kept(
    term, pool, db_session
):
    """Keep edit rejects the re-extraction's replace item, which still names
    the change and has no controls; the change stays under the added ones."""
    announcement = await _announcement(db_session)
    extraction = await _extraction(db_session, announcement)
    by_hand = await _applied_change(
        db_session, "room", day=THU, room="IB-401", source_announcement_id=announcement.id
    )
    stated = _change("room", day=THU, room="IB-402")
    replace = await _item(db_session, extraction, stated, action="replace", change_id=by_hand)
    replace.reextracted_payload = stated
    replace.edited_by = LEAD
    await db_session.commit()

    response = await resolve(replace.id, _request(LEAD), pool=pool, body={"choice": "keep_edited"})
    assert response.status_code == 200, _body(response)
    detail = _body(await get_announcement(announcement.id, _request(), pool=pool))

    assert [c["id"] for c in detail["added"]] == [by_hand]
