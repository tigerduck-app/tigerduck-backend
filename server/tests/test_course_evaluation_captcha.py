"""`/v4/course-evaluations/captcha`: which reads of the captcha-ocr service
are trusted, and the 30-day quota per account."""

from __future__ import annotations

import json
import struct
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from server.api_v4 import CODES
from server.course_evaluations import captcha
from server.course_evaluations.captcha import CaptchaReader, trusted_code, weakest_digit
from server.course_evaluations.models import CaptchaRead
from server.db import build_session_factory
from server.tests.conftest import _alembic
from server.tests.test_api_v4 import bearer, login

pytestmark = pytest.mark.asyncio(loop_scope="session")

URL = "/v4/course-evaluations/captcha"
def png(width: int, height: int) -> bytes:
    """The start of a PNG of that size, as far as the size checks read it."""
    header = struct.pack(">II", width, height) + b"\x08\x00\x00\x00\x00"
    return captcha.PNG_SIGNATURE + b"\x00\x00\x00\x0dIHDR" + header + b"\x00" * 64


PNG = png(120, 40)


def frames(text: str, probability: float = 0.99) -> list[list]:
    """CTC frames that spell `text`: blanks between characters, each character
    over two frames."""
    out: list[list] = [["", 1.0]]
    for char in text:
        out += [[char, probability], [char, probability / 2], ["", 1.0]]
    return out


def read(text: str = "4574", confidence: float = 0.99, probability: float = 0.99) -> dict:
    return {"text": text, "confidence": confidence, "frames": frames(text, probability)}


def service(answer, status: int = 200) -> CaptchaReader:
    seen: list[bytes] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/read"
        seen.append(request.content)
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return httpx.Response(status, content=body)

    reader = CaptchaReader("http://captcha-ocr:40003", transport=httpx.MockTransport(handle))
    reader.seen = seen
    return reader


def down(error: type[httpx.TransportError] = httpx.ConnectError) -> CaptchaReader:
    def handle(request: httpx.Request) -> httpx.Response:
        raise error("unreachable", request=request)

    return CaptchaReader("http://captcha-ocr:40003", transport=httpx.MockTransport(handle))


async def reads_of(client, user_id: str) -> int:
    async with build_session_factory(client.app.state.engine)() as session:
        return await session.scalar(
            select(func.count()).select_from(CaptchaRead).where(
                CaptchaRead.user_id == uuid.UUID(user_id)
            )
        )


async def test_weakest_digit_merges_repeated_frames_and_counts_characters() -> None:
    spelled = [("", 0.1), ("4", 0.9), ("4", 0.95), ("", 0.9), ("1", 0.7)]
    assert weakest_digit(spelled, "41") == 0.7
    assert weakest_digit(spelled, "411") == 0.0
    # A label repeated across a blank is two characters.
    assert weakest_digit([("1", 0.99), ("", 1.0), ("1", 0.95)], "11") == 0.95


async def test_only_four_digits_read_with_confidence_are_trusted() -> None:
    assert trusted_code(read()) == "4574"
    assert trusted_code(read(confidence=0.89)) is None
    assert trusted_code(read(probability=0.89)) is None
    assert trusted_code(read(text="457")) is None
    assert trusted_code(read(text="45741")) is None
    assert trusted_code({**read(), "text": "4５74"}) is None
    # Frames that spell fewer characters than the text.
    assert trusted_code({**read(), "frames": frames("457")}) is None
    for broken in (None, [], {}, {**read(), "confidence": float("nan")},
                   {**read(), "frames": [["4"]]}, {**read(), "frames": "4574"},
                   {**read(), "confidence": "0.99"}):
        assert trusted_code(broken) is None


async def test_a_trusted_read_answers_its_code_and_counts(client) -> None:
    session = await login(client)
    reader = service(read())
    client.app.state.captcha_reader = reader

    response = await client.post(
        URL, headers={**bearer(session), "Content-Type": "image/png"}, content=PNG
    )

    assert (response.status_code, response.json()) == (200, {"code": "4574"})
    assert response.headers["cache-control"] == "no-store"
    assert reader.seen == [PNG]
    assert await reads_of(client, session["user"]["id"]) == 1


async def test_an_unsure_read_answers_null_and_still_counts(client) -> None:
    session = await login(client)
    client.app.state.captcha_reader = service(read(probability=0.64))

    response = await client.post(URL, headers=bearer(session), content=PNG)

    assert (response.status_code, response.json()) == (200, {"code": None})
    assert await reads_of(client, session["user"]["id"]) == 1


