"""`/v4/app-icons`: the app's icons for websites, without a sign-in (docs/api-v4.md)."""

from __future__ import annotations

from pathlib import Path

import pytest

from server import state_cache
from server.app_home.models import HomeSettings
from server.db import build_session_factory
from server.routes.app_icons import ICONS

pytestmark = pytest.mark.asyncio(loop_scope="session")

PREVIEWS = Path(__file__).resolve().parents[2] / "portal" / "web" / "src" / "assets" / "app-icons"


async def _order(client, *names: str) -> None:
    async with build_session_factory(client.app.state.engine)() as s:
        await s.merge(HomeSettings(id=1, icon_order=list(names)))
        await s.commit()


@pytest.fixture(autouse=True)
def uncached(monkeypatch):
    monkeypatch.setattr(state_cache, "CACHE_SECONDS", 0.0)


async def test_the_default_is_the_first_of_the_portals_order_drawn_here(client):
    before = await client.get("/v4/app-icons")
    await _order(client, "NotDrawnYet", "Naihu", "TigerDuck")
    after = await client.get("/v4/app-icons")
    default = await client.get("/v4/app-icons/default/rounded.png")
    named = await client.get("/v4/app-icons/Naihu/rounded.png")

    assert before.json() == {"default": "TigerDuck", "icons": ICONS}
    assert after.json()["default"] == "Naihu"
    assert (default.status_code, default.content == named.content) == (200, True)


async def test_each_icon_comes_cut_and_in_full_for_any_website(client):
    for name in ICONS:
        rounded, full = [await client.get(f"/v4/app-icons/{name}/{v}.png") for v in ("rounded", "full")]
        for answer in (rounded, full):
            assert (answer.status_code, answer.headers["content-type"]) == (200, "image/png")
            assert answer.content.startswith(b"\x89PNG")
            assert answer.headers["access-control-allow-origin"] == "*"
        assert rounded.content != full.content


async def test_a_new_default_changes_the_etag(client):
    await _order(client, "Naihu")
    first = await client.get("/v4/app-icons/default/full.png")
    held = {"If-None-Match": first.headers["etag"]}
    same = await client.get("/v4/app-icons/default/full.png", headers=held)
    await _order(client, "TigerDuck")
    changed = await client.get("/v4/app-icons/default/full.png", headers=held)

    assert (same.status_code, changed.status_code) == (304, 200)
    assert changed.headers["etag"] != first.headers["etag"]


@pytest.mark.parametrize("path", ["Night/rounded.png", "Naihu/dark.png", "..%2F..%2Fsecrets/rounded.png"])
async def test_only_the_drawn_pictures_are_served(client, path):
    answer = await client.get(f"/v4/app-icons/{path}")

    assert answer.status_code == 404


async def test_a_website_can_read_that_an_icon_is_not_there(client):
    answer = await client.get("/v4/app-icons/Night/rounded.png")

    assert (answer.json()["error"], answer.headers["access-control-allow-origin"]) == ("app_icon_not_found", "*")


async def test_every_icon_the_portal_previews_is_drawn():
    assert ICONS == sorted(p.stem for p in PREVIEWS.glob("*.png") if not p.stem.endswith("-dark"))
