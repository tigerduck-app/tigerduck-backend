"""What the apps' Home tab reads (docs/portal/MOCK-SPEC.md 2.12 and 5.1):
`/v4/app-home` drops disabled rules, the other family's and those above the
caller's version, and register stores the icons a version ships."""

from __future__ import annotations

from datetime import date, time

import pytest
from sqlalchemy import event, select

from server import state_cache
from server.app_home.models import AppVersionIcons, HomeGreeting, HomeSettings
from server.auth.models import AppMinVersion
from server.db import build_session_factory
from server.tests.test_user_devices_v3 import bearer, do_login

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _rule(text: str, **fields) -> HomeGreeting:
    return HomeGreeting(
        start_time=time(6), end_time=time(11), weight=fields.pop("weight", 10),
        text_zh=text, text_en=text, updated_by="ops", **fields,
    )


async def test_the_rules_for_the_callers_app_and_version(client):
    async with build_session_factory(client.app.state.engine)() as s:
        s.add_all([
            _rule("both"),
            _rule("off", enabled=False),
            _rule("android", family="android"),
            _rule("apple new", family="apple", min_version="4.3"),
            _rule("apple old", family="apple", min_version="4.2.0", weekdays=[5, 1]),
        ])
        s.add(HomeSettings(id=1, icon_order=["Night", "Classic"]))
        await s.commit()

    answer = await client.get("/v4/app-home", params={"platform": "ios", "app_version": "4.2.1"})
    again = await client.get(
        "/v4/app-home", params={"platform": "ios", "app_version": "4.2.1"},
        headers={"If-None-Match": answer.headers["etag"]},
    )
    android = await client.get("/v4/app-home", params={"platform": "android", "app_version": "4.1.1"})

    assert answer.status_code == 200
    body = answer.json()
    assert [g["text_zh"] for g in body["greetings"]] == ["both", "apple old"]
    assert body["greetings"][1] == {
        "id": body["greetings"][1]["id"], "start": "06:00", "end": "11:00", "weekdays": [1, 5],
        "date_from": None, "date_to": None, "weight": 10, "text_zh": "apple old", "text_en": "apple old",
    }
    assert (body["icon_order"], "fetched_at" in body) == (["Night", "Classic"], True)
    assert again.status_code == 304
    assert [g["text_zh"] for g in android.json()["greetings"]] == ["both", "android"]


