"""The portal's crash reads (docs/portal/MOCK-SPEC.md 2.8) against the
server's table: the paged list and its facets, the 7-day tiles, one report,
and the Student and Device timelines' crash entries. In the server suite for
the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import get_pool  # noqa: E402
from portal.app.routes import crashes as routes  # noqa: E402
from portal.app.routes import device_page, student  # noqa: E402
from server.auth.models import CrashReport  # noqa: E402
from portal.app import lists  # noqa: E402
from server.models import DeviceRegistration  # noqa: E402
from server.routes.crashes import signature  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _request  # noqa: E402
from server.tests.test_portal_student import _student  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)


def _crash(report_id: str, days_ago: float, *, top: str = "TigerDuck + 0x10", **fields) -> CrashReport:
    exception = fields.pop("exception_type", "EXC_CRASH (SIGABRT)")
    return CrashReport(
        client_device_id=fields.pop("client_device_id", "C-1"), client_report_id=report_id,
        platform=fields.pop("platform", "ios"), app_version=fields.pop("app_version", "4.9.0"),
        app_build="140", os_version="27.1", model="iPhone18,1", source=fields.pop("source", "metrickit"),
        exception_type=exception, top_frame=top, signature=signature(exception, top),
        frames=[{"image": "libsystem_kernel.dylib", "offset": 32}, {"image": "TigerDuck", "offset": 16, "in_app": True}],
        occurred_at=NOW - timedelta(days=days_ago), **fields,
    )


async def test_the_list_pages_filters_and_names_only_an_attributed_student(pool, db_session):
    user, phone = await _student(db_session)
    db_session.add_all([
        _crash("r-1", 1, user_id=user.id, device_id=phone.id),
        _crash("r-2", 2, app_version="4.10.0"),
        _crash("r-3", 3, platform="android", source="uncaught_handler", client_device_id="A-1",
               exception_type="java.lang.IllegalStateException", top="app.tigerduck.Main.run"),
    ])
    await db_session.commit()

    page = await routes.crashes(_request(), pool=pool, per_page=2)
    ios = await routes.crashes(_request(), pool=pool, platform=["ios"], sort="-app_version")

    assert [(c["at"].date(), c["student_id"]) for c in page["items"]] == [
        ((NOW - timedelta(days=1)).date(), "B11000001"),
        ((NOW - timedelta(days=2)).date(), None),
    ]
    assert (page["total"], page["items"][1]["device_id"]) == (3, "C-1")
    assert page["items"][0]["device_id"] == str(phone.id)
    assert {f["value"]: f["count"] for f in page["facets"]["platform"]} == {"ios": 2, "android": 1}
    assert [c["app_version"] for c in ios["items"]] == ["4.10.0", "4.9.0"]
    with pytest.raises(HTTPException) as unknown:
        await routes.crashes(_request(), pool=pool, sort="model")
    assert unknown.value.status_code == 422


async def test_an_exception_type_with_a_comma_filters_as_one_value(pool, db_session, monkeypatch):
    db_session.add_all([
        _crash("r-1", 1, exception_type="Box<A, B>"),
        _crash("r-2", 1, exception_type="Box<A"),
    ])
    await db_session.commit()
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_pool] = lambda: pool

    async def no_audit(*_, **__):
        return None

    monkeypatch.setattr(routes, "audit", no_audit)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://portal") as client:
        page = await client.get("/api/crashes", params={"exception_type": "Box<A, B>"})

    assert [c["exception_type"] for c in page.json()["items"]] == ["Box<A, B>"]


async def test_the_tiles_count_two_weeks_and_a_report_shows_its_frames(pool, db_session):
    db_session.add_all([
        _crash("r-1", 1), _crash("r-2", 2, client_device_id="C-2"), _crash("r-3", 9),
        _crash("r-4", 20, top="TigerDuck + 0x20"),
    ])
    await db_session.commit()
    first = await pool.fetchval("SELECT id FROM crash_reports WHERE client_report_id = 'r-1'")

    tiles = await routes.summary(pool=pool)
    one = await routes.crash(first, _request(), pool=pool)

    assert (tiles["last_7d"], tiles["devices_7d"], tiles["previous_7d"]) == (2, 2, 1)
    assert tiles["top"][0] == {"exception_type": "EXC_CRASH (SIGABRT)", "top_frame": "TigerDuck + 0x10", "count": 2}
    assert one["frames"] == [
        {"index": 0, "image": "libsystem_kernel.dylib", "symbol": "+ 0x20", "location": None},
        {"index": 1, "image": "TigerDuck", "symbol": "+ 0x10", "location": None},
    ]
    assert (one["symbolicated"], one["same_signature"]) == (False, 3)
    with pytest.raises(HTTPException) as missing:
        await routes.crash(first + 100, _request(), pool=pool)
    assert missing.value.status_code == 404


async def test_a_crash_shows_on_its_students_and_its_devices_timeline(pool, db_session):
    user, phone = await _student(db_session)
    db_session.add(DeviceRegistration(
        device_id="C-9", user_id="anon-C-9", platform="ios", pts_token_hex="",
        bundle_id="", attrs_type="", apns_env="production",
    ))
    db_session.add_all([
        _crash("r-1", 1, user_id=user.id, device_id=phone.id),
        _crash("r-2", 2, client_device_id="C-9"),
    ])
    await db_session.commit()

    entries = (await student.timeline(user.id, _request(), pool=pool, kinds="crash"))["entries"]
    on_phone = (await device_page.device_timeline(str(phone.id), _request(), pool=pool))["entries"]
    signed_out = (await device_page.device_timeline("C-9", _request(), pool=pool, kinds="crash"))["entries"]

    crash_id = await pool.fetchval("SELECT id FROM crash_reports WHERE client_report_id = 'r-1'")
    assert [(e["kind"], e["title"], e["detail"], e["link"]["to"]) for e in entries] == [
        ("crash", "EXC_CRASH (SIGABRT)", "TigerDuck + 0x10", f"/crashes?crash={crash_id}"),
    ]
    assert [(e["kind"], e["id"]) for e in on_phone] == [("crash", f"k{crash_id}")]
    assert [e["status"] for e in signed_out] == ["Crashed"]
    page = await student.timeline(user.id, _request(), pool=pool, kinds="crash", before=student.next_cursor(entries))
    assert page["entries"] == []


async def test_a_named_crash_is_a_student_view_and_a_facet_is_capped(pool, db_session, monkeypatch):
    user, phone = await _student(db_session)
    db_session.add_all([
        _crash("r-1", 1, user_id=user.id, device_id=phone.id), _crash("r-2", 1, app_version="4.10.0"),
    ])
    await db_session.commit()
    named = await pool.fetchval("SELECT id FROM crash_reports WHERE client_report_id = 'r-1'")
    monkeypatch.setattr(lists, "FACET_MAX", 1)

    await routes.crash(named, _request(), pool=pool)
    page = await routes.crashes(_request(), pool=pool)

    viewed = await pool.fetch("SELECT action FROM admin_audit_log WHERE target_user_id = $1", user.id)
    assert [r["action"] for r in viewed] == ["student.view"]
    assert len(page["facets"]["app_version"]) == 1