async def test_an_image_the_service_cannot_decode_is_refused_uncounted(client) -> None:
    session = await login(client)
    client.app.state.captcha_reader = service({"error": "unreadable"}, status=422)

    response = await client.post(URL, headers=bearer(session), content=PNG)

    assert (response.status_code, response.json()["error"]) == (422, "invalid_captcha")
    assert response.headers["cache-control"] == "no-store"
    assert await reads_of(client, session["user"]["id"]) == 0


async def test_a_read_that_times_out_answers_503_and_counts(client) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    session = await login(client)
    client.app.state.captcha_reader = CaptchaReader(
        "http://captcha-ocr:40003", transport=httpx.MockTransport(handle)
    )

    response = await client.post(URL, headers=bearer(session), content=PNG)

    assert (response.status_code, response.json()["error"]) == (503, "captcha_unavailable")
    assert response.headers["cache-control"] == "no-store"
    assert await reads_of(client, session["user"]["id"]) == 1


async def test_a_body_that_is_not_a_small_png_is_refused_uncounted(client) -> None:
    session = await login(client)
    reader = service(read())
    client.app.state.captcha_reader = reader

    for body in (
        b"",
        b"GIF89a" + b"\x00" * 32,
        PNG + b"\x00" * captcha.MAX_IMAGE_BYTES,
        captcha.PNG_SIGNATURE + b"\x00" * 64,
        # Long and thin: ddddocr would scale it to millions of pixels wide.
        png(100_000, 1),
        png(1024, 40),
        png(120, 4),
    ):
        response = await client.post(URL, headers=bearer(session), content=body)
        assert (response.status_code, response.json()) == (
            422, {"error": "invalid_captcha", "message": CODES["invalid_captcha"]}
        )
    assert reader.seen == []
    assert await reads_of(client, session["user"]["id"]) == 0


async def test_a_reader_that_is_down_or_unset_answers_503_uncounted(client) -> None:
    session = await login(client)
    for reader in (
        down(), down(httpx.ConnectTimeout), down(httpx.PoolTimeout),
        service({"error": "x"}, status=500), service(b"not json"), None,
    ):
        client.app.state.captcha_reader = reader
        response = await client.post(URL, headers=bearer(session), content=PNG)
        assert (response.status_code, response.json()["error"]) == (503, "captcha_unavailable")
    assert await reads_of(client, session["user"]["id"]) == 0


async def test_it_needs_a_session(client) -> None:
    client.app.state.captcha_reader = service(read())
    response = await client.post(URL, content=PNG)
    assert response.status_code == 401


async def test_the_twenty_first_read_in_30_days_is_refused(client) -> None:
    me = await login(client)
    other = await login(client, student_id="B11015001", device="other-phone")
    reader = service(read())
    client.app.state.captcha_reader = reader
    user_id = uuid.UUID(me["user"]["id"])
    now = datetime.now(UTC)
    async with build_session_factory(client.app.state.engine)() as session:
        session.add_all(
            [CaptchaRead(user_id=user_id, read_at=now - timedelta(days=29)) for _ in range(19)]
            # Older than the window: deleted, not counted.
            + [CaptchaRead(user_id=user_id, read_at=now - timedelta(days=31)) for _ in range(5)]
        )
        await session.commit()

    last = await client.post(URL, headers=bearer(me), content=PNG)
    refused = await client.post(URL, headers=bearer(me), content=PNG)
    theirs = await client.post(URL, headers=bearer(other), content=PNG)

    assert (last.status_code, last.json()) == (200, {"code": "4574"})
    assert (refused.status_code, refused.json()["error"]) == (429, "too_many_captcha_reads")
    assert refused.headers["cache-control"] == "no-store"
    assert theirs.status_code == 200
    assert len(reader.seen) == 2
    assert await reads_of(client, me["user"]["id"]) == 20


async def test_the_migration_reruns_and_its_downgrade_drops_the_table(migration_db_url) -> None:
    _alembic(migration_db_url, "upgrade", "e9c4a7b2d5f1")
    _alembic(migration_db_url, "stamp", "d2b7f4a9c6e1")
    _alembic(migration_db_url, "upgrade", "e9c4a7b2d5f1")
    _alembic(migration_db_url, "downgrade", "d2b7f4a9c6e1")
    engine = create_async_engine(migration_db_url)
    try:
        async with engine.connect() as conn:
            left = (await conn.execute(text("SELECT to_regclass('captcha_reads')"))).scalar_one()
        assert left is None
    finally:
        await engine.dispose()