@pytest.mark.parametrize("platform", ["windows", "linux"])
async def test_a_desktop_gets_only_the_rules_for_every_app(client, platform):
    holiday = date(2027, 1, 1)
    async with build_session_factory(client.app.state.engine)() as s:
        s.add_all([
            HomeGreeting(
                start_time=time(22), end_time=time(2), weekdays=[5], date_from=holiday, date_to=holiday,
                weight=7, text_zh="新年快樂", text_en="Happy New Year", updated_by="ops",
            ),
            _rule("off", enabled=False),
            _rule("apple", family="apple"),
            _rule("android", family="android", min_version="1.0"),
        ])
        await s.commit()

    params = {"platform": platform, "app_version": "1.0.0"}
    first = await client.get("/v4/app-home", params=params)
    assert first.status_code == 200
    rule, = first.json()["greetings"]
    assert rule == {
        "id": rule["id"], "start": "22:00", "end": "02:00", "weekdays": [5],
        "date_from": "2027-01-01", "date_to": "2027-01-01", "weight": 7,
        "text_zh": "新年快樂", "text_en": "Happy New Year",
    }
    headers = {"If-None-Match": first.headers["etag"]}
    same = await client.get("/v4/app-home", params=params, headers=headers)
    assert (same.status_code, same.content) == (304, b"")
    updated = await client.get(
        "/v4/app-home", params={**params, "app_version": "1.0.1"}, headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["greetings"] == [rule]


async def test_no_settings_yet_is_an_empty_home(client):
    answer = await client.get("/v4/app-home", params={"platform": "macos", "app_version": "x"})

    assert (answer.status_code, answer.json()["greetings"], answer.json()["icon_order"]) == (200, [], [])
    assert answer.json()["snow"] is False


async def test_snow_follows_the_switch_with_a_new_etag(client):
    async with build_session_factory(client.app.state.engine)() as s:
        s.add(HomeSettings(id=1, icon_order=["Night"]))
        await s.commit()
    off = await client.get("/v4/app-home", params={"platform": "ios", "app_version": "4.2.9"})
    async with build_session_factory(client.app.state.engine)() as s:
        (await s.get(HomeSettings, 1)).snow = True
        await s.commit()
    on = await client.get(
        "/v4/app-home", params={"platform": "ios", "app_version": "4.2.9"},
        headers={"If-None-Match": off.headers["etag"]},
    )

    assert off.json()["snow"] is False
    assert (on.status_code, on.json()["snow"]) == (200, True)
    assert on.headers["etag"] != off.headers["etag"]


async def test_a_signed_out_app_reads_the_minimum_versions(client, monkeypatch):
    monkeypatch.setattr(state_cache, "CACHE_SECONDS", 0)
    params = {"platform": "ios", "app_version": "4.2.9"}
    unset = await client.get("/v4/app-home", params=params)
    async with build_session_factory(client.app.state.engine)() as s:
        s.add_all([
            AppMinVersion(channel="apple", min_version="4.2.10", updated_by="ops"),
            AppMinVersion(channel="play", min_version=None, updated_by="ops"),
        ])
        await s.commit()
    raised = await client.get(
        "/v4/app-home", params=params, headers={"If-None-Match": unset.headers["etag"]}
    )

    assert unset.json()["minimum_versions"] == {"apple": None, "play": None, "fdroid": None}
    assert raised.status_code == 200
    assert raised.json()["minimum_versions"] == {"apple": "4.2.10", "play": None, "fdroid": None}


async def test_an_updated_app_gets_the_same_home_again(client):
    async with build_session_factory(client.app.state.engine)() as s:
        s.add(HomeSettings(id=1, icon_order=["Night"], snow=True))
        await s.commit()
    before = await client.get("/v4/app-home", params={"platform": "ios", "app_version": "4.2.8"})

    updated, still = [
        await client.get(
            "/v4/app-home", params={"platform": "ios", "app_version": version},
            headers={"If-None-Match": before.headers["etag"]},
        )
        for version in ("4.2.9", "4.2.8")
    ]

    assert (updated.status_code, updated.json()["snow"]) == (200, True)
    assert still.status_code == 304


async def test_register_stores_the_icons_a_version_ships(client):
    login = await do_login(client)
    body = {"client_device_id": "iphone-abc", "platform": "ios", "app_version": "4.2.0",
            "app_icons": [f"Icon{n}" for n in range(128)]}

    first = await client.post("/v3/devices/register", headers=bearer(login), json=body)
    async with build_session_factory(client.app.state.engine)() as s:
        seen = (await s.execute(select(AppVersionIcons))).scalars().one()
    same = await client.post("/v3/devices/register", headers=bearer(login), json=body)
    changed = await client.post(
        "/v3/devices/register", headers=bearer(login), json={**body, "app_icons": ["Classic"]}
    )
    bad, over = [
        await client.post("/v3/devices/register", headers=bearer(login), json={**body, "app_icons": icons})
        for icons in (["a b"], [f"Icon{n}" for n in range(129)])
    ]

    assert [r.status_code for r in (first, same, changed, bad, over)] == [200, 200, 200, 422, 422]
    async with build_session_factory(client.app.state.engine)() as s:
        stored = (await s.execute(select(AppVersionIcons))).scalars().one()
    assert (stored.family, stored.app_version, stored.icons) == ("apple", "4.2.0", ["Classic"])
    assert stored.first_seen_at == seen.first_seen_at


async def test_a_known_version_s_report_only_updates_its_row(client):
    # An insert there could add back a version another report just retired.
    login = await do_login(client)
    writes: list[str] = []

    def seen(conn, cursor, statement, *args):
        if "app_version_icons" in statement and not statement.lstrip().upper().startswith("SELECT"):
            writes.append(statement.split()[0].upper())

    async def register(icons: list[str]):
        answer = await client.post("/v3/devices/register", headers=bearer(login), json={
            "client_device_id": "iphone-abc", "platform": "ios", "app_version": "4.2.0", "app_icons": icons,
        })
        assert answer.status_code == 200, answer.text

    await register(["Classic"])
    engine = client.app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", seen)
    try:
        await register(["Classic", "Night"])
    finally:
        event.remove(engine, "before_cursor_execute", seen)

    assert writes == ["UPDATE"]


async def test_only_a_phone_app_s_release_number_stores_icons_and_a_family_keeps_its_latest_few(
    client, monkeypatch
):
    from server.app_home import icons as icon_store

    login = await do_login(client)
    monkeypatch.setattr(icon_store, "FAMILY_VERSIONS_MAX", 2)

    async def register(platform: str, version: str):
        answer = await client.post("/v3/devices/register", headers=bearer(login), json={
            "client_device_id": "iphone-abc", "platform": platform, "app_version": version,
            "app_icons": ["Classic"],
        })
        assert answer.status_code == 200, answer.text

    for platform, version in (("watchos", "4.2.0"), ("ios", "4.2.0 "), ("ios", "9.x"), ("ios", "4.2.0"),
                              ("android", "4.2.0-fdroid"), ("ios", "4.3.0"), ("ios", "4.4.0")):
        await register(platform, version)

    async with build_session_factory(client.app.state.engine)() as s:
        stored = {(r.family, r.app_version) for r in (await s.execute(select(AppVersionIcons))).scalars()}
    assert stored == {("apple", "4.3.0"), ("apple", "4.4.0"), ("android", "4.2.0-fdroid")}
