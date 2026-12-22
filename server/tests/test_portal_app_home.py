"""The portal's Home page (docs/portal/MOCK-SPEC.md 2.12 and 5.1) against the
server's tables: each 422 and 409, the versions and the icons they ship, and
an audit row for every write. In the server suite for the reason
test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes import app_home as routes  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _request  # noqa: E402
from server.tests.test_portal_student import _student  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

RULE = {
    "enabled": True, "start": "22:00", "end": "02:00", "weekdays": [6, 7], "date_from": None,
    "date_to": None, "family": None, "min_version": None, "weight": 20,
    "text_zh": "夜深了", "text_en": "Late night",
}


@pytest.mark.parametrize("change", [
    {"start": "25:00"},
    {"text_zh": " "},
    {"text_zh": "字" * 25},
    {"text_en": "e" * 49},
    {"text_en": "Hi {name}"},
    {"text_zh": "<b>"},
    {"weight": 0},
    {"weight": 101},
    {"date_from": "2026-12-02", "date_to": "2026-12-01"},
    {"date_from": "2026-02-30"},
    {"family": "windows"},
    {"min_version": "4.2.0"},
    {"family": "apple", "min_version": "4." + "1" * 40},
    {"weekdays": [0]},
])
def test_a_bad_rule_is_refused(change):
    with pytest.raises(ValidationError):
        routes.GreetingBody.model_validate({**RULE, **change})


async def test_rules_are_written_and_audited_and_an_unknown_one_is_404(pool):
    created = await routes.create_greeting(routes.GreetingBody.model_validate(RULE), _request(), pool=pool)
    flipped = await routes.update_greeting(
        created["id"], routes.GreetingBody.model_validate({**RULE, "enabled": False}), _request(), pool=pool
    )
    deleted = await routes.delete_greeting(created["id"], _request(), pool=pool)

    assert (created["start"], created["end"], created["weekdays"]) == ("22:00", "02:00", [6, 7])
    assert flipped["enabled"] is False and deleted == {"deleted": created["id"]}
    for write in (routes.update_greeting, routes.delete_greeting):
        args = (created["id"], routes.GreetingBody.model_validate(RULE)) if write is routes.update_greeting else (created["id"],)
        with pytest.raises(HTTPException) as missing:
            await write(*args, _request(), pool=pool)
        assert missing.value.status_code == 404
    actions = [r["action"] for r in await pool.fetch("SELECT action FROM admin_audit_log ORDER BY id")]
    assert actions == ["home.greeting.create", "home.greeting.update", "home.greeting.delete"]


async def test_the_icon_order_takes_only_shipped_icons_and_the_latest_load(pool, db_session):
    await _student(db_session)
    await pool.execute(
        "INSERT INTO app_version_icons (family, app_version, icons) VALUES ('apple', '4.1.0', '{Classic,Night}')"
    )
    home = await routes.app_home(pool=pool)

    loaded = home["updated_at"]

    async def refused(order: list[str]) -> int:
        with pytest.raises(HTTPException) as raised:
            await routes.set_icon_order(
                routes.IconOrderBody(order=order, expected_updated_at=loaded), _request(), pool=pool
            )
        return raised.value.status_code

    unknown, too_many = await refused(["Neon"]), await refused([f"I{i}" for i in range(11)])
    saved = await routes.set_icon_order(
        routes.IconOrderBody(order=["Night", "Classic", "Night"], expected_updated_at=loaded),
        _request(), pool=pool,
    )
    stale = await refused(["Classic"])

    assert home["versions"] == [
        {"family": "apple", "app_version": "4.1.0", "platforms": {"ios": 1}, "icons": ["Classic", "Night"]},
    ]
    assert home["floors"] == {"apple": "4.2.0", "android": "4.1.1"}
    assert (unknown, too_many, stale) == (422, 422, 409)
    assert (saved["icon_order"], saved["updated_by"]) == (["Night", "Classic"], "ops@example.com")


async def test_the_snow_switch_is_stored_stamped_and_audited(pool):
    loaded = await routes.app_home(pool=pool)
    on = await routes.set_snow(routes.SnowBody(snow=True), _request(), pool=pool)
    off = await routes.set_snow(routes.SnowBody(snow=False), _request(), pool=pool)

    assert (loaded["snow"], on["snow"], off["snow"]) == (False, True, False)
    assert on["updated_by"] == "ops@example.com" and on["updated_at"] != loaded["updated_at"]
    with pytest.raises(ValidationError):
        routes.SnowBody.model_validate({"snow": True, "extra": 1})
    actions = [r["action"] for r in await pool.fetch("SELECT action FROM admin_audit_log ORDER BY id")]
    assert actions == ["home.snow", "home.snow"]

