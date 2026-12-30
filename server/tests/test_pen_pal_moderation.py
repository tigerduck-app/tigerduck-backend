"""What operators do with pen pal reports: the portal's route, the alert's
gauge and the yearly purge, against the server's tables."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException
from sqlalchemy import select, text

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes import pen_pal_reports as portal  # noqa: E402
from server.db import build_session_factory  # noqa: E402
from server.pen_pals.models import (  # noqa: E402
    PenPalLink,
    PenPalReceived,
    PenPalReport,
    PenPalRequestPush,
    PenPalSent,
    PenPalSuspension,
)
from server.pen_pals.retention import prune_pen_pals  # noqa: E402
from server.tests.test_pen_pal_codes import ASK, pair, post, three  # noqa: E402
from server.tests.test_pen_pal_requests import A, B, NOBODY, PEN_PALS, db, link, refused, send  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _audit, _request  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

COLLECTOR = (
    Path(__file__).resolve().parents[2]
    / "monitoring" / "sql-exporter" / "collectors" / "pen_pals.collector.yml"
)


async def reported(client) -> tuple[dict, dict]:
    """A reports B, who asked them; returns both."""
    a, b, _ = await three(client)
    await post(client, ASK, b, await link(client, a))
    body = {"student_id": B, "reason": "harassment", "details": "一直傳請求"}
    assert (await client.post(f"{PEN_PALS}/reports", headers=a, json=body)).status_code == 204
    return a, b


async def waiting(client) -> int:
    (gauge,) = yaml.safe_load(COLLECTOR.read_text())["metrics"]
    async with db(client) as session:
        return await session.scalar(text(gauge["query"]))


async def test_a_suspension_stops_new_pen_pals_until_it_is_lifted(client, pool) -> None:  # noqa: F811
    _, b = await reported(client)
    (report,) = (await portal.reports(_request(), pool))["waiting"]
    assert (report["reporter"]["student_id"], report["reported"]["student_id"]) == (A, B)
    assert (str(report["reported"]["user_id"]), report["reports"], report["suspended"]) == (b["x-user"], 1, False)
    assert await waiting(client) == 1

    answer = portal.Answer(outcome="suspended", reason="Repeated requests")
    await portal.answer_report(report["id"], answer, _request(), pool)

    assert refused(await send(client, b, NOBODY)) == (409, "suspended")
    assert await waiting(client) == 0
    page = await portal.reports(_request(), pool)
    assert (page["waiting"], page["handled"][0]["outcome"]) == ([], "suspended")
    (suspension,) = page["suspended"]
    with pytest.raises(HTTPException) as again:
        await portal.answer_report(report["id"], answer, _request(), pool)
    assert again.value.status_code == 409

    lift = portal.Lift(reason="Appeal accepted")
    await portal.lift_suspension(suspension["id"], lift, _request(), pool)

    assert (await send(client, b, NOBODY)).status_code == 200
    assert (await portal.reports(_request(), pool))["suspended"] == []
    with pytest.raises(HTTPException) as lifted:
        await portal.lift_suspension(suspension["id"], lift, _request(), pool)
    assert lifted.value.status_code == 409


async def test_a_dismissed_report_suspends_nobody_and_the_audit_names_no_student_id(client, pool) -> None:  # noqa: F811
    _, b = await reported(client)
    (report,) = (await portal.reports(_request(), pool))["waiting"]

    await portal.answer_report(
        report["id"], portal.Answer(outcome="dismissed", reason="No rule broken"), _request(), pool
    )

    assert (await send(client, b, NOBODY)).status_code == 200
    async with pool.acquire() as conn:
        (row,) = await conn.fetch("SELECT * FROM admin_audit_log WHERE action = 'pen_pal_report.dismissed'")
    assert str(row["target_user_id"]) == b["x-user"]
    assert A not in row["detail"] and B not in row["detail"]


async def test_a_suspension_of_a_deleted_account_is_kept_a_year_from_then(client, pool) -> None:  # noqa: F811
    await reported(client)
    (report,) = (await portal.reports(_request(), pool))["waiting"]
    async with db(client) as session:
        await session.execute(text("DELETE FROM users WHERE student_id = :id"), {"id": B})
        await session.commit()

    await portal.answer_report(
        report["id"], portal.Answer(outcome="suspended", reason="Repeated requests"), _request(), pool
    )

    async with db(client) as session:
        assert await session.scalar(select(PenPalSuspension.account_deleted_at)) is not None


async def test_a_report_keeps_no_character_the_database_refuses(client) -> None:
    a, b, _ = await three(client)
    await pair(client, a, b)

    answer = await client.post(
        f"{PEN_PALS}/reports", headers=a, json={"student_id": B, "reason": "other", "details": "a\x00b", "block": False}
    )

    assert answer.status_code == 204, answer.text
    async with db(client) as session:
        assert await session.scalar(select(PenPalReport.details)) == "ab"


async def test_the_purge_keeps_what_still_counts(client, test_settings) -> None:
    a, b, _ = await three(client)
    await pair(client, a, b)
    now = datetime.now(UTC)
    old, year = now - timedelta(days=31), now - timedelta(days=366)
    stands = now + timedelta(days=1)
    async with db(client) as session:
        session.add_all(
            [
                PenPalSent(sender=A, target="GONE", via="student_id", sent_at=old, expires_at=old),
                PenPalSent(sender=A, target="KEPT", via="student_id", sent_at=now, expires_at=stands),
                PenPalReceived(sender="GONE", target=A, received_at=old, expires_at=old),
                PenPalReceived(sender="KEPT", target=A, received_at=now, expires_at=stands),
                PenPalRequestPush(sender="GONE", target=A, at=old),
                PenPalRequestPush(sender="KEPT", target=A, at=now),
                PenPalLink(code="GONE", student_id=A, reset_at=old),
                PenPalLink(code="KEPT", student_id=A, reset_at=now),
                PenPalReport(reporter=A, reported="GONE", reason="other", created_at=year),
                PenPalReport(reporter=A, reported="KEPT", reason="other", created_at=old),
                PenPalSuspension(student_id="GONE", by="op", lifted_at=year),
                PenPalSuspension(student_id="GONE", by="op", account_deleted_at=year),
                PenPalSuspension(student_id="KEPT", by="op", since=year),
                # Signed in again since: the suspension holds.
                PenPalSuspension(student_id=B, by="op", account_deleted_at=year),
            ]
        )
        await session.commit()

    deleted = await prune_pen_pals(build_session_factory(client.app.state.engine), test_settings)

    assert deleted == 7
    async with db(client) as session:
        left = {
            column.table.name: sorted((await session.scalars(select(column))).all())
            for column in (
                PenPalSent.target, PenPalReceived.sender, PenPalRequestPush.sender,
                PenPalLink.code, PenPalReport.reported, PenPalSuspension.student_id,
            )
        }
    assert left.pop("pen_pal_suspensions") == [B, "KEPT"]
    assert all(rows == ["KEPT"] for rows in left.values()), left
