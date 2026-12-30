"""Pen pals on `/v4/pen-pals`: the list, a student's own switches, ending,
and what a write of the `pen_pals` settings document keeps."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from server.pen_pals import pairings
from server.tests.test_pen_pal_codes import db, pair, three

pytestmark = pytest.mark.asyncio(loop_scope="session")

PEN_PALS = "/v4/pen-pals"
DOCUMENT = "/v4/settings/pen_pals"
OFF = {
    "live_class_table": True, "latest_class_table": True, "past_class_tables": False,
    "clubs": False, "assignments": False,
}


async def listed(client, who: dict) -> list[dict]:
    return (await client.get(PEN_PALS, headers=who)).json()["pen_pals"]


def document(*pairing_ids: str) -> dict:
    return {
        "pen_pals": {i: {"nickname": "阿明", "nickname_at": "2026-12-09T00:00:00Z"} for i in pairing_ids},
        "order": {"ids": list(pairing_ids), "at": "2026-12-09T00:00:00Z"},
        "own": {"nickname": "小明", "nickname_at": "2026-12-09T00:00:00Z"},
    }


async def write(client, who: dict, body: dict, base_revision: int | None = None):
    return await client.put(DOCUMENT, headers=who, json={"document": body, "base_revision": base_revision})


async def stored(client, who: dict) -> dict:
    return (await client.get(DOCUMENT, headers=who)).json()


async def test_a_new_pairing_shares_the_latest_class_table_only(client) -> None:
    a, b, _ = await three(client)

    await pair(client, a, b)

    for who in (a, b):
        (pen_pal,) = await listed(client, who)
        assert pen_pal["i_allow"] == pen_pal["allows_me"] == OFF


async def test_a_switch_changes_what_the_other_is_allowed_and_nothing_else(client) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)

    changed = await client.patch(f"{PEN_PALS}/{pairing}", headers=a, json={"allow": {"assignments": True}})

    assert changed.json()["i_allow"] == {**OFF, "assignments": True}
    (theirs,) = await listed(client, b)
    assert theirs["allows_me"] == {**OFF, "assignments": True}
    assert theirs["i_allow"] == OFF


async def test_a_change_leaves_the_switches_it_does_not_name(client) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)
    await client.patch(
        f"{PEN_PALS}/{pairing}", headers=a, json={"allow": {"live_class_table": False, "assignments": True}}
    )

    changed = await client.patch(f"{PEN_PALS}/{pairing}", headers=a, json={"allow": {"clubs": True}})

    assert changed.json()["i_allow"] == {
        **OFF, "live_class_table": False, "latest_class_table": False, "clubs": True, "assignments": True,
    }


@pytest.mark.parametrize(
    ("changes", "latest", "past"),
    [
        ([{"past_class_tables": True}], True, True),
        ([{"past_class_tables": True}, {"latest_class_table": False}], False, True),
        # The one switch of the older apps.
        ([{"past_class_tables": True}, {"live_class_table": False}], False, False),
        ([{"live_class_table": False}, {"live_class_table": True}], True, False),
        ([{"past_class_tables": True}, {"live_class_table": True}], True, True),
        ([{"live_class_table": False, "past_class_tables": True}], False, True),
    ],
)
async def test_the_older_apps_one_switch_covers_both_class_table_switches(client, changes, latest, past) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)

    for change in changes:
        changed = await client.patch(f"{PEN_PALS}/{pairing}", headers=a, json={"allow": change})

    expected = {**OFF, "live_class_table": latest or past, "latest_class_table": latest, "past_class_tables": past}
    assert changed.json()["i_allow"] == expected
    (theirs,) = await listed(client, b)
    assert theirs["allows_me"] == expected


@pytest.mark.parametrize(
    "body",
    [
        {"allow": {"clubs": True}, "allows_me": {"clubs": True}},
        {"allow": {"grades": True}},
        {"allow": {"clubs": "yes"}},
        {"allow": {"clubs": None, "assignments": True}},
        {"i_allow": {"clubs": True}},
    ],
)
async def test_a_change_that_names_anything_else_is_refused_whole(client, body) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)

    refused = await client.patch(f"{PEN_PALS}/{pairing}", headers=a, json=body)

    assert refused.status_code == 422
    (mine,) = await listed(client, a)
    assert mine["i_allow"] == mine["allows_me"] == OFF


async def test_a_third_student_changes_and_learns_nothing_of_anothers_pairing(client) -> None:
    a, b, c = await three(client)
    pairing = await pair(client, a, b)

    changed = await client.patch(f"{PEN_PALS}/{pairing}", headers=c, json={"allow": {"clubs": True}})
    ended = await client.delete(f"{PEN_PALS}/{pairing}", headers=c)

    gone = await client.delete(f"{PEN_PALS}/{uuid.uuid4()}", headers=c)

    assert (changed.status_code, changed.json()["error"]) == (404, "pen_pal_not_found")
    assert ended.status_code == gone.status_code == 204
    assert (await listed(client, a))[0]["i_allow"] == OFF


async def test_ending_removes_the_pairing_for_both_and_twice_is_a_success(client) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)

    first = await client.delete(f"{PEN_PALS}/{pairing}", headers=a)
    second = await client.delete(f"{PEN_PALS}/{pairing}", headers=a)

    assert (first.status_code, second.status_code) == (204, 204)
    assert await listed(client, a) == [] == await listed(client, b)
    changed = await client.patch(f"{PEN_PALS}/{pairing}", headers=b, json={"allow": {"clubs": True}})
    assert changed.status_code == 404


async def test_ending_takes_the_pairing_out_of_both_documents(client) -> None:
    a, b, c = await three(client)
    ended, kept = await pair(client, a, b), await pair(client, a, c)
    await write(client, a, document(ended, kept))
    await write(client, b, document(ended))

    await client.delete(f"{PEN_PALS}/{ended}", headers=b)

    mine, theirs = await stored(client, a), await stored(client, b)
    assert mine["document"] == document(kept)
    assert theirs["document"] == document()
    assert (mine["revision"], theirs["revision"]) == (2, 2)
    changes = (await client.get("/v4/sync", headers=a, params={"since_revision": 0})).json()["changes"]
    assert [c["entity_id"] for c in changes if c["entity_type"] == "settings_document"] == ["pen_pals"] * 2


async def test_an_ending_leaves_a_document_that_does_not_name_it_alone(client) -> None:
    a, b, c = await three(client)
    ended, kept = await pair(client, a, b), await pair(client, a, c)
    await write(client, a, document(kept))

    await client.delete(f"{PEN_PALS}/{ended}", headers=a)

    assert (await stored(client, a))["revision"] == 1


async def test_a_write_stores_nothing_of_a_pairing_that_is_not_the_writers(client) -> None:
    a, b, c = await three(client)
    ended, kept = await pair(client, a, b), await pair(client, a, c)
    await client.delete(f"{PEN_PALS}/{ended}", headers=a)
    others = await pair(client, b, c)

    created = await write(client, a, document(ended, kept, others))
    updated = await write(client, a, document(others, kept, ended), base_revision=1)

    assert created.json()["document"] == document(kept)
    assert updated.json()["document"] == document(kept)


async def test_a_pairings_id_is_matched_whatever_its_case(client) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)

    created = await write(client, a, document(pairing.upper()))

    assert created.json()["document"] == document(pairing.upper())


@pytest.mark.parametrize(
    ("sent", "stored_as"),
    [
        ({"pen_pals": {"x": 1}, "order": {"ids": [["x"], {"y": 1}, 3, None, "x"]}}, {"pen_pals": {}, "order": {"ids": []}}),
        ({"pen_pals": [1], "order": {"ids": "x"}}, {"pen_pals": [1], "order": {"ids": "x"}}),
        ({"order": [], "own": 1}, {"order": [], "own": 1}),
        ({}, {}),
    ],
)
async def test_a_document_of_another_shape_is_stored_without_an_error(client, sent, stored_as) -> None:
    a, _, _ = await three(client)

    created = await write(client, a, sent)

    assert created.status_code == 200, created.text
    assert created.json()["document"] == stored_as


async def test_a_first_write_that_races_an_ending_keeps_no_entry(client) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)
    async with db(client) as ending:
        await pairings.end(ending, uuid.UUID(pairing))

        writing = asyncio.create_task(write(client, a, document(pairing)))
        done, _ = await asyncio.wait({writing}, timeout=0.5)
        assert not done, "the write did not wait for the ending"
        await ending.commit()

    assert (await writing).json()["document"] == document()
