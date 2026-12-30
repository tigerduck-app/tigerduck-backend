"""What the pipeline delivers of a pen pal push, and to which device."""

from __future__ import annotations

import pytest

from server.push.pipeline import run_push_tick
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
