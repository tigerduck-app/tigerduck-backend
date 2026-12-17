"""`/v4/course-evaluations/rules` and `/reports`: the tables the apps read the
school's evaluation pages by, and the pages they could not read."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text, update

from server.api_v4 import CODES
from server.auth.retention import prune_crash_reports
from server.course_evaluations import reports, rules
from server.course_evaluations.models import CourseEvaluationReport
from server.db import build_session_factory
from server.tests.test_api_v4 import bearer, login

pytestmark = pytest.mark.asyncio(loop_scope="session")

RULES = "/v4/course-evaluations/rules"
# The iOS app's built-in rules (`CourseEvaluationRules.builtIn`), as it first shipped them.
BUILT_IN = Path(__file__).parent / "fixtures" / "course_evaluation_rules_built_in.json"
REPORTS = "/v4/course-evaluations/reports"


def report(page: str = "<html>form</html>", **changes) -> dict:
    return {
        "kind": "form",
        "term": "final",
        "problems": ["no answer form"],
        "page": page,
        "rules_etag": rules.ETAG,
        "platform": "ios",
        "app_version": "4.2.4",
    } | changes


async def stored(client) -> list[CourseEvaluationReport]:
    async with build_session_factory(client.app.state.engine)() as session:
        return list(await session.scalars(select(CourseEvaluationReport).order_by(CourseEvaluationReport.id)))


async def test_the_rules_are_served_without_a_session_and_revalidate(client) -> None:
    response = await client.get(RULES)
    assert response.status_code == 200
    assert response.headers["etag"] == rules.ETAG
    assert response.headers["cache-control"] == "no-cache"
    assert response.json()["schema"] == rules.SCHEMA

    again = await client.get(RULES, headers={"If-None-Match": f"W/{rules.ETAG}"})
    assert again.status_code == 304
    assert again.content == b""


async def test_the_shipped_rules_offer_their_best_options_and_every_section() -> None:
    document = rules.Rules.model_validate_json(rules.BODY)
    assert ["一般課程", "演講性質課程", "實務專題課程", "校外實習課程"] in document.list_.headings
    assert all(option.best in option.options for option in document.form.best_options)
    assert "優" in {option.best for option in document.form.best_options}


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["form"]["best_options"].append({"options": ["好", "壞"], "best": "優"}),
        lambda d: d["list"]["headings"].append(["一般課程"]),
        lambda d: d.update(schema=2),
        lambda d: d["form"].update(text_limit=0),
        lambda d: d.update(outcome={"captcha_words": ["error"]}),
        lambda d: d["form"].pop("layouts"),
        lambda d: d["form"]["layouts"].update(summer=[]),
        lambda d: d.update(schema="1"),
        lambda d: d["form"]["best_checks"].append({"options": ["甲", "其他"], "checked": ["其他"]}),
        lambda d: d["form"]["best_checks"].append({"options": ["甲", "乙"], "checked": ["丙"]}),
        lambda d: d["form"]["best_options"].append(d["form"]["best_options"][0]),
        lambda d: d["form"]["best_options"].append({"options": ["差", "不佳", "可", "良", "優"], "best": "差"}),
        lambda d: d["form"]["best_checks"].extend([
            {"options": ["甲", "乙"], "checked": ["甲"]},
            {"options": ["乙", "甲"], "checked": ["乙"]},
        ]),
        lambda d: d["list"]["withdrawn_notes"].append(""),
    ],
)
async def test_a_document_the_apps_could_not_read_stops_the_backend(tmp_path, change) -> None:
    document = json.loads(rules.BODY)
    change(document)
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(document, ensure_ascii=False))
    with pytest.raises(ValidationError):
        rules.load(path)


async def test_a_scale_shown_the_other_way_round_keeps_its_best_option(tmp_path) -> None:
    document = json.loads(rules.BODY)
    document["form"]["best_options"].append({"options": ["差", "不佳", "可", "良", "優"], "best": "優"})
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(document, ensure_ascii=False))
    assert rules.load(path)[0] == path.read_bytes()


async def test_the_rules_keep_what_the_apps_built_in_copy_holds_them_to() -> None:
    """An app drops a served document that checks fewer attributes than its
    built-in copy, or gives an option set that copy knows, in any order,
    another best answer."""
    served = json.loads(rules.BODY)["form"]
    built_in = json.loads(BUILT_IN.read_text(encoding="utf-8"))["form"]
    assert set(built_in["check_attributes"]) <= set(served["check_attributes"])
    best = {frozenset(option["options"]): option["best"] for option in built_in["best_options"]}
    for option in served["best_options"]:
        assert best.get(frozenset(option["options"]), option["best"]) == option["best"]


async def test_a_report_is_kept_once_per_page(client) -> None:
    session = await login(client)
    first = await client.post(REPORTS, headers=bearer(session), json=report())
    again = await client.post(REPORTS, headers=bearer(session), json=report(problems=["other"]))
    other = await client.post(REPORTS, headers=bearer(session), json=report("<html>list</html>", kind="list"))
    assert (first.status_code, again.status_code, other.status_code) == (204, 204, 204)

    rows = await stored(client)
    assert [(row.kind, row.page, row.problems) for row in rows] == [
        ("form", "<html>form</html>", ["no answer form"]),
        ("list", "<html>list</html>", ["no answer form"]),
    ]
    assert rows[0].rules_etag == rules.ETAG
    assert rows[0].user_id == rows[1].user_id


async def test_another_account_may_send_the_same_page(client) -> None:
    for student_id in ("B11015000", "B11015001"):
        session = await login(client, student_id=student_id, device=f"iphone-{student_id}")
        response = await client.post(REPORTS, headers=bearer(session), json=report())
        assert response.status_code == 204
    assert len(await stored(client)) == 2


async def test_the_twenty_first_page_in_a_day_is_refused(client) -> None:
    session = await login(client)
    for n in range(reports.DAILY_MAX):
        response = await client.post(REPORTS, headers=bearer(session), json=report(f"<p>{n}</p>"))
        assert response.status_code == 204
    refused = await client.post(REPORTS, headers=bearer(session), json=report("<p>one more</p>"))
    assert refused.status_code == 429
    assert refused.json()["error"] == "too_many_evaluation_reports"
    assert "too_many_evaluation_reports" in CODES
    sent_again = await client.post(REPORTS, headers=bearer(session), json=report("<p>0</p>"))
    assert sent_again.status_code == 204

    async with build_session_factory(client.app.state.engine)() as db:
        await db.execute(
            update(CourseEvaluationReport).values(received_at=datetime.now(UTC) - timedelta(days=1, minutes=1))
        )
        await db.commit()
    later = await client.post(REPORTS, headers=bearer(session), json=report("<p>one more</p>"))
    assert later.status_code == 204


async def test_it_needs_a_session(client) -> None:
    response = await client.post(REPORTS, json=report())
    assert response.status_code == 401
    assert await stored(client) == []


@pytest.mark.parametrize(
    "body",
    [
        report(kind="other"),
        report(term="summer"),
        report(platform="web"),
        report(""),
        report("a\x00b"),
        report("x" * (reports.MAX_PAGE_CHARACTERS + 1)),
        report(problems=["line\nbreak"]),
        report(problems=["x"] * 65),
        report(app_version="4.2 beta"),
        report() | {"student_id": "B11015000"},
    ],
)
async def test_a_report_out_of_shape_is_refused(client, body) -> None:
    session = await login(client)
    response = await client.post(REPORTS, headers=bearer(session), json=body)
    assert response.status_code == 422
    assert await stored(client) == []


async def test_reports_go_after_90_days_and_with_the_account(client, test_settings) -> None:
    session = await login(client)
    for page in ("<p>old</p>", "<p>new</p>"):
        await client.post(REPORTS, headers=bearer(session), json=report(page))
    factory = build_session_factory(client.app.state.engine)
    async with factory() as db:
        await db.execute(
            update(CourseEvaluationReport)
            .where(CourseEvaluationReport.page == "<p>old</p>")
            .values(received_at=datetime.now(UTC) - timedelta(days=91))
        )
        await db.commit()

    assert await prune_crash_reports(factory, test_settings) == 1
    [kept] = await stored(client)
    assert kept.page == "<p>new</p>"

    async with factory() as db:
        await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": kept.user_id})
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(CourseEvaluationReport)) == 0
