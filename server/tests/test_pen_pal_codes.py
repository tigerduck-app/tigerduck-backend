"""Pairing codes on `/v4/pen-pals/codes`: one code, one request, and what the
two students read of it."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.routing import iter_route_contexts
from sqlalchemy import func, select, text, update

from server.auth.models import User, UserDevice
from server.db import build_session_factory
from server.pen_pals import codes
from server.pen_pals.codes import prune_pen_pal_codes
from server.pen_pals.models import PenPalCode, PenPalPairing
from server.pen_pals.pairings import MAX_PEN_PALS
from server.tests.test_api_v4 import bearer, login

pytestmark = pytest.mark.asyncio(loop_scope="session")

CODES = "/v4/pen-pals/codes"
LOOK = f"{CODES}/look"
ASK = f"{CODES}/ask"
WITHDRAW = f"{CODES}/withdraw"
INVITER = f"{CODES}/inviter"
SHARE_PAGE = "https://share.tigerduck.app"
UNKNOWN = "0" * 26


def db(client):
    return build_session_factory(client.app.state.engine)()


async def student(client, student_id: str, device: str = "phone") -> dict:
    """A signed-in student: the headers of their session, with their ids."""
    session = await login(client, student_id=student_id, device=device)
    return {**bearer(session), "x-user": session["user"]["id"], "x-device": session["device_id"]}


async def three(client) -> tuple[dict, dict, dict]:
    return (
        await student(client, "B11234567"),
        await student(client, "B11234568"),
        await student(client, "B11234569"),
    )


async def issue(client, owner: dict) -> dict:
    response = await client.post(CODES, headers=owner)
    assert response.status_code == 201, response.text
    return response.json()


async def post(client, path: str, who: dict, code: str):
    return await client.post(path, headers=who, json={"code": code})


async def ask_and_read(client, requester: dict, code: str) -> None:
    """Asks, then reads the outcome once, from which the owner is shown the request."""
    assert (await post(client, ASK, requester, code)).json()["status"] == "asked"
    assert (await post(client, LOOK, requester, code)).json()["status"] == "asked"


async def accept(client, owner: dict, code: dict):
    return await client.post(f"{CODES}/{code['id']}/accept", headers=owner)


async def read(client, owner: dict, code: dict) -> dict:
    return (await client.get(f"{CODES}/{code['id']}", headers=owner)).json()


async def pair(client, owner: dict, requester: dict) -> str:
    code = await issue(client, owner)
    await ask_and_read(client, requester, code["code"])
    answer = await accept(client, owner, code)
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


async def age(client, **columns: timedelta) -> None:
    """Moves the named time columns of every code into the past."""
    moved = ", ".join(f"{column} = {column} - CAST(:{column} AS interval)" for column in columns)
    async with db(client) as session:
        await session.execute(text(f"UPDATE pen_pal_codes SET {moved}"), columns)
        await session.commit()


async def set_device(client, who: dict, **switches: bool) -> None:
    async with db(client) as session:
        await session.execute(
            update(UserDevice).where(UserDevice.id == uuid.UUID(who["x-device"])).values(**switches)
        )
        await session.commit()


async def fill(client, who: dict, pen_pals: int = MAX_PEN_PALS) -> None:
    """Gives the student that many pen pals."""
    me = uuid.UUID(who["x-user"])
    async with db(client) as session:
        for number in range(pen_pals):
            other = User(student_id=f"X{number:08d}")
            session.add(other)
            await session.flush()
            low, high = sorted((me, other.id))
            session.add(PenPalPairing(low_user_id=low, high_user_id=high))
        await session.commit()


async def befriend(client, one: dict, other: dict) -> None:
    """Pairs the two without a code."""
    low, high = sorted((uuid.UUID(one["x-user"]), uuid.UUID(other["x-user"])))
    async with db(client) as session:
        session.add(PenPalPairing(low_user_id=low, high_user_id=high))
        await session.commit()


async def pairings(client) -> int:
    async with db(client) as session:
        return await session.scalar(select(func.count()).select_from(PenPalPairing))


async def test_a_code_is_issued_with_a_link_and_an_id_that_is_not_the_code(client) -> None:
    a, _, _ = await three(client)

    code = await issue(client, a)

    assert len(code["code"]) == 26 and set(code["code"]) <= set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")
    assert code["link"] == f"HTTPS://SHARE.TIGERDUCK.APP/PENPAL/{code['code']}"
    assert code["id"] != code["code"]
    async with db(client) as session:
        row = (await session.execute(select(PenPalCode))).scalar_one()
    assert row.code_hash == hashlib.sha256(code["code"].encode()).hexdigest()
    assert row.expires_at - row.created_at < timedelta(minutes=10, seconds=5)
    assert row.expires_at - row.created_at > timedelta(minutes=9, seconds=55)


async def test_no_route_takes_a_code_or_a_student_id_in_its_address(client) -> None:
    parameters = {
        part
        for context in iter_route_contexts(client.app.routes)
        if context.path and context.path.startswith("/v4/pen-pals")
        for part in context.path.split("/")
        if part.startswith("{")
    }
    assert parameters == {"{code_id}", "{pairing_id}", "{request_id}"}


async def test_a_second_code_ends_the_first(client) -> None:
    a, b, _ = await three(client)
    first = await issue(client, a)

    second = await issue(client, a)

    assert (await post(client, LOOK, b, first["code"])).json()["error"] == "code_not_found"
    assert (await post(client, LOOK, b, second["code"])).json()["status"] == "waiting"


async def test_a_code_is_read_without_using_it(client) -> None:
    a, b, _ = await three(client)
    async with db(client) as session:
        await session.execute(update(User).where(User.student_id == "B11234567").values(display_name="王小明"))
        await session.commit()
    code = await issue(client, a)

    seen = (await post(client, LOOK, b, code["code"])).json()

    assert seen["student"] == {"student_id": "B11234567", "name": "王小明", "moodle_user_id": None}
    assert seen["expires_at"] == code["expires_at"]
    assert await pairings(client) == 0
    assert (await read(client, a, code))["status"] == "waiting"


async def test_both_agree_and_each_lists_the_other(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    assert (await read(client, a, code))["student"]["student_id"] == "B11234568"

    pen_pal = (await accept(client, a, code)).json()

    assert pen_pal["student_id"] == "B11234568"
    assert (await post(client, LOOK, b, code["code"])).json()["pen_pal"]["student_id"] == "B11234567"
    mine = (await client.get("/v4/pen-pals", headers=a)).json()["pen_pals"]
    theirs = (await client.get("/v4/pen-pals", headers=b)).json()["pen_pals"]
    assert [p["student_id"] for p in mine] == ["B11234568"]
    assert [p["student_id"] for p in theirs] == ["B11234567"]
    assert mine[0]["id"] == theirs[0]["id"] == pen_pal["id"]


async def test_a_refusal_pairs_nobody_and_only_the_requester_reads_refused(client) -> None:
    a, b, c = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])

    refused = await client.delete(f"{CODES}/{code['id']}", headers=a)

    assert refused.status_code == 204
    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "refused"
    assert (await post(client, ASK, b, code["code"])).json()["status"] == "refused"
    assert (await post(client, LOOK, c, code["code"])).json()["error"] == "code_not_found"
    assert (await read(client, a, code))["status"] == "gone"
    assert (await accept(client, a, code)).json()["error"] == "request_gone"
    assert await pairings(client) == 0


async def test_a_request_is_shown_and_accepted_only_once_its_requester_read_it(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await post(client, ASK, b, code["code"])

    assert (await read(client, a, code))["status"] == "waiting"
    assert (await accept(client, a, code)).json()["error"] == "request_gone"

    await post(client, LOOK, b, code["code"])
    assert (await read(client, a, code))["status"] == "asked"
    assert (await accept(client, a, code)).status_code == 200


async def test_a_request_lapses_ten_seconds_after_its_last_read(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    await age(client, asked_at=timedelta(seconds=11), requester_read_at=timedelta(seconds=11))

    answer = await accept(client, a, code)

    assert (answer.status_code, answer.json()["error"]) == (409, "request_gone")
    assert (await read(client, a, code))["status"] == "gone"
    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "refused"
    assert await pairings(client) == 0


async def test_each_read_by_the_requester_keeps_the_request_standing(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    await age(client, asked_at=timedelta(seconds=30), requester_read_at=timedelta(seconds=8))

    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "asked"
    await age(client, requester_read_at=timedelta(seconds=8))

    assert (await accept(client, a, code)).status_code == 200


async def test_a_withdrawal_spends_the_code_and_the_owner_reads_gone(client) -> None:
    a, b, c = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])

    withdrawn = await post(client, WITHDRAW, b, code["code"])

    assert withdrawn.status_code == 204
    assert (await read(client, a, code))["status"] == "gone"
    assert (await accept(client, a, code)).json()["error"] == "request_gone"
    assert (await post(client, LOOK, c, code["code"])).json()["error"] == "code_not_found"


async def test_a_request_that_arrives_after_its_withdrawal_is_never_shown(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)

    assert (await post(client, WITHDRAW, b, code["code"])).status_code == 204
    await post(client, ASK, b, code["code"])

    assert (await read(client, a, code))["status"] == "waiting"
    await age(client, asked_at=timedelta(seconds=11))
    assert (await read(client, a, code))["status"] == "gone"


async def test_a_pairing_stands_when_the_code_is_taken_back_after_it(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    await accept(client, a, code)

    await client.delete(f"{CODES}/{code['id']}", headers=a)
    await issue(client, a)

    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "paired"
    assert (await read(client, a, code))["status"] == "paired"
    assert await pairings(client) == 1


async def test_a_withdrawal_that_lands_after_the_accept_ends_the_pairing(client) -> None:
    """The requester pressed Cancel as the owner pressed Accept: their app
    withdraws only while it shows the wait, so they never saw the pairing."""
    a, b, c = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    await accept(client, a, code)

    # Only the requester's: anyone else's changes nothing.
    await post(client, WITHDRAW, a, code["code"])
    await post(client, WITHDRAW, c, code["code"])
    assert await pairings(client) == 1

    for _ in range(2):
        assert (await post(client, WITHDRAW, b, code["code"])).status_code == 204
        assert await pairings(client) == 0

    seen = await read(client, a, code)
    assert (seen["status"], seen["pen_pal"]) == ("paired", None)
    for who in (a, b):
        assert (await client.get("/v4/pen-pals", headers=who)).json()["pen_pals"] == []


async def test_a_late_withdrawal_leaves_a_pairing_made_with_another_code(client) -> None:
    a, b, _ = await three(client)
    first = await issue(client, a)
    await ask_and_read(client, b, first["code"])
    pen_pal = (await accept(client, a, first)).json()
    await client.delete(f"/v4/pen-pals/{pen_pal['id']}", headers=a)
    await pair(client, a, b)

    await post(client, WITHDRAW, b, first["code"])

    assert await pairings(client) == 1


async def test_course_sync_turned_off_while_waiting_refuses_the_accept(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    await set_device(client, b, sync_courses=False)

    answer = await accept(client, a, code)

    assert (answer.status_code, answer.json()["error"]) == (409, "pen_pal_unavailable")
    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "refused"
    assert (await read(client, a, code))["status"] == "gone"
    assert await pairings(client) == 0


@pytest.mark.parametrize(
    ("conditions", "refusal"),
    [
        (("paired", "owner_off", "requester_off", "owner_full"), "already_pen_pals"),
        (("owner_off", "requester_off", "owner_full"), "sync_off"),
        (("requester_off", "owner_full"), "pen_pal_unavailable"),
        (("owner_full",), "pen_pal_limit"),
        (("requester_full",), "pen_pal_limit"),
    ],
)
async def test_an_accept_names_the_first_refusal_in_the_promised_order(client, conditions, refusal) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    if "paired" in conditions:
        await befriend(client, a, b)
    if "owner_off" in conditions:
        await set_device(client, a, sync_courses=False)
    if "requester_off" in conditions:
        await set_device(client, b, cloud_sync_enabled=False)
    if "owner_full" in conditions:
        await fill(client, a)
    if "requester_full" in conditions:
        await fill(client, b)

    answer = await accept(client, a, code)

    assert (answer.status_code, answer.json()["error"]) == (409, refusal)
    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "refused"


async def test_a_second_code_refuses_the_request_standing_on_the_first(client) -> None:
    a, b, _ = await three(client)
    first = await issue(client, a)
    await ask_and_read(client, b, first["code"])

    await issue(client, a)

    assert (await post(client, LOOK, b, first["code"])).json()["status"] == "refused"
    assert (await read(client, a, first))["status"] == "gone"
    assert (await accept(client, a, first)).json()["error"] == "request_gone"


async def test_asking_for_code_after_code_leaves_one_row(client) -> None:
    a, _, _ = await three(client)

    for _ in range(3):
        last = await issue(client, a)

    async with db(client) as session:
        assert [str(i) for i in (await session.scalars(select(PenPalCode.id))).all()] == [last["id"]]


async def test_a_withdrawal_by_anyone_but_the_requester_changes_nothing(client) -> None:
    a, b, c = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])

    for who in (a, c):
        assert (await post(client, WITHDRAW, who, code["code"])).status_code == 204
    assert (await post(client, WITHDRAW, c, UNKNOWN)).status_code == 204

    assert (await read(client, a, code))["status"] == "asked"
    assert (await accept(client, a, code)).status_code == 200


async def test_a_pairing_that_ended_is_still_read_as_paired_without_a_pen_pal(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    pen_pal = (await accept(client, a, code)).json()

    await client.delete(f"/v4/pen-pals/{pen_pal['id']}", headers=a)

    seen = (await post(client, LOOK, b, code["code"])).json()
    assert (seen["status"], seen["pen_pal"]) == ("paired", None)
    mine = await read(client, a, code)
    assert (mine["status"], mine["pen_pal"]) == ("paired", None)


async def test_a_call_that_waited_for_the_code_reads_the_clock_after_the_wait(client) -> None:
    a, _, _ = await three(client)
    code = await issue(client, a)
    calls = (
        lambda session: codes._by_code(session, code["code"]),
        lambda session: codes._own(session, uuid.UUID(a["x-user"]), uuid.UUID(code["id"])),
    )

    for call in calls:
        async with db(client) as holder, db(client) as session:
            await holder.execute(text("SELECT 1 FROM pen_pal_codes FOR UPDATE"))
            waiting = asyncio.create_task(call(session))
            await asyncio.sleep(0.3)
            released = datetime.now(UTC)
            await holder.rollback()
            _, read = await waiting

        assert read >= released


async def test_crossed_requests_make_one_pairing(client) -> None:
    a, b, _ = await three(client)
    of_a, of_b = await issue(client, a), await issue(client, b)
    await ask_and_read(client, b, of_a["code"])
    await ask_and_read(client, a, of_b["code"])

    first, second = await accept(client, a, of_a), await accept(client, b, of_b)

    assert first.status_code == 200
    assert (second.status_code, second.json()["error"]) == (409, "already_pen_pals")
    assert await pairings(client) == 1


async def test_a_limit_reached_after_the_request_refuses_the_accept(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    await fill(client, a)

    answer = await accept(client, a, code)

    assert (answer.status_code, answer.json()["error"]) == (409, "pen_pal_limit")
    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "refused"


@pytest.mark.parametrize("how", ["unknown", "expired", "spent"])
async def test_a_code_that_cannot_be_used_is_not_found_whatever_the_reason(client, how) -> None:
    a, b, c = await three(client)
    code = await issue(client, a)
    if how == "expired":
        await age(client, expires_at=timedelta(minutes=11))
    if how == "spent":
        await ask_and_read(client, b, code["code"])
    tried = UNKNOWN if how == "unknown" else code["code"]

    looked, asked = await post(client, LOOK, c, tried), await post(client, ASK, c, tried)

    assert (looked.status_code, looked.json()["error"]) == (404, "code_not_found")
    assert (asked.status_code, asked.json()["error"]) == (404, "code_not_found")


async def test_ones_own_code_is_refused_and_stays_live(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)

    answer = await post(client, ASK, a, code["code"])

    assert (answer.status_code, answer.json()["error"]) == (409, "own_code")
    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "waiting"


async def test_asking_a_pen_pal_again_is_refused_and_the_code_stays_live(client) -> None:
    a, b, c = await three(client)
    await pair(client, a, b)
    code = await issue(client, a)

    answer = await post(client, ASK, b, code["code"])

    assert (answer.status_code, answer.json()["error"]) == (409, "already_pen_pals")
    assert (await post(client, LOOK, c, code["code"])).json()["status"] == "waiting"


async def test_asking_and_accepting_twice_answer_as_the_first_time(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])

    assert (await post(client, ASK, b, code["code"])).json()["status"] == "asked"
    first, second = await accept(client, a, code), await accept(client, a, code)
    assert first.json() == second.json()
    assert (await post(client, ASK, b, code["code"])).json()["status"] == "asked"
    assert await pairings(client) == 1


async def test_a_pairing_made_in_the_last_second_is_read_after_the_code_expired(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    await accept(client, a, code)
    await age(client, expires_at=timedelta(minutes=11))

    assert (await post(client, LOOK, b, code["code"])).json()["status"] == "paired"
    assert (await accept(client, a, code)).status_code == 200


async def test_a_code_answers_nobody_an_hour_after_it_was_issued(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await ask_and_read(client, b, code["code"])
    await age(client, created_at=timedelta(minutes=61), expires_at=timedelta(minutes=61))

    assert (await post(client, LOOK, b, code["code"])).status_code == 404
    assert (await client.get(f"{CODES}/{code['id']}", headers=a)).status_code == 404


async def test_two_students_asking_at_once_leave_one_request(client) -> None:
    a, b, c = await three(client)
    code = await issue(client, a)

    answers = await asyncio.gather(post(client, ASK, b, code["code"]), post(client, ASK, c, code["code"]))

    assert sorted(answer.status_code for answer in answers) == [200, 404]


async def test_the_share_page_reads_who_a_live_code_is_from_without_a_session(client) -> None:
    a, _, _ = await three(client)
    async with db(client) as session:
        await session.execute(update(User).where(User.student_id == "B11234567").values(display_name="王小明"))
        await session.commit()
    code = await issue(client, a)

    answer = await client.post(INVITER, json={"code": code["code"].lower()})

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"student": {"student_id": "B11234567", "name": "王小明"}}
    assert answer.headers["access-control-allow-origin"] == SHARE_PAGE
    assert answer.headers["cache-control"] == "no-store"
    assert (await read(client, a, code))["status"] == "waiting"


@pytest.mark.parametrize("how", ["unknown", "expired", "asked", "taken back"])
async def test_the_share_page_is_told_nothing_of_a_code_that_cannot_be_used(client, how) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    if how == "expired":
        await age(client, expires_at=timedelta(minutes=11))
    if how == "asked":
        await ask_and_read(client, b, code["code"])
    if how == "taken back":
        await client.delete(f"{CODES}/{code['id']}", headers=a)

    answer = await client.post(INVITER, json={"code": UNKNOWN if how == "unknown" else code["code"]})

    assert (answer.status_code, answer.json()["error"]) == (404, "code_not_found")
    assert answer.headers["access-control-allow-origin"] == SHARE_PAGE


async def test_a_browser_is_let_to_ask_from_the_share_page_only(client) -> None:
    asked = await client.options(
        INVITER,
        headers={
            "Origin": SHARE_PAGE,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    looked = await client.options(LOOK, headers={"Origin": SHARE_PAGE, "Access-Control-Request-Method": "POST"})

    assert asked.status_code == 204
    assert asked.headers["access-control-allow-origin"] == SHARE_PAGE
    assert asked.headers["access-control-allow-methods"] == "POST"
    assert asked.headers["access-control-allow-headers"] == "Content-Type"
    assert "access-control-allow-origin" not in looked.headers


async def test_reads_from_one_address_are_limited_and_leave_a_students_own_tries(client) -> None:
    _, b, _ = await three(client)

    answers = [await client.post(INVITER, json={"code": f"{n:026d}"}) for n in range(codes.PUBLIC_READS + 1)]

    assert [answer.status_code for answer in answers] == [404] * codes.PUBLIC_READS + [429]
    assert answers[-1].json()["error"] == "too_many_pen_pal_codes"
    assert answers[-1].headers["access-control-allow-origin"] == SHARE_PAGE
    assert (await post(client, LOOK, b, UNKNOWN)).status_code == 404


async def test_guessing_codes_is_limited_to_ten_a_minute(client) -> None:
    _, b, _ = await three(client)

    answers = [await post(client, LOOK if n % 2 else ASK, b, f"{n:026d}") for n in range(11)]

    assert [answer.status_code for answer in answers] == [404] * 10 + [429]
    assert answers[-1].json()["error"] == "too_many_pen_pal_codes"


async def test_a_minute_of_reads_by_both_sides_is_outside_the_limit(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)
    await post(client, ASK, b, code["code"])

    theirs = [await post(client, LOOK, b, code["code"]) for _ in range(30)]
    mine = [await client.get(f"{CODES}/{code['id']}", headers=a) for _ in range(30)]
    own = [await post(client, LOOK, a, code["code"]) for _ in range(12)]

    assert {answer.status_code for answer in theirs + mine} == {200}
    assert {answer.json()["error"] for answer in own} == {"own_code"}


async def test_pairing_needs_course_sync_on_both_sides(client) -> None:
    a, b, _ = await three(client)
    code = await issue(client, a)

    await set_device(client, b, cloud_sync_enabled=False)
    assert (await client.post(CODES, headers=b)).json()["error"] == "sync_off"
    assert (await post(client, ASK, b, code["code"])).json()["error"] == "sync_off"

    await set_device(client, b, cloud_sync_enabled=True)
    await set_device(client, a, sync_courses=False)
    answer = await post(client, ASK, b, code["code"])
    assert (answer.status_code, answer.json()["error"]) == (409, "pen_pal_unavailable")


async def test_one_of_two_devices_with_sync_on_is_enough(client) -> None:
    a, _, _ = await three(client)
    await student(client, "B11234567", device="tablet")
    await set_device(client, a, cloud_sync_enabled=False)

    assert (await client.post(CODES, headers=a)).status_code == 201


async def test_a_pen_pal_past_the_limit_is_refused_and_the_code_stays_live(client) -> None:
    a, b, c = await three(client)
    code = await issue(client, a)
    await fill(client, b)

    assert (await client.post(CODES, headers=b)).json()["error"] == "pen_pal_limit"
    answer = await post(client, ASK, b, code["code"])

    assert (answer.status_code, answer.json()["error"]) == (409, "pen_pal_limit")
    assert (await post(client, LOOK, c, code["code"])).json()["status"] == "waiting"


async def test_the_purge_deletes_codes_a_day_after_they_expired(client, test_settings) -> None:
    a, b, _ = await three(client)
    await issue(client, a)
    await age(client, expires_at=timedelta(days=1, minutes=11))
    kept = await issue(client, b)

    deleted = await prune_pen_pal_codes(build_session_factory(client.app.state.engine), test_settings)

    assert deleted == 1
    async with db(client) as session:
        assert [str(i) for i in (await session.scalars(select(PenPalCode.id))).all()] == [kept["id"]]
