"""Rollout flags: what `GET /v4/me/flags` answers each student, and the
portal page that sets them, against the server's tables."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes import feature_flags as portal  # noqa: E402
from server import state_cache  # noqa: E402
from server.auth.models import User  # noqa: E402
from server.feature_flags import DEFAULTS, OFF, PREFIX, Rollout, in_rollout  # noqa: E402
from server.system_settings import SystemSetting  # noqa: E402
from server.tests.test_api_v4 import bearer, login  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _audit, _request  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

FLAGS = "/v4/me/flags"


async def _store(db_session, key: str, value: object) -> None:
    await db_session.merge(SystemSetting(key=PREFIX + key, value=value))
    await db_session.commit()


def _put(enabled: bool, percent: int, was: str | None = None) -> portal.FlagPut:
    return portal.FlagPut(enabled=enabled, percent=percent, was=was, reason="Start the rollout")


async def test_a_flag_without_a_row_answers_its_default(client) -> None:
    answer = await client.get(FLAGS, headers=bearer(await login(client)))

    assert answer.json() == {"flags": {"moodle_reports": False, "background_cache": False}}
    assert answer.headers["cache-control"] == "private, no-cache"


async def test_the_flags_need_a_session(client) -> None:
    assert (await client.get(FLAGS)).status_code == 401


async def test_an_unchanged_answer_is_a_304_and_a_changed_one_is_not(
    client, db_session, monkeypatch
) -> None:
    monkeypatch.setattr(state_cache, "CACHE_SECONDS", 0)
    headers = bearer(await login(client))
    first = await client.get(FLAGS, headers=headers)
    headers["If-None-Match"] = first.headers["etag"]

    unchanged = await client.get(FLAGS, headers=headers)
    await _store(db_session, "moodle_reports", {"enabled": True, "percent": 100})
    changed = await client.get(FLAGS, headers=headers)

    assert (unchanged.status_code, unchanged.headers["etag"]) == (304, first.headers["etag"])
    assert (changed.status_code, changed.json()["flags"]["moodle_reports"]) == (200, True)


async def test_two_students_get_their_own_answers(client, db_session) -> None:
    sessions = {}
    for n in range(12):
        signed_in = await login(client, student_id=f"B110150{n:02}")
        user_id = await db_session.scalar(select(User.id).where(User.student_id == f"B110150{n:02}"))
        sessions[user_id] = bearer(signed_in)

    def expected(percent: int) -> dict:
        share = Rollout(enabled=True, percent=percent)
        return {user: in_rollout("moodle_reports", share, user) for user in sessions}

    percent = next(p for p in range(101) if len(set(expected(p).values())) == 2)
    await _store(db_session, "moodle_reports", {"enabled": True, "percent": percent})
    answers = {
        user: (await client.get(FLAGS, headers=headers)).json()["flags"]["moodle_reports"]
        for user, headers in sessions.items()
    }
    assert answers == expected(percent)


@pytest.mark.parametrize(
    "value",
    [["on"], {}, {"enabled": True}, {"enabled": 1, "percent": 100}, {"enabled": True, "percent": True}, {"enabled": True, "percent": 150}],
)
async def test_a_row_that_cannot_be_read_is_off(
    client, db_session, pool, monkeypatch, value
) -> None:
    on = Rollout(enabled=True, percent=100)
    monkeypatch.setitem(DEFAULTS, "moodle_reports", on)
    monkeypatch.setitem(portal.FLAGS, "moodle_reports", ("Moodle reports", on))
    await _store(db_session, "moodle_reports", value)

    answer = await client.get(FLAGS, headers=bearer(await login(client)))
    shown = (await portal.feature_flags(pool=pool))["flags"][0]

    assert answer.json()["flags"]["moodle_reports"] is False
    assert (shown["key"], shown["enabled"]) == ("moodle_reports", False)


async def test_a_share_is_that_part_of_the_students_and_grows_without_losing_one() -> None:
    students = [uuid.UUID(int=n) for n in range(4000)]

    def share(key: str, percent: int) -> set[uuid.UUID]:
        return {s for s in students if in_rollout(key, Rollout(True, percent), s)}

    half = share("moodle_reports", 50)
    assert 1850 < len(half) < 2150
    assert share("moodle_reports", 20) < half < share("moodle_reports", 80)
    assert half != share("moodle_usage", 50)
    assert (len(share("moodle_reports", 0)), len(share("moodle_reports", 100))) == (0, 4000)
    assert not any(in_rollout("moodle_reports", OFF, s) for s in students)


async def test_the_portal_lists_the_flags_and_defaults_the_server_has() -> None:
    assert portal.PREFIX == PREFIX
    assert {k: (d.enabled, d.percent) for k, (_, d) in portal.FLAGS.items()} == {
        k: (d.enabled, d.percent) for k, d in DEFAULTS.items()
    }


async def test_the_portal_sets_a_flag_the_students_then_get(client, pool) -> None:
    unset = (await portal.feature_flags(pool=pool))["flags"][0]
    saved = await portal.set_feature_flag(
        "moodle_reports", _put(True, 100), _request("lead"), pool=pool
    )

    listed = {f["key"]: f for f in (await portal.feature_flags(pool=pool))["flags"]}
    answer = await client.get(FLAGS, headers=bearer(await login(client)))

    assert (saved["enabled"], saved["percent"]) == (True, 100)
    assert listed["moodle_reports"] == saved
    assert unset["updated_at"] is None
    assert answer.json()["flags"]["moodle_reports"] is True
    assert [a for a in await _audit(pool) if a[0] == "feature_flag.set"] == [
        (
            "feature_flag.set",
            {"flag": "moodle_reports", "enabled": True, "percent": 100, "reason": "Start the rollout"},
        )
    ]


async def test_a_save_from_a_stale_page_or_of_an_unknown_flag_is_refused(pool) -> None:
    """The page was loaded before a flag was turned on and off again."""
    on = await portal.set_feature_flag("moodle_reports", _put(True, 100), _request(), pool=pool)
    await portal.set_feature_flag(
        "moodle_reports", _put(False, 100, was=on["updated_at"].isoformat()), _request(), pool=pool
    )

    with pytest.raises(HTTPException) as stale:
        await portal.set_feature_flag("moodle_reports", _put(True, 100), _request(), pool=pool)
    with pytest.raises(HTTPException) as unknown:
        await portal.set_feature_flag("moodle_other", _put(True, 100), _request(), pool=pool)

    assert (stale.value.status_code, unknown.value.status_code) == (409, 404)
    flags = {f["key"]: f["enabled"] for f in (await portal.feature_flags(pool=pool))["flags"]}
    assert flags["moodle_reports"] is False


@pytest.mark.parametrize("percent", [-1, 101, 12.5, True, "50"])
async def test_a_share_is_a_whole_percent(percent) -> None:
    with pytest.raises(ValidationError):
        _put(True, percent)
