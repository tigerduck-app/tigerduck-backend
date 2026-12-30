"""A student's persistent pen pal link: one open code, and those they reset,
which still answer a student who asked with them."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.rate_limit import SlidingWindowLimiter
from server.pen_pals import pairings
from server.pen_pals.models import PenPalLink

#: In capitals, so that a QR code of it takes the smaller alphanumeric mode.
LINK = "HTTPS://SHARE.TIGERDUCK.APP/PENPAL/"
#: Crockford's base32: no I, L, O or U to misread.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_LENGTH = 26


def new_code() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))


def count_attempt(limiter: SlidingWindowLimiter, user_id: uuid.UUID) -> None:
    key = str(user_id)
    if not limiter.allow(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_pen_pal_codes")
    limiter.record(key)


async def find(session: AsyncSession, code: str) -> PenPalLink | None:
    """The persistent link of a code, reset or not."""
    return await session.get(PenPalLink, code.strip().upper(), populate_existing=True)


async def show(session: AsyncSession, user_id: uuid.UUID, *, reset: bool = False) -> dict:
    """The student's open link, made on the first read; with `reset`, a new
    one, after which the old code takes no request. Requests stay."""
    me = await pairings.user(session, user_id)
    await pairings.lock(session, me.student_id)
    refused = await pairings.own_refusal(session, me)
    if refused is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, refused)
    link = await session.scalar(
        select(PenPalLink).where(PenPalLink.student_id == me.student_id, PenPalLink.reset_at.is_(None))
    )
    if link is not None and reset:
        link.reset_at = datetime.now(UTC)
        await session.flush()
        link = None
    if link is None:
        link = PenPalLink(code=new_code(), student_id=me.student_id)
        session.add(link)
        await session.flush()
    return {"code": link.code, "link": LINK + link.code, "student": pairings.shown(me)}
