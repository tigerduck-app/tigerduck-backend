"""Which feeds need a session, and what a session is served
(tigerduck-app openspec `feed-access`): the course change and bulletin GETs
while `feeds_require_session` is off and on, the course change POST that
names its courses, and bulletin pushes going only to a session."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from server import state_cache
from server.academic_calendar.models import SemesterTerm
from server.auth.tokens import decode_access_token, issue_access_token
from server.db import build_session_factory
from server.feed_access import KEY
from server.routes.academic_calendar import MAX_LISTED_COURSES
from server.system_settings import SystemSetting
from server.tests.test_app_minimums import _login, _minimum
from server.tests.test_bulletin_dispatcher import _bulletin
from server.tests.test_course_changes_feed import _change, _seed, _term_1151
from server.tests.test_settings_api import bearer, do_login

pytestmark = pytest.mark.asyncio(loop_scope="session")

CHANGES = "/v4/calendar/course-changes"
GETS = (CHANGES, "/v4/bulletins", "/v4/bulletins/taxonomy", "/v4/bulletins/1")


async def _require_session(session, on: bool = True) -> None:
    await session.merge(SystemSetting(key=KEY, value={"on": on}))
    await session.commit()


async def _enforce(client) -> None:
    async with build_session_factory(client.app.state.engine)() as session:
        await _require_session(session)


async def _two_courses_changed(client) -> None:
    await _term_1151(client)
    await _seed(
        client,
        _change(date(2026, 11, 5)),
        _change(date(2026, 11, 9), course_no="EE2005701"),
    )


async def _ask(client, login: dict | None, **body):
    return await client.post(
        CHANGES, json={"term": "1151", **body}, headers=bearer(login) if login else {}
    )


# Before enforcement


async def test_a_released_app_gets_the_whole_term_without_a_session(client) -> None:
    await _two_courses_changed(client)

    response = await client.get(CHANGES, params={"term": "1151"})

    assert response.status_code == 200
    assert {c["course_no"] for c in response.json()["changes"]} == {"CS2001301", "EE2005701"}
    assert response.headers["cache-control"] == "public, max-age=300"


async def test_a_released_app_that_sends_its_session_gets_the_whole_term(client) -> None:
    await _two_courses_changed(client)
    login = await do_login(client)

    response = await client.get(CHANGES, params={"term": "1151"}, headers=bearer(login))

    assert response.status_code == 200
    assert len(response.json()["changes"]) == 2


@pytest.mark.parametrize("path", GETS)
async def test_a_bad_session_is_refused_not_served_as_none(client, path) -> None:
    await _term_1151(client)

    response = await client.get(path, headers={"Authorization": "Bearer not-a-token"})

    assert response.status_code == 401


@pytest.mark.parametrize("path", GETS[:3])
async def test_both_answers_vary_by_authorization(client, path) -> None:
    await _term_1151(client)
    login = await do_login(client)

    without = await client.get(path)
    with_session = await client.get(path, headers=bearer(login))

    assert without.status_code == with_session.status_code == 200
    assert without.headers["vary"] == with_session.headers["vary"] == "Authorization"


async def test_a_not_modified_answer_varies_by_authorization_too(client) -> None:
    await _two_courses_changed(client)
    first = await client.get(CHANGES, params={"term": "1151"})

    again = await client.get(
        CHANGES, params={"term": "1151"}, headers={"If-None-Match": first.headers["etag"]}
    )

    assert again.status_code == 304
    assert again.headers["vary"] == "Authorization"


async def test_a_token_that_ran_out_is_refused_before_enforcement(client) -> None:
    await _term_1151(client)
    login = await do_login(client)
    secret = client.app.state.settings.auth_jwt_secret
    claims = decode_access_token(secret, login["access_token"])
    ran_out = issue_access_token(
        secret,
        user_id=claims.user_id,
        session_id=claims.session_id,
        device_id=claims.device_id,
        ttl_seconds=60,
        now=datetime.now(UTC) - timedelta(hours=1),
    )

    response = await client.get(
        CHANGES, params={"term": "1151"}, headers={"Authorization": f"Bearer {ran_out}"}
    )

    assert response.status_code == 401


async def test_a_bulletin_varies_by_authorization(client) -> None:
    async with build_session_factory(client.app.state.engine)() as session:
        bulletin = _bulletin("910001")
        session.add(bulletin)
        await session.commit()
        path = f"/v4/bulletins/{bulletin.id}"

    response = await client.get(path)

    assert response.status_code == 200
    assert response.headers["vary"] == "Authorization"


async def test_an_app_below_its_minimum_is_refused_with_its_session(client, db_session) -> None:
    await _minimum(db_session, "apple", "4.1.0")
    headers = await _login(client, version="4.0.3")

    feed = await client.get("/v4/bulletins", headers=headers)
    asked = await client.post(CHANGES, json={"courses": []}, headers=headers)

    assert (feed.status_code, asked.status_code) == (410, 410)


async def test_a_stored_value_of_another_shape_leaves_the_feeds_open(client) -> None:
    await _term_1151(client)
    async with build_session_factory(client.app.state.engine)() as session:
        session.add(SystemSetting(key=KEY, value=["on"]))
        await session.commit()

    response = await client.get(CHANGES, params={"term": "1151"})

    assert response.status_code == 200


# Under enforcement


async def test_the_setting_reaches_a_worker_once_its_cache_runs_out(client, monkeypatch) -> None:
    await _term_1151(client)
    assert (await client.get(CHANGES, params={"term": "1151"})).status_code == 200

    await _enforce(client)
    held = await client.get(CHANGES, params={"term": "1151"})
    monkeypatch.setattr(state_cache, "CACHE_SECONDS", 0.0)
    read_again = await client.get(CHANGES, params={"term": "1151"})

    assert (held.status_code, read_again.status_code) == (200, 401)


@pytest.mark.parametrize("path", GETS)
async def test_enforced_feeds_refuse_a_request_without_a_session(client, path) -> None:
    await _two_courses_changed(client)
    await _enforce(client)

    response = await client.get(path)

    assert response.status_code == 401
    assert response.json()["error"] == "missing_bearer_token"
    assert response.headers["vary"] == "Authorization"


@pytest.mark.parametrize("prefix", ["/v3", "/v4"])
async def test_enforcement_holds_on_every_api_version(client, prefix) -> None:
    await _term_1151(client)
    await _enforce(client)

    assert (await client.get(f"{prefix}/calendar/course-changes")).status_code == 401
    assert (await client.get(f"{prefix}/bulletins")).status_code == 401


async def test_the_academic_calendar_stays_open_under_enforcement(client) -> None:
    await _term_1151(client)
    await _enforce(client)

    assert (await client.get("/v4/calendar/semesters")).status_code == 200


async def test_enforced_bulletins_answer_a_session(client) -> None:
    login = await do_login(client)
    await _enforce(client)

    response = await client.get("/v4/bulletins", headers=bearer(login))

    assert response.status_code == 200


async def test_the_whole_term_lists_nothing_to_a_session_under_enforcement(client) -> None:
    await _two_courses_changed(client)
    login = await do_login(client)
    await _enforce(client)

    response = await client.get(CHANGES, params={"term": "1151"}, headers=bearer(login))

    assert response.status_code == 200
    assert response.json() == {"term": "1151", "changes": []}
    assert response.headers["cache-control"] == "private, no-store"


# Asking by course


@pytest.mark.parametrize("enforced", [False, True])
async def test_asking_by_course_needs_a_session_in_both_states(client, enforced) -> None:
    await _two_courses_changed(client)
    if enforced:
        await _enforce(client)

    response = await _ask(client, None, courses=["CS2001301"])

    assert response.status_code == 401


async def test_asking_by_course_needs_a_session_on_v3_too(client) -> None:
    response = await client.post("/v3/calendar/course-changes", json={"courses": []})

    assert response.status_code == 401


async def test_a_course_number_longer_than_any_is_refused(client) -> None:
    login = await do_login(client)

    response = await _ask(client, login, courses=["C" * 65])

    assert response.status_code == 422


@pytest.mark.parametrize("path", ["/v3/calendar/course-changes", CHANGES])
async def test_a_session_gets_the_changes_of_the_courses_it_lists(client, path) -> None:
    await _two_courses_changed(client)
    login = await do_login(client)

    response = await client.post(
        path,
        json={"term": "1151", "courses": ["CS2001301", "ZZ0000000"]},
        headers=bearer(login),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["term"] == "1151"
    assert body["unchanged"] is False
    assert [c["course_no"] for c in body["changes"]] == ["CS2001301"]
    assert response.headers["cache-control"] == "private, no-store"


async def test_an_empty_list_gets_no_change(client) -> None:
    await _two_courses_changed(client)
    login = await do_login(client)

    response = await _ask(client, login, courses=[])

    assert response.status_code == 200
    assert response.json()["changes"] == []


async def test_a_session_without_synced_courses_is_answered_like_any_other(client) -> None:
    """The backend holds no course of a student whose course sync is off;
    what is listed decides, not what is held."""
    await _two_courses_changed(client)
    login = await do_login(client)

    response = await _ask(client, login, courses=["EE2005701"])

    assert [c["course_no"] for c in response.json()["changes"]] == ["EE2005701"]


async def test_the_current_term_answers_when_none_is_named(client) -> None:
    today = datetime.now(UTC).date()
    await _seed(
        client,
        SemesterTerm(
            code="1999", start_date=today - timedelta(days=10), end_date=today + timedelta(days=10)
        ),
    )
    login = await do_login(client)

    response = await client.post(CHANGES, json={"courses": ["CS2001301"]}, headers=bearer(login))

    assert response.status_code == 200
    assert response.json()["term"] == "1999"


async def test_an_unknown_term_is_not_found(client) -> None:
    login = await do_login(client)

    response = await client.post(
        CHANGES, json={"term": "0999", "courses": []}, headers=bearer(login)
    )

    assert response.status_code == 404
    assert response.json()["error"] == "term_not_found"


async def test_more_courses_than_the_limit_are_refused(client) -> None:
    await _term_1151(client)
    login = await do_login(client)
    courses = [f"CS{n:07d}" for n in range(MAX_LISTED_COURSES + 1)]

    over = await _ask(client, login, courses=courses)
    at = await _ask(client, login, courses=courses[:-1])

    assert over.status_code == 400
    assert over.json() == {
        "error": "too_many_courses",
        "message": "The request lists more courses than one request may.",
    }
    assert at.status_code == 200


async def test_the_version_a_client_holds_is_answered_unchanged(client) -> None:
    await _two_courses_changed(client)
    login = await do_login(client)
    first = (await _ask(client, login, courses=["CS2001301"])).json()

    again = (await _ask(client, login, courses=["CS2001301"], version=first["version"])).json()

    assert again == {"term": "1151", "version": first["version"], "unchanged": True, "changes": []}


async def test_a_longer_list_is_answered_in_full(client) -> None:
    await _two_courses_changed(client)
    login = await do_login(client)
    first = (await _ask(client, login, courses=["CS2001301"])).json()

    longer = (
        await _ask(client, login, courses=["CS2001301", "EE2005701"], version=first["version"])
    ).json()

    assert longer["unchanged"] is False
    assert {c["course_no"] for c in longer["changes"]} == {"CS2001301", "EE2005701"}
    assert longer["version"] != first["version"]


async def test_other_kinds_are_answered_in_full(client) -> None:
    await _term_1151(client)
    await _seed(
        client,
        _change(date(2026, 11, 5), kind="assessment", note_zh="期中考", note_en="Midterm exam"),
    )
    login = await do_login(client)
    as_note = (await _ask(client, login, courses=["CS2001301"])).json()

    listed = (
        await _ask(
            client, login, courses=["CS2001301"], kinds=["assessment"], version=as_note["version"]
        )
    ).json()

    assert as_note["changes"][0]["kind"] == "note"
    assert listed["unchanged"] is False
    assert listed["changes"][0]["kind"] == "assessment"


async def test_an_edit_changes_the_version(client) -> None:
    await _two_courses_changed(client)
    login = await do_login(client)
    first = (await _ask(client, login, courses=["CS2001301"])).json()
    await _seed(client, _change(date(2026, 11, 19)))

    after = (await _ask(client, login, courses=["CS2001301"], version=first["version"])).json()

    assert after["unchanged"] is False
    assert len(after["changes"]) == 2


