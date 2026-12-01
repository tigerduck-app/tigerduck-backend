"""The Device page's reads (docs/portal/MOCK-SPEC.md 2.7) against the
server's tables: a signed-in device by its `user_devices` id, an app that
never signed in by its registration id, and each one's pushes. In the server
suite for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes import device_page as routes  # noqa: E402
from server.auth.models import PushDelivery, PushJob  # noqa: E402
from server.bulletins.models import Bulletin, BulletinDispatch  # noqa: E402
from server.models import DeviceRegistration  # noqa: E402
from server.sync.models import UserBulletinSubscription  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _request  # noqa: E402
from server.tests.test_portal_student import _student  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)


def _registration(device_id: str, **fields) -> DeviceRegistration:
    return DeviceRegistration(
        device_id=device_id, user_id=f"anon-{device_id}", platform="apple",
        bundle_id="", attrs_type="", apns_env="production", **{"pts_token_hex": "", **fields},
    )


async def _actions(pool) -> list[str]:
    return [r["action"] for r in await pool.fetch("SELECT action FROM admin_audit_log ORDER BY id")]


async def test_a_signed_in_device_shows_with_its_student_and_pushes(pool, db_session):
    user, phone = await _student(db_session)
    job = PushJob(
        user_id=user.id, dedupe_key="custom:r1:1", channel="custom", scenario="custom", fire_at=NOW,
        available_at=NOW, payload={"title": "Hello", "body": "b"}, status="sent",
    )
    db_session.add(job)
    await db_session.flush()
    token = await pool.fetchval("SELECT id FROM device_push_tokens")
    db_session.add(PushDelivery(
        push_job_id=job.id, user_id=user.id, device_id=phone.id, push_token_id=token,
        provider="apns", token_kind="standard", token_hash="h1", status="sent",
        sent_at=NOW - timedelta(hours=1),
    ))
    await db_session.commit()

    shown = await routes.device_detail(str(phone.id), _request(), pool=pool)
    pushes = await routes.device_timeline(str(phone.id), _request(), pool=pool)

    assert (shown["user_id"], shown["device"]["model"]) == (str(user.id), "iPhone17,1")
    assert shown["device"]["switches"]["cloud_sync"] is True
    assert [(e["kind"], e["status"], e["push_job_id"]) for e in pushes["entries"]] == [
        ("push", "Accepted", job.id),
    ]
    assert pushes["next_before"] is None
    assert await _actions(pool) == ["student.view"]


async def test_an_app_that_never_signed_in_shows_its_bulletin_pushes(pool, db_session):
    db_session.add(_registration("anon-1", device_token_hex="ab"))
    sent, pending = (
        Bulletin(external_id=n, source_url=f"https://example.com/{n}", title=title)
        for n, title in (("1", "Library closed"), ("2", "Exam week"))
    )
    db_session.add_all([sent, pending])
    await db_session.flush()
    db_session.add_all([
        BulletinDispatch(bulletin_id=sent.id, device_id="anon-1", status="sent", sent_at=NOW),
        BulletinDispatch(bulletin_id=pending.id, device_id="anon-1", status="pending"),
    ])
    await db_session.commit()

    shown = await routes.device_detail("anon-1", _request(), pool=pool)
    pushes = await routes.device_timeline("anon-1", _request(), pool=pool)

    assert (shown["user_id"], shown["device"]["push_token"]["provider"]) == (None, "apns")
    assert shown["device"]["platform"] == "ios"
    assert (shown["bulletin"]["last_push_at"], shown["bulletin"]["subscriptions"]) == (NOW, 0)
    assert [(e["title"], e["status"]) for e in pushes["entries"]] == [("Library closed", "Accepted")]
    assert await _actions(pool) == ["device.view", "device.view"]


async def test_an_unknown_device_is_not_found(pool, db_session):
    for read in (routes.device_detail, routes.device_timeline):
        with pytest.raises(HTTPException) as raised:
            await read("nobody", _request(), pool=pool)
        assert raised.value.status_code == 404


async def test_a_signed_in_devices_bulletins_are_its_own(pool, db_session):
    user, phone = await _student(db_session)
    # The registration it had before signing in, with its old subscription.
    db_session.add(_registration("C-1", device_token_hex="ab", linked_user_id=user.id))
    db_session.add(UserBulletinSubscription(user_id=user.id, device_id=phone.id, name="Library"))
    job = PushJob(
        user_id=user.id, dedupe_key="bulletin:1:1", channel="bulletin", scenario="bulletin",
        fire_at=NOW, available_at=NOW, payload={"title": "Library closed"}, status="sent",
    )
    db_session.add(job)
    await db_session.flush()
    token = await pool.fetchval("SELECT id FROM device_push_tokens")
    db_session.add(PushDelivery(
        push_job_id=job.id, user_id=user.id, device_id=phone.id, push_token_id=token,
        provider="apns", token_kind="standard", token_hash="h1", status="sent", sent_at=NOW,
    ))
    await db_session.commit()

    shown = await routes.device_detail(str(phone.id), _request(), pool=pool)

    assert shown["bulletin"]["subscriptions"] == 1
    assert shown["bulletin"]["last_push_at"] == NOW


async def test_an_ipad_without_its_delivery_token_shows_none(pool, db_session):
    # A deregistered iPad keeps its push-to-start token, which takes no bulletin.
    db_session.add(_registration("ipad-1", device_class="ipad", pts_token_hex="cd"))
    await db_session.commit()

    shown = await routes.device_detail("ipad-1", _request(), pool=pool)

    assert (shown["device"]["platform"], shown["device"]["push_token"]) == ("ipados", None)
