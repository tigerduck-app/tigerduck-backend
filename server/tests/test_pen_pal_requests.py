"""Persistent links, requests by link and by student ID, blocks and reports on
`/v4/pen-pals`."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, update

from server.auth.models import User
from server.pen_pals import requests
from server.pen_pals.models import (
    PenPalLink,
    PenPalPairing,
    PenPalReceived,
    PenPalReport,
    PenPalSent,
    PenPalSuspension,
)
from server.pen_pals.pairings import MAX_PEN_PALS
from server.tests.test_pen_pal_codes import (
    ASK,
    INVITER,
    LOOK,
    WITHDRAW,
    accept,
    ask_and_read,
    db,
    fill,
    issue,
    pair,
    post,
    read,
    set_device,
    student,
    three,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

PEN_PALS = "/v4/pen-pals"
REQUESTS = f"{PEN_PALS}/requests"
A, B, C = "B11234567", "B11234568", "B11234569"
NOBODY = "B99999999"


async def link(client, who: dict) -> str:
    shown = await client.get(f"{PEN_PALS}/link", headers=who)
    assert shown.status_code == 200, shown.text
    return shown.json()["code"]


async def send(client, who: dict, student_id: str):
    return await client.post(REQUESTS, headers=who, json={"student_id": student_id})


async def requested(client, who: dict) -> dict:
    return (await client.get(REQUESTS, headers=who)).json()


async def pen_pals(client, who: dict) -> list[str]:
    return [p["student_id"] for p in (await client.get(PEN_PALS, headers=who)).json()["pen_pals"]]


async def refuse(client, who: dict, student_id: str, **body: bool) -> None:
    answer = await client.post(f"{REQUESTS}/refuse", headers=who, json={"student_id": student_id, **body})
    assert answer.status_code == 204, answer.text


async def suspend(client, student_id: str) -> None:
    async with db(client) as session:
        session.add(PenPalSuspension(student_id=student_id, by="operator"))
        await session.commit()


async def change(client, *statements) -> None:
    async with db(client) as session:
        for statement in statements:
            await session.execute(statement)
        await session.commit()


def refused(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


async def test_the_link_stays_the_same_until_it_is_reset(client) -> None:
    a, b, _ = await three(client)
    first = (await client.get(f"{PEN_PALS}/link", headers=a)).json()
    assert first["link"] == f"HTTPS://SHARE.TIGERDUCK.APP/PENPAL/{first['code']}"
    assert first["student"]["student_id"] == A
    assert await link(client, a) == first["code"] != await link(client, b)

    reset = (await client.post(f"{PEN_PALS}/link/reset", headers=a)).json()

    assert reset["code"] == await link(client, a) != first["code"]
    assert refused(await post(client, LOOK, b, first["code"])) == (404, "code_not_found")
    assert refused(await post(client, ASK, b, first["code"])) == (404, "code_not_found")
    assert (await post(client, LOOK, b, reset["code"].lower())).json()["status"] == "waiting"


async def test_two_first_reads_at_once_show_one_link(client) -> None:
    a, _, _ = await three(client)

    codes = await asyncio.gather(*(link(client, a) for _ in range(4)))

    assert len(set(codes)) == 1


async def test_a_request_by_link_is_listed_and_accepted(client) -> None:
    a, b, _ = await three(client)
    await change(client, update(User).where(User.student_id == B).values(display_name="陳怡君", moodle_user_id=42))
    code = await link(client, a)
    seen = (await post(client, LOOK, b, code)).json()
    assert (seen["status"], seen["persistent"], seen["student"]["student_id"]) == ("waiting", True, A)

    asked = (await post(client, ASK, b, code)).json()

    assert (asked["status"], asked["student"]["student_id"]) == ("asked", A)
    (row,) = (await requested(client, a))["received"]
    assert (row["student_id"], row["name"], row["moodle_user_id"], row["withdrawn"]) == (B, "陳怡君", 42, False)
    assert [(r["student_id"], r["via"]) for r in (await requested(client, b))["sent"]] == [(A, "link")]
    assert (await client.get(PEN_PALS, headers=a)).json()["received_requests"] == 1
    assert (await post(client, LOOK, b, code)).json()["status"] == "asked"

    made = await client.post(f"{REQUESTS}/{row['id']}/accept", headers=a)

    assert (made.status_code, made.json()["student_id"], made.json()["paired_by_me"]) == (200, B, True)
    (theirs,) = (await client.get(PEN_PALS, headers=b)).json()["pen_pals"]
    assert (theirs["student_id"], theirs["paired_by_me"]) == (A, False)
    assert await requested(client, a) == {**await requested(client, a), "received": [], "sent": []}
    assert (await requested(client, b))["sent"] == []
    seen = (await post(client, LOOK, b, code)).json()
    assert (seen["status"], seen["pen_pal"]["student_id"]) == ("paired", A)


async def test_a_request_by_student_id_tells_neither_side_anything(client) -> None:
    a, b, _ = await three(client)

    to_a, to_nobody = await send(client, b, f" {A.lower()} "), await send(client, b, NOBODY)

    assert to_a.status_code == to_nobody.status_code == 200
    assert to_a.json() == to_nobody.json() == {"status": "asked", "pen_pal": None}
    sent = (await requested(client, b))["sent"]
    assert {r["student_id"] for r in sent} == {A, NOBODY}
    assert all((r["name"], r["moodle_user_id"], r["via"]) == (None, None, "student_id") for r in sent)
    assert (await requested(client, a))["received"] == []
    assert (await client.get(PEN_PALS, headers=a)).json()["received_requests"] == 0


@pytest.mark.parametrize(("first", "second"), [("id", "id"), ("id", "link"), ("link", "id"), ("link", "link")])
async def test_opposing_requests_pair_at_once(client, first, second) -> None:
    a, b, _ = await three(client)
    codes = {A: await link(client, a), B: await link(client, b)}

    async def ask(who: dict, target: str, via: str):
        return await (send(client, who, target) if via == "id" else post(client, ASK, who, codes[target]))

    assert (await ask(a, B, first)).json()["status"] == "asked"
    answer = (await ask(b, A, second)).json()

    # A link's answer stays `asked`, as released apps expect; the look tells.
    assert answer["status"] == ("paired" if second == "id" else "asked")
    assert (await pen_pals(client, a), await pen_pals(client, b)) == ([B], [A])
    for who in (a, b):
        listing = await requested(client, who)
        assert listing["received"] == listing["sent"] == []


async def test_crossing_requests_make_one_pairing(client) -> None:
    a, b, _ = await three(client)

    answers = await asyncio.gather(send(client, a, B), send(client, b, A))

    assert sorted(answer.json()["status"] for answer in answers) == ["asked", "paired"]
    async with db(client) as session:
        assert await session.scalar(select(func.count()).select_from(PenPalPairing)) == 1


async def test_a_link_after_an_id_is_one_request_that_arrives(client) -> None:
    a, b, _ = await three(client)
    code = await link(client, a)
    await send(client, b, A)

    await post(client, ASK, b, code)
    await send(client, b, A)

    assert [r["via"] for r in (await requested(client, b))["sent"]] == ["link"]
    assert len((await requested(client, a))["received"]) == 1


async def test_a_sixth_request_by_id_is_refused_until_one_ends(client) -> None:
    a, _, _ = await three(client)
    for n in range(requests.MAX_BY_STUDENT_ID):
        assert (await send(client, a, f"B9900000{n}")).status_code == 200

    assert refused(await send(client, a, NOBODY)) == (409, "request_limit")
    assert (await send(client, a, "B99000000")).status_code == 200
    withdrawn = await client.post(f"{REQUESTS}/withdraw", headers=a, json={"student_id": "B99000000"})
    assert withdrawn.status_code == 204
    assert (await send(client, a, NOBODY)).status_code == 200
    await change(client, update(PenPalSent).values(expires_at=datetime.now(UTC)))
    assert (await requested(client, a))["sent"] == []
    assert (await send(client, a, "B99000000")).status_code == 200


async def test_what_a_student_may_know_of_themselves_is_told_in_order(client) -> None:
    a, b, _ = await three(client)
    assert refused(await send(client, a, A)) == (409, "own_code")
    assert refused(await post(client, LOOK, a, await link(client, a))) == (409, "own_code")

    await refuse(client, a, B, block=True)
    assert refused(await send(client, a, B)) == (409, "blocked_by_me")
    await suspend(client, A)
    assert refused(await send(client, a, B)) == (409, "suspended")
    assert refused(await client.get(f"{PEN_PALS}/link", headers=a)) == (409, "suspended")
    await set_device(client, a, sync_courses=False)
    assert refused(await send(client, a, B)) == (409, "sync_off")
    # Neither the other's sync nor their list is told of.
    await set_device(client, b, sync_courses=False)
    c = await student(client, C)
    assert (await send(client, c, B)).json()["status"] == "asked"


async def test_a_full_list_is_told_to_its_student_only(client) -> None:
    a, b, _ = await three(client)
    await fill(client, a, MAX_PEN_PALS)
    assert refused(await send(client, a, B)) == (409, "pen_pal_limit")

    await post(client, ASK, b, await link(client, a))
    (row,) = (await requested(client, a))["received"]

    assert refused(await client.post(f"{REQUESTS}/{row['id']}/accept", headers=a)) == (409, "pen_pal_limit")


async def test_a_refusal_never_shows_and_a_new_request_arrives_again(client) -> None:
    a, b, _ = await three(client)
    code = await link(client, a)
    await post(client, ASK, b, code)
    (first,) = (await requested(client, a))["received"]
    before = await requested(client, b)

    await refuse(client, a, B)

    assert (await requested(client, a))["received"] == []
    assert await requested(client, b) == before
    assert (await post(client, LOOK, b, code)).json()["status"] == "asked"
    await post(client, ASK, b, code)
    (second,) = (await requested(client, a))["received"]
    assert second["id"] != first["id"]
    assert refused(await client.post(f"{REQUESTS}/{first['id']}/accept", headers=a)) == (404, "request_not_found")


async def test_an_unanswered_request_sent_again_stays_as_it_is(client) -> None:
    a, b, _ = await three(client)
    code = await link(client, a)
    await post(client, ASK, b, code)
    before = await requested(client, a)

    await post(client, ASK, b, code)

    assert await requested(client, a) == before


async def test_a_withdrawn_request_stays_named_and_cannot_be_accepted(client) -> None:
    a, b, _ = await three(client)
    code = await link(client, a)
    await post(client, ASK, b, code)

    assert (await post(client, WITHDRAW, b, code)).status_code == 204

    (row,) = (await requested(client, a))["received"]
    assert (row["student_id"], row["withdrawn"]) == (B, True)
    assert (await client.get(PEN_PALS, headers=a)).json()["received_requests"] == 0
    assert refused(await client.post(f"{REQUESTS}/{row['id']}/accept", headers=a)) == (409, "request_gone")
    await refuse(client, a, B)
    assert (await requested(client, a))["received"] == []


async def test_a_wait_closed_after_the_accept_keeps_the_pairing(client) -> None:
    a, b, _ = await three(client)
    code = await link(client, a)
    await post(client, ASK, b, code)
    (row,) = (await requested(client, a))["received"]
    await client.post(f"{REQUESTS}/{row['id']}/accept", headers=a)

    await post(client, WITHDRAW, b, code)

    assert await pen_pals(client, a) == [B]


async def test_a_blocked_student_is_answered_as_anyone_and_reaches_nobody(client) -> None:
    a, b, c = await three(client)
    code = await link(client, a)
    await post(client, ASK, b, code)
    await refuse(client, a, B, block=True)

    for who in (b, c):
        await client.post(f"{REQUESTS}/withdraw", headers=who, json={"student_id": A})
        looked, asked, again = [(await post(client, path, who, code)).json() for path in (LOOK, ASK, LOOK)]
        assert (looked["status"], asked["status"], again["status"]) == ("waiting", "asked", "asked")
        assert (await send(client, who, A)).json()["status"] == "asked"

    assert [r["student_id"] for r in (await requested(client, a))["received"]] == [C]
    (blocked,) = (await client.get(f"{PEN_PALS}/blocks", headers=a)).json()["blocks"]
    assert blocked["student_id"] == B
    # The blocker's own step does not reach them either, until they unblock.
    assert refused(await post(client, ASK, a, await link(client, b))) == (409, "blocked_by_me")
    unblocked = await client.post(f"{PEN_PALS}/blocks/remove", headers=a, json={"student_id": B})
    assert unblocked.status_code == 204
    assert (await send(client, a, B)).json()["status"] == "paired"


async def test_removing_with_a_block_ends_the_pairing_and_blocks(client) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)

    # Someone else's pairing is left alone, block or not.
    c = await student(client, C)
    assert (await client.delete(f"{PEN_PALS}/{pairing}?block=true", headers=c)).status_code == 204
    assert await pen_pals(client, a) == [B]
    assert (await client.delete(f"{PEN_PALS}/{pairing}?block=true", headers=a)).status_code == 204

    assert await pen_pals(client, a) == await pen_pals(client, b) == []
    assert (await client.get(f"{PEN_PALS}/blocks", headers=c)).json()["blocks"] == []
    assert (await send(client, b, A)).json()["status"] == "asked"
    assert refused(await send(client, a, B)) == (409, "blocked_by_me")


async def test_a_student_the_owner_blocked_never_shows_on_a_one_time_code(client) -> None:
    a, b, _ = await three(client)
    await refuse(client, a, B, block=True)
    code = await issue(client, a)

    await ask_and_read(client, b, code["code"])

    assert (await read(client, a, code))["status"] == "waiting"
    assert refused(await accept(client, a, code)) == (409, "request_gone")


async def test_a_suspended_student_makes_no_pen_pal_and_keeps_theirs(client) -> None:
    a, b, c = await three(client)
    await pair(client, a, b)
    code = await link(client, a)
    await post(client, ASK, c, code)
    await send(client, a, NOBODY)
    (row,) = (await requested(client, a))["received"]
    await suspend(client, A)

    assert await pen_pals(client, a) == [B]
    assert refused(await client.post(f"{REQUESTS}/{row['id']}/accept", headers=a)) == (409, "suspended")
    assert refused(await client.post(f"{PEN_PALS}/codes", headers=a)) == (409, "suspended")
    assert refused(await post(client, LOOK, b, "0" * 26)) == (404, "code_not_found")
    d = await student(client, "B11234570")
    assert refused(await post(client, LOOK, d, code)) == (404, "code_not_found")
    # One who asked before goes on waiting.
    assert (await post(client, LOOK, c, code)).json()["status"] == "asked"


async def test_a_request_of_a_student_suspended_since_is_unavailable_until_lifted(client) -> None:
    a, b, _ = await three(client)
    await post(client, ASK, b, await link(client, a))
    (row,) = (await requested(client, a))["received"]
    await suspend(client, B)
    path = f"{REQUESTS}/{row['id']}/accept"

    assert refused(await client.post(path, headers=a)) == (409, "request_unavailable")
    await change(client, update(PenPalSuspension).values(lifted_at=datetime.now(UTC)))
    assert (await client.post(path, headers=a)).status_code == 200


async def test_an_account_takes_its_links_and_requests_with_it(client) -> None:
    a, b, c = await three(client)
    of_b = await link(client, b)
    await post(client, ASK, b, await link(client, a))
    await post(client, ASK, c, of_b)
    await send(client, a, NOBODY)
    async with db(client) as session:
        session.add(PenPalSent(sender=C, target=NOBODY, via="student_id", sent_at=datetime.now(UTC), expires_at=datetime.now(UTC) + timedelta(days=1)))
        await session.commit()

    await change(client, delete(User).where(User.student_id == B))

    (row,) = (await requested(client, a))["received"]
    assert (row["student_id"], row["withdrawn"]) == (B, True)
    assert [r["student_id"] for r in (await requested(client, c))["sent"]] == [NOBODY]
    assert refused(await post(client, LOOK, c, of_b)) == (404, "code_not_found")
    async with db(client) as session:
        assert (await session.scalars(select(PenPalLink.student_id))).all() == [A]
        assert (await session.scalars(select(PenPalReceived.target))).all() == [A]


async def test_a_report_names_both_and_takes_the_request_out(client) -> None:
    a, b, c = await three(client)
    await change(client, update(User).where(User.student_id == B).values(display_name="陳怡君"))
    await post(client, ASK, b, await link(client, a))
    body = {"student_id": B, "reason": "harassment", "details": " 一直傳請求 "}

    assert (await client.post(f"{PEN_PALS}/reports", headers=c, json=body)).status_code == 404
    assert (await client.post(f"{PEN_PALS}/reports", headers=a, json=body)).status_code == 204

    assert (await requested(client, a))["received"] == []
    assert [r["student_id"] for r in (await client.get(f"{PEN_PALS}/blocks", headers=a)).json()["blocks"]] == [B]
    async with db(client) as session:
        (row,) = (await session.scalars(select(PenPalReport))).all()
    assert (row.reporter, row.reported, row.reported_name, row.reason, row.details) == (
        A, B, "陳怡君", "harassment", "一直傳請求",
    )
    # What the reported student reads is unchanged.
    assert [r["student_id"] for r in (await requested(client, b))["sent"]] == [A]


async def test_a_pen_pal_can_be_reported_and_kept(client, monkeypatch) -> None:
    a, b, _ = await three(client)
    await pair(client, a, b)
    monkeypatch.setattr(requests, "MAX_REPORTS_A_DAY", 1)
    body = {"student_id": B, "reason": "other", "block": False}

    assert (await client.post(f"{PEN_PALS}/reports", headers=a, json=body)).status_code == 204

    assert await pen_pals(client, a) == [B]
    assert refused(await client.post(f"{PEN_PALS}/reports", headers=a, json=body)) == (429, "too_many_pen_pal_reports")


async def test_a_waiting_app_is_never_limited_and_sends_are(client) -> None:
    a, b, _ = await three(client)
    code = await link(client, a)
    await post(client, ASK, b, code)

    assert {(await post(client, LOOK, b, code)).status_code for _ in range(15)} == {200}

    for _ in range(requests.SENDS - 1):
        assert (await send(client, b, A)).status_code == 200
    assert refused(await send(client, b, A)) == (429, "too_many_pen_pal_requests")


async def test_the_page_of_a_link_names_nobody(client) -> None:
    a, _, _ = await three(client)
    code = await link(client, a)

    assert (await client.post(INVITER, json={"code": code})).json() == {"student": None}
    await client.post(f"{PEN_PALS}/link/reset", headers=a)
    assert (await client.post(INVITER, json={"code": code})).status_code == 404


async def test_the_requests_answer_an_etag(client) -> None:
    a, b, _ = await three(client)
    first = await client.get(REQUESTS, headers=a)

    same = await client.get(REQUESTS, headers={**a, "If-None-Match": first.headers["etag"]})
    await post(client, ASK, b, await link(client, a))
    changed = await client.get(REQUESTS, headers={**a, "If-None-Match": first.headers["etag"]})

    assert (same.status_code, changed.status_code) == (304, 200)


@pytest.mark.parametrize("student_id", ["", "B1 2", "B11234567'", "x" * 21, "王小明"])
async def test_an_impossible_student_id_is_refused(client, student_id) -> None:
    a, _, _ = await three(client)

    assert (await send(client, a, student_id)).status_code == 422
    assert uuid.UUID(a["x-user"])
