"""Crash reports from the apps (docs/portal/MOCK-SPEC.md 3.2 and 5.1): the
exception type and top frames only, once per report id, with the account
only when the device signed into it, and kept a year."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import get_args

import pytest
from sqlalchemy import delete, select

from server.auth.models import CRASH_PLATFORMS, CRASH_SOURCES, CrashReport, UserDevice
from server.auth.rate_limit import SlidingWindowLimiter
from server.auth.retention import prune_crash_reports
from server.db import build_session_factory
from server.routes import crashes
from server.routes.crashes import CrashReportIn
from server.tests.test_user_devices_v3 import bearer, do_login

pytestmark = pytest.mark.asyncio(loop_scope="session")

SECRET = "s" * 43


def _report(report_id: str = "report-0001", **changes) -> dict:
    return {
        "client_report_id": report_id,
        "source": "metrickit",
        "platform": "ios",
        "app_version": "4.2.0",
        "app_build": 140,
        "os_version": "27.1",
        "model": "iPhone18,1",
        "exception_type": "EXC_BAD_ACCESS (SIGSEGV)",
        "occurred_at": (datetime.now(UTC) - timedelta(hours=3)).isoformat(),
        "frames": [
            {"image": "libswiftCore.dylib", "offset": 4096},
            {"image": "TigerDuck", "offset": 6699, "build_id": "0A1B2C3D", "in_app": True},
        ],
        **changes,
    }


async def _stored(client) -> list[CrashReport]:
    async with build_session_factory(client.app.state.engine)() as s:
        return list((await s.execute(select(CrashReport).order_by(CrashReport.id))).scalars())


async def _phone(client) -> UserDevice:
    async with build_session_factory(client.app.state.engine)() as s:
        return (await s.execute(select(UserDevice))).scalars().one()


async def test_a_report_is_stored_once_with_an_account_its_device_signed_into(client):
    login = await do_login(client)
    phone = await _phone(client)
    mine = _report("report-0001", user_id=str(phone.user_id))
    stranger = _report("report-0002", user_id=str(uuid.uuid4()))

    first = await client.post("/v4/crashes", headers=bearer(login), json={"reports": [mine, stranger, mine]})
    again = await client.post("/v4/crashes", headers=bearer(login), json={"reports": [mine]})

    assert (first.status_code, again.status_code) == (204, 204)
    rows = await _stored(client)
    assert [(r.client_report_id, r.user_id, r.device_id) for r in rows] == [
        ("report-0001", phone.user_id, phone.id),
        ("report-0002", None, phone.id),
    ]
    assert (rows[0].top_frame, rows[0].app_build, rows[0].symbolicated) == ("TigerDuck + 0x1a2b", "140", False)
    assert rows[0].signature == rows[1].signature and len(rows[0].signature) == 64
    assert rows[0].client_device_id == "iphone-abc"


async def test_a_message_or_reason_is_refused(client):
    login = await do_login(client)

    message = await client.post(
        "/v4/crashes", headers=bearer(login), json={"reports": [_report(message="secret text")]}
    )
    reason = await client.post(
        "/v4/crashes", headers=bearer(login),
        json={"reports": [_report(frames=[{"image": "TigerDuck", "reason": "x"}])]},
    )

    typed = await client.post(
        "/v4/crashes", headers=bearer(login),
        json={"reports": [_report(exception_type="java.lang.IllegalStateException: token abc")]},
    )

    assert (message.status_code, reason.status_code, typed.status_code) == (422, 422, 422)
    assert await _stored(client) == []


async def test_a_signed_out_device_uploads_with_its_secret(client):
    await do_login(client)
    phone = await _phone(client)
    registered = await client.post(
        "/v4/devices/anonymous",
        json={"device_id": "iphone-abc", "platform": "apple", "device_secret": SECRET},
    )
    assert registered.status_code == 200
    body = {"device_id": "iphone-abc", "reports": [_report(user_id=str(phone.user_id))]}

    wrong = await client.post("/v4/crashes/anonymous", json={**body, "device_secret": "t" * 43})
    unknown = await client.post(
        "/v4/crashes/anonymous", json={**body, "device_id": "ipad-never", "device_secret": SECRET}
    )
    right = await client.post("/v4/crashes/anonymous", json={**body, "device_secret": SECRET})

    assert (wrong.status_code, unknown.status_code, right.status_code) == (403, 403, 204)
    assert wrong.json()["error"] == "device_secret_invalid"
    [row] = await _stored(client)
    assert (row.user_id, row.device_id) == (phone.user_id, phone.id)


async def test_uploads_past_the_limit_are_refused(client):
    login = await do_login(client)
    client.app.state.crash_upload_limiter = SlidingWindowLimiter(max_attempts=1, window_seconds=3600)

    allowed = await client.post("/v4/crashes", headers=bearer(login), json={"reports": [_report()]})
    limited = await client.post("/v4/crashes", headers=bearer(login), json={"reports": [_report("report-0002")]})

    assert (allowed.status_code, limited.status_code) == (204, 429)
    assert limited.json()["error"] == "too_many_crash_reports"


async def test_a_device_stores_up_to_its_daily_cap(client, monkeypatch):
    login = await do_login(client)
    monkeypatch.setattr(crashes, "DEVICE_DAILY_MAX", 2)

    first = await client.post(
        "/v4/crashes", headers=bearer(login),
        json={"reports": [_report("report-0001"), _report("report-0002"), _report("report-0003")]},
    )
    full = await client.post("/v4/crashes", headers=bearer(login), json={"reports": [_report("report-0004")]})

    assert (first.status_code, full.status_code) == (204, 429)
    assert [r.client_report_id for r in await _stored(client)] == ["report-0001", "report-0002"]


async def test_a_wrong_secret_spends_no_upload_and_a_gone_device_is_404(client):
    login = await do_login(client)
    await client.post(
        "/v4/devices/anonymous",
        json={"device_id": "iphone-abc", "platform": "apple", "device_secret": SECRET},
    )
    client.app.state.crash_upload_limiter = SlidingWindowLimiter(max_attempts=1, window_seconds=3600)
    body = {"device_id": "iphone-abc", "reports": [_report()]}

    wrong = [await client.post("/v4/crashes/anonymous", json={**body, "device_secret": "t" * 43}) for _ in range(2)]
    right = await client.post("/v4/crashes/anonymous", json={**body, "device_secret": SECRET})
    async with build_session_factory(client.app.state.engine)() as s:
        await s.execute(delete(UserDevice))
        await s.commit()
    gone = await client.post("/v4/crashes", headers=bearer(login), json={"reports": [_report("report-0002")]})

    assert [r.status_code for r in (*wrong, right, gone)] == [403, 403, 204, 404]
    assert gone.json()["error"] == "device_not_found"


async def test_a_report_older_than_a_year_is_dropped_and_purged(client, test_settings):
    login = await do_login(client)
    old = (datetime.now(UTC) - timedelta(days=400)).isoformat()
    future = (datetime.now(UTC) + timedelta(days=2)).isoformat()

    sent = await client.post(
        "/v4/crashes", headers=bearer(login),
        json={"reports": [_report("report-old1", occurred_at=old), _report("report-new1", occurred_at=future)]},
    )
    [kept] = await _stored(client)
    assert (sent.status_code, kept.client_report_id) == (204, "report-new1")
    assert kept.occurred_at <= datetime.now(UTC)

    factory = build_session_factory(client.app.state.engine)
    async with factory() as s:
        row = await s.get(CrashReport, kept.id)
        row.occurred_at = datetime.now(UTC) - timedelta(days=366)
        await s.commit()

    assert await prune_crash_reports(factory, test_settings) == 1
    assert await _stored(client) == []


def test_the_upload_takes_the_stored_sources_and_platforms():
    fields = CrashReportIn.model_fields
    assert get_args(fields["source"].annotation) == CRASH_SOURCES
    assert get_args(fields["platform"].annotation) == CRASH_PLATFORMS
