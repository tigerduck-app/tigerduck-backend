"""What the pipeline delivers of a pen pal push, and to which device."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from server.auth.models import PushDelivery, User, UserDevice
from server.push.pipeline import run_push_tick
from server.push.apns_client import SendResult
from server.tests.test_push_pipeline import ScriptedSender, _job, _setup_user_device_token, _worker

pytestmark = pytest.mark.asyncio(loop_scope="session")

ASKED = {"kind": "pen_pal_request", "name": "王小明"}
SEVERAL = {"kind": "pen_pal_request"}
PAIRED = {"kind": "pen_pal_paired", "pairing_id": "7b1f", "name": "陳怡君"}


async def delivered(db_session, engine, settings, payload: dict, *, wanted: bool | None, locale: str) -> list[dict]:
    user, device, _ = await _setup_user_device_token(db_session)
    device.pen_pal_push_enabled, device.locale = wanted, locale
    db_session.add(_job(user, scenario=payload["kind"], payload=payload))
    await db_session.commit()
    apple = ScriptedSender()
    await run_push_tick(_worker(engine, settings, apple=apple))
    return [request.message for request in apple.requests]


@pytest.mark.parametrize(
    ("payload", "locale", "title", "body"),
    [
        (ASKED, "zh-Hant", "筆友", "王小明想加你為筆友"),
        (ASKED, "en", "Pen pals", "王小明 wants to be your pen pal"),
        (SEVERAL, "zh-Hant", "筆友", "你有新的筆友請求"),
        (PAIRED, "zh-Hant", "筆友", "你和陳怡君成為筆友了"),
    ],
)
async def test_a_device_reads_it_in_its_language(
    db_session, prepared_engine, test_settings, payload, locale, title, body
) -> None:
    (sent,) = await delivered(db_session, prepared_engine, test_settings, payload, wanted=True, locale=locale)

    assert (sent["aps"]["alert"]["title"], sent["aps"]["alert"]["body"]) == (title, body)
    assert sent["kind"] == payload["kind"]
    assert sent.get("pairing_id") == payload.get("pairing_id")
    assert "name" not in sent


@pytest.mark.parametrize("wanted", [None, False])
async def test_a_device_that_did_not_turn_it_on_gets_none(db_session, prepared_engine, test_settings, wanted) -> None:
    assert await delivered(db_session, prepared_engine, test_settings, ASKED, wanted=wanted, locale="en") == []


@pytest.mark.parametrize(("change", "reason"), [("account", "token_gone"), ("switch", "turned_off")])
async def test_a_retry_stops_for_a_phone_that_changed_hands_or_turned_them_off(
    db_session, prepared_engine, test_settings, change, reason
) -> None:
    user, device, token = await _setup_user_device_token(db_session)
    device.pen_pal_push_enabled = True
    job = _job(user, scenario=ASKED["kind"], payload=ASKED)
    other = User(student_id="B11300002")
    db_session.add_all([job, other])
    await db_session.commit()
    apple = ScriptedSender([SendResult(success=False, status="UNKNOWN", description="blip")])
    worker = _worker(prepared_engine, test_settings, apple=apple)
    await run_push_tick(worker)
    assert len(apple.requests) == 1

    if change == "account":
        theirs = UserDevice(user_id=other.id, client_device_id="dev-2", platform="ios", pen_pal_push_enabled=True)
        db_session.add(theirs)
        await db_session.flush()
        token.device_id = theirs.id
    else:
        device.pen_pal_push_enabled = False
    past = datetime.now(UTC) - timedelta(minutes=5)
    await db_session.refresh(job)
    job.available_at = past
    delivery = await db_session.scalar(select(PushDelivery).where(PushDelivery.push_job_id == job.id))
    delivery.next_retry_at = past
    await db_session.commit()
    await run_push_tick(worker)

    assert len(apple.requests) == 1
    await db_session.refresh(delivery)
    assert (delivery.status, delivery.failure_code) == ("skipped", reason)
