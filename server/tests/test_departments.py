"""`PATCH /v4/departments`: what each kind keeps, replaces and refuses, and
when a student's departments are deleted."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select, update

from server.auth.models import AdminSyncOverride, UserDevice
from server.sync import changelog
from server.sync.changelog import lock_sync_state
from server.sync.models import UserDepartment
from server.tests.test_api_v4 import bearer, login

pytestmark = pytest.mark.asyncio(loop_scope="session")

URL = "/v4/departments"


async def send(client, session: dict, body: dict) -> None:
    response = await client.patch(URL, headers=bearer(session), json=body)
    assert response.status_code == 204, response.text


async def stored(client, session: dict) -> set[tuple[str, str]]:
    async with client.app.state.session_factory() as db:
        rows = await db.execute(
            select(UserDepartment.kind, UserDepartment.name).where(
                UserDepartment.user_id == session["user"]["id"]
            )
        )
        return {tuple(row) for row in rows}


async def test_each_kind_is_replaced_and_one_left_out_is_kept(client) -> None:
    session = await login(client)
    await send(client, session, {"major": " 資訊工程系 "})
    assert await stored(client, session) == {("major", "資訊工程系")}

    await send(client, session, {"double_majors": ["企業管理系", "企業管理系"], "minors": ["應用外語系", "設計系"]})
    await send(client, session, {"major": "電機工程系", "minors": None})
    assert await stored(client, session) == {
        ("major", "電機工程系"), ("double_major", "企業管理系"), ("minor", "應用外語系"), ("minor", "設計系"),
    }

    await send(client, session, {"double_majors": [], "minors": ["設計系"]})
    await send(client, session, {})
    assert await stored(client, session) == {("major", "電機工程系"), ("minor", "設計系")}


async def test_one_student_changes_only_their_own(client) -> None:
    first, second = await login(client), await login(client, student_id="B11015001", device="other")
    await send(client, first, {"major": "資訊工程系"})
    await send(client, second, {"major": "設計系", "minors": []})
    assert await stored(client, first) == {("major", "資訊工程系")}


async def test_two_devices_sending_at_once_leave_one_major(client) -> None:
    session = await login(client)
    await asyncio.gather(*(send(client, session, {"major": name}) for name in ("資訊工程系", "設計系")))
    assert len(await stored(client, session)) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"major": "  "},
        {"major": "系" * 65},
        {"major": "資訊\n工程系"},
        {"minors": ["設計系"] * 9},
        {"minors": [None]},
        {"grade": "A+"},
    ],
)
async def test_a_body_that_names_no_department_is_refused(client, body: dict) -> None:
    session = await login(client)
    assert (await client.patch(URL, headers=bearer(session), json=body)).status_code == 422
    assert await stored(client, session) == set()


async def test_it_needs_a_session(client) -> None:
    assert (await client.patch(URL, json={"major": "設計系"})).status_code == 401


async def test_the_last_device_to_stop_syncing_the_class_table_deletes_them(client) -> None:
    first, second = await login(client), await login(client, device="ipad")
    await send(client, first, {"major": "資訊工程系", "minors": ["設計系"]})
    for device, left in (("iphone", 2), ("ipad", 0)):
        response = await client.patch(
            f"/v4/devices/{device}-B11015000/preferences",
            headers=bearer(first if device == "iphone" else second),
            json={"sync_courses": False},
        )
        assert response.status_code == 200, response.text
        assert len(await stored(client, first)) == left

    late = await client.patch(URL, headers=bearer(first), json={"major": "資訊工程系"})
    assert (late.status_code, late.json()["error"]) == (409, "sync_off")
    assert await stored(client, first) == set()


async def test_an_operators_override_does_not_bring_them_back(client) -> None:
    """The app's switch is off, and only the operator's says on (Q56)."""
    session = await login(client)
    await send(client, session, {"major": "資訊工程系"})
    url = "/v4/devices/iphone-B11015000/preferences"
    off = await client.patch(url, headers=bearer(session), json={"cloud_sync_enabled": False})
    assert off.status_code == 200, off.text
    async with client.app.state.session_factory() as db:
        device = await db.scalar(select(UserDevice).where(UserDevice.client_device_id == "iphone-B11015000"))
        db.add(AdminSyncOverride(
            user_id=device.user_id, device_id=device.id,
            switch="cloud_sync", value=True, app_value_before=False, created_by="ops",
        ))
        await db.commit()

    late = await client.patch(URL, headers=bearer(session), json={"major": "資訊工程系"})
    assert (late.status_code, late.json()["error"]) == (409, "sync_off")
    assert await stored(client, session) == set()


async def test_a_device_that_turned_the_class_table_on_meanwhile_keeps_the_data(client, monkeypatch) -> None:
    """The device's own switch goes on while another of its requests, which
    read the device before, waits for the sync lock."""
    session = await login(client)
    await send(client, session, {"major": "資訊工程系"})
    mine = UserDevice.client_device_id == "iphone-B11015000"

    async def switch(on: bool) -> None:
        async with client.app.state.session_factory() as db:
            await db.execute(update(UserDevice).where(mine).values(sync_courses=on))
            await db.commit()

    await switch(False)

    async def waited(db, user_id):
        await switch(True)
        return await lock_sync_state(db, user_id)

    monkeypatch.setattr(changelog, "lock_sync_state", waited)
    response = await client.patch(
        "/v4/devices/iphone-B11015000/preferences", headers=bearer(session), json={"locale": "en"}
    )
    assert response.status_code == 200, response.text
    assert await stored(client, session) == {("major", "資訊工程系")}
