"""Reads a course evaluation captcha for a signed-in student through the
captcha-ocr service (`ocr/serve.py`), and counts each read against the
account."""

from __future__ import annotations

import math
import re
import struct
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import HTTPException, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from server.course_evaluations.models import CaptchaRead

# Reads an account may ask for in `READ_WINDOW`. Filling in every course takes
# one captcha, or up to three when the first reads are not trusted.
READS_PER_WINDOW = 20
READ_WINDOW = timedelta(days=30)
# A read is trusted only at this confidence, overall and for each digit: a
# misread can score high overall with one weak digit (0.985, with 0.64 on it).
MIN_CONFIDENCE = 0.9
MAX_IMAGE_BYTES = 64 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MIN_SIDE = 16
MAX_WIDTH = 1024
MAX_HEIGHT = 512
_TIMEOUT_SECONDS = 5.0
# Namespace ("TDCV") of the per-account read lock, in the two-int4 key form of
# the sign-in lock in server/auth/service.py.
_READ_LOCK = 0x54444356


class CaptchaUnavailable(Exception):
    """The captcha-ocr service did not answer."""


class CaptchaTimedOut(CaptchaUnavailable):
    """The service took the image but did not answer in time; it may still be
    reading it, so the read counts."""


def weakest_digit(frames: Sequence[tuple[str, float]], text: str) -> float:
    """The lowest probability among the characters of `text`, from the
    service's CTC frames: a frame's label repeated in the next frame is one
    character, and the blank label "" separates characters. 0 when the frames
    do not spell as many characters as `text` has."""
    chars: list[float] = []
    previous = ""
    for label, probability in frames:
        if label and label == previous:
            chars[-1] = max(chars[-1], probability)
        elif label:
            chars.append(probability)
        previous = label
    return min(chars) if chars and len(chars) == len(text) else 0.0


def trusted_code(read: object) -> str | None:
    """The four digits the service read, or None when the read is not to be
    trusted or the answer has another shape."""
    if not isinstance(read, dict):
        return None
    text, confidence, frames = read.get("text"), read.get("confidence"), read.get("frames")
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{4}", text):
        return None
    if not isinstance(confidence, int | float) or not math.isfinite(confidence):
        return None
    if not isinstance(frames, list) or not all(
        isinstance(f, list)
        and len(f) == 2
        and isinstance(f[0], str)
        and isinstance(f[1], int | float)
        and math.isfinite(f[1])
        for f in frames
    ):
        return None
    pairs = [(label, float(probability)) for label, probability in frames]
    if confidence < MIN_CONFIDENCE or weakest_digit(pairs, text) < MIN_CONFIDENCE:
        return None
    return text


class CaptchaReader:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url
        self._transport = transport

    async def read(self, image: bytes) -> object:
        """The service's answer, or None for an image it could not decode."""
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=_TIMEOUT_SECONDS, transport=self._transport
            ) as client:
                response = await client.post(
                    "/v1/read", content=image, headers={"Content-Type": "image/png"}
                )
        except (httpx.ConnectTimeout, httpx.PoolTimeout):
            # The image never left: nothing was read.
            raise CaptchaUnavailable from None
        except httpx.TimeoutException:
            raise CaptchaTimedOut from None
        except httpx.HTTPError:
            raise CaptchaUnavailable from None
        if response.status_code == 422:
            return None
        if response.status_code != 200:
            raise CaptchaUnavailable
        try:
            return response.json()
        except ValueError:
            raise CaptchaUnavailable from None


async def read_for(
    session: AsyncSession, user_id: uuid.UUID, image: bytes, reader: CaptchaReader
) -> str | None:
    """Reads `image` for the account, past its reads in the window refused
    with 429. A read the service refused or did not take is not counted."""
    await session.execute(
        select(func.pg_advisory_xact_lock(_READ_LOCK, func.hashtext(str(user_id))))
    )
    now = datetime.now(UTC)
    # shortcut: an account's old reads go only when it reads again, at most
    # READS_PER_WINDOW rows each; a nightly purge would take the rest.
    await session.execute(
        delete(CaptchaRead).where(
            CaptchaRead.user_id == user_id, CaptchaRead.read_at <= now - READ_WINDOW
        )
    )
    reads = await session.scalar(
        select(func.count()).select_from(CaptchaRead).where(CaptchaRead.user_id == user_id)
    )
    if reads >= READS_PER_WINDOW:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_captcha_reads")
    reserved = CaptchaRead(user_id=user_id, read_at=now)
    session.add(reserved)
    await session.flush()
    reserved_id = reserved.id
    # Committed before the read, so neither the lock nor a pooled connection waits on the reader.
    await session.commit()
    try:
        read = await reader.read(image)
    except CaptchaTimedOut:
        raise
    except CaptchaUnavailable:
        await _refund(session, reserved_id)
        raise
    if read is None:
        await _refund(session, reserved_id)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_captcha")
    return trusted_code(read)


async def _refund(session: AsyncSession, read_id: int) -> None:
    await session.execute(delete(CaptchaRead).where(CaptchaRead.id == read_id))
    await session.commit()


def readable_png(image: bytes) -> bool:
    """A PNG no larger than a captcha needs. ddddocr scales an image to 64
    pixels high keeping its shape, so a long thin one would take gigabytes."""
    if len(image) > MAX_IMAGE_BYTES or len(image) < 24 or not image.startswith(PNG_SIGNATURE):
        return False
    if image[12:16] != b"IHDR":
        return False
    width, height = struct.unpack(">II", image[16:24])
    return MIN_SIDE <= height <= MAX_HEIGHT and MIN_SIDE <= width <= MAX_WIDTH and width <= 16 * height
