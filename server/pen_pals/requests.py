"""Requests to become pen pals by a persistent link or by student ID, and the
blocks and reports that answer one.

What a sender sees (`PenPalSent`) and what a target sees (`PenPalReceived`)
are apart, so a refusal or a block never shows on the sender's side, and a
request by student ID is answered alike whether or not the ID has an account.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import structlog
from fastapi import HTTPException, status
from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.models import User
from server.auth.rate_limit import SlidingWindowLimiter
from server.pen_pals import pairings, pushes
from server.pen_pals.links import count_attempt, find
from server.pen_pals.models import PenPalBlock, PenPalLink, PenPalReceived, PenPalReport, PenPalSent

logger = structlog.get_logger(__name__)

LINK, STUDENT_ID = "link", "student_id"
#: How long a request stands, by the way it was sent.
LIFE = {LINK: timedelta(days=30), STUDENT_ID: timedelta(days=7)}
#: Requests by student ID a student may have unanswered at once.
MAX_BY_STUDENT_ID = 5
#: Requests a student may send in an hour, both ways together.
SENDS = 30
SEND_WINDOW_SECONDS = 3600
MAX_REPORTS_A_DAY = 20


def _conflict(code: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, code)


async def _sent(session: AsyncSession, sender: str, target: str, now: datetime) -> PenPalSent | None:
    """The sender's request to the target, unless it expired."""
    row = await session.get(PenPalSent, (sender, target), populate_existing=True)
    return row if row is not None and row.expires_at > now else None


async def _received(session: AsyncSession, target: str, sender: str) -> PenPalReceived | None:
    return await session.scalar(
        select(PenPalReceived).where(PenPalReceived.target == target, PenPalReceived.sender == sender)
    )


async def _refusal(session: AsyncSession, me: User, target: str, them: User | None) -> str | None:
    """Why `me` cannot become the target's pen pal, of what `me` may know."""
    refused = await pairings.own_refusal(session, me)
    if refused is not None:
        return refused
    if me.student_id == target:
        return "own_code"
    if them is not None and await pairings.between(session, me.id, them.id) is not None:
        return "already_pen_pals"
    if await pairings.blocks(session, me.student_id, target):
        return "blocked_by_me"
    if await pairings.count(session, me.id) >= pairings.MAX_PEN_PALS:
        return "pen_pal_limit"
    return None


async def _takes(session: AsyncSession, them: User | None, sender: str) -> bool:
    """Whether the other student can become `sender`'s pen pal, which only an
    accept of their own request may tell."""
    return (
        them is not None
        and not await pairings.suspended(session, them.student_id)
        and not await pairings.blocks(session, them.student_id, sender)
        and await pairings.count(session, them.id) < pairings.MAX_PEN_PALS
    )


async def _pair(session: AsyncSession, me: User, them: User) -> dict:
    pairing = await pairings.pair(session, me.id, them.id, acted=me.id)
    await pushes.paired(session, them, me, pairing.id, datetime.now(UTC))
    logger.info("pen_pals.paired", pairing_id=str(pairing.id))
    return await pairings.one(session, me.id, pairing.id)


async def send(
    session: AsyncSession, user_id: uuid.UUID, target: str, via: str, sends: SlidingWindowLimiter
) -> dict:
    """Asks the target to pair, or pairs the two at once when the target has
    asked already. The answer is `asked` whatever became of the request."""
    me = await pairings.user(session, user_id)
    await pairings.lock(session, me.student_id, target)
    now = datetime.now(UTC)
    them = await pairings.account(session, target)
    refused = await _refusal(session, me, target, them)
    if refused is not None:
        raise _conflict(refused)
    if not sends.allow(str(user_id)):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_pen_pal_requests")
    if await _sent(session, target, me.student_id, now) is not None and await _takes(session, them, me.student_id):
        sends.record(str(user_id))
        return {"status": "paired", "pen_pal": await _pair(session, me, them)}
    standing = await _sent(session, me.student_id, target, now)
    if via == STUDENT_ID and standing is None:
        by_id = select(func.count()).where(
            PenPalSent.sender == me.student_id, PenPalSent.via == STUDENT_ID, PenPalSent.expires_at > now
        )
        if await session.scalar(by_id) >= MAX_BY_STUDENT_ID:
            raise _conflict("request_limit")
    sends.record(str(user_id))
    # An ID after the link stays the link's request.
    if via == LINK or standing is None or standing.via == STUDENT_ID:
        row = {
            "via": via,
            "target_name": them.display_name if via == LINK and them is not None else None,
            "sent_at": now,
            "expires_at": now + LIFE[via],
        }
        await session.execute(
            insert(PenPalSent)
            .values(sender=me.student_id, target=target, **row)
            .on_conflict_do_update(index_elements=[PenPalSent.sender, PenPalSent.target], set_=row)
        )
    if via == LINK and them is not None:
        await _arrive(session, me, them, now)
    return {"status": "asked", "pen_pal": None}


async def _arrive(session: AsyncSession, me: User, them: User, now: datetime) -> None:
    """Puts a request by link in the target's list, under a new id, unless the
    target takes none from the sender. An unanswered one there stays, and
    stands as long as the sender's."""
    if await pairings.suspended(session, them.student_id) or await pairings.blocks(
        session, them.student_id, me.student_id
    ):
        return
    row = await _received(session, them.student_id, me.student_id)
    if row is not None:
        if row.expires_at > now and not row.withdrawn:
            row.expires_at = now + LIFE[LINK]
            return
        await session.delete(row)
        await session.flush()
    row = PenPalReceived(
        target=them.student_id,
        sender=me.student_id,
        sender_name=me.display_name,
        received_at=now,
        expires_at=now + LIFE[LINK],
    )
    session.add(row)
    await session.flush()
    await pushes.requested(session, them, me, row.id, now)


async def accept(session: AsyncSession, user_id: uuid.UUID, request_id: uuid.UUID) -> dict:
    """Pairs the student with the one who sent this very request."""
    me = await pairings.user(session, user_id)
    mine = select(PenPalReceived).where(PenPalReceived.id == request_id, PenPalReceived.target == me.student_id)
    found = await session.scalar(mine)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "request_not_found")
    sender = found.sender
    await pairings.lock(session, me.student_id, sender)
    now = datetime.now(UTC)
    row = await session.scalar(mine.execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "request_not_found")
    them = await pairings.account(session, sender)
    refused = await _refusal(session, me, sender, them)
    if refused is not None:
        raise _conflict(refused)
    asked = await _sent(session, sender, me.student_id, now)
    if row.withdrawn or row.expires_at <= now or asked is None or asked.via != LINK:
        raise _conflict("request_gone")
    if not await _takes(session, them, me.student_id):
        raise _conflict("request_unavailable")
    return await _pair(session, me, them)


async def refuse(session: AsyncSession, user_id: uuid.UUID, sender: str, *, block: bool) -> None:
    """Takes the sender's request out of the student's list."""
    me = await pairings.user(session, user_id)
    await pairings.lock(session, me.student_id, sender)
    row = await _received(session, me.student_id, sender)
    if block:
        await _block(session, me, sender, row.sender_name if row is not None else None)
    elif row is not None:
        await session.delete(row)


async def withdraw(session: AsyncSession, user_id: uuid.UUID, target: str) -> None:
    """Takes the student's own request back. The target, who was told who
    asked, keeps it as withdrawn. Never ends a pairing."""
    me = await pairings.user(session, user_id)
    await pairings.lock(session, me.student_id, target)
    await _take_back(session, me.student_id, target)


async def _take_back(session: AsyncSession, sender: str, target: str) -> None:
    await session.execute(delete(PenPalSent).where(PenPalSent.sender == sender, PenPalSent.target == target))
    await session.execute(
        update(PenPalReceived)
        .where(PenPalReceived.sender == sender, PenPalReceived.target == target)
        .values(withdrawn=True)
    )


async def listed(session: AsyncSession, user_id: uuid.UUID) -> dict:
    """The requests the student received and sent, newest first."""
    me = await pairings.user(session, user_id)
    now = datetime.now(UTC)
    received = await session.execute(
        select(PenPalReceived, User.moodle_user_id)
        .outerjoin(User, and_(User.student_id == PenPalReceived.sender, User.deleted_at.is_(None)))
        .where(PenPalReceived.target == me.student_id, PenPalReceived.expires_at > now)
        .order_by(PenPalReceived.received_at.desc(), PenPalReceived.sender)
    )
    sent = await session.execute(
        select(PenPalSent, User.moodle_user_id)
        .outerjoin(
            User,
            and_(User.student_id == PenPalSent.target, User.deleted_at.is_(None), PenPalSent.via == LINK),
        )
        .where(PenPalSent.sender == me.student_id, PenPalSent.expires_at > now)
        .order_by(PenPalSent.sent_at.desc(), PenPalSent.target)
    )
    return {
        "received": [
            {
                "id": str(row.id),
                "student_id": row.sender,
                "name": row.sender_name,
                "moodle_user_id": moodle_user_id,
                "received_at": row.received_at.isoformat(),
                "withdrawn": row.withdrawn,
            }
            for row, moodle_user_id in received
        ],
        "sent": [
            {
                "student_id": row.target,
                "name": row.target_name,
                "moodle_user_id": moodle_user_id,
                "via": row.via,
                "sent_at": row.sent_at.isoformat(),
            }
            for row, moodle_user_id in sent
        ],
    }


async def waiting(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    """The received requests the student has yet to answer. Ids, as a count stays the
    same when one is withdrawn and another arrives."""
    found = await session.scalars(
        select(PenPalReceived.id)
        .join(User, User.student_id == PenPalReceived.target)
        .where(User.id == user_id, PenPalReceived.expires_at > datetime.now(UTC), PenPalReceived.withdrawn.is_(False))
        .order_by(PenPalReceived.received_at.desc(), PenPalReceived.sender)
    )
    return [str(id) for id in found]


# Persistent links on the one-time codes' routes, which released apps use.


async def open_to_all(session: AsyncSession, link: PenPalLink) -> bool:
    """Whether anyone may ask with the link."""
    return (
        link.reset_at is None
        and await pairings.account(session, link.student_id) is not None
        and not await pairings.suspended(session, link.student_id)
    )


def _link_body(state: str, expires_at: datetime, owner: dict, pen_pal: dict | None = None) -> dict:
    return {
        "status": state,
        "persistent": True,
        "expires_at": expires_at.isoformat(),
        "student": owner,
        "pen_pal": pen_pal,
    }


async def look(session: AsyncSession, user_id: uuid.UUID, link: PenPalLink, limiter: SlidingWindowLimiter) -> dict:
    """Who a persistent link is from, and whether the caller has asked them or
    is their pen pal. An app that waits reads it every 2 seconds, so only a
    look by neither counts as an attempt."""
    me = await pairings.user(session, user_id)
    if link.student_id == me.student_id:
        raise _conflict("own_code")
    now = datetime.now(UTC)
    them = await pairings.account(session, link.student_id)
    if them is not None:
        pairing = await pairings.between(session, me.id, them.id)
        if pairing is not None:
            pen_pal = await pairings.one(session, me.id, pairing)
            return _link_body("paired", now + LIFE[LINK], pairings.shown(them), pen_pal)
        asked = await _sent(session, me.student_id, link.student_id, now)
        if asked is not None and asked.via == LINK:
            return _link_body("asked", asked.expires_at, pairings.shown(them))
    count_attempt(limiter, user_id)
    if not await open_to_all(session, link):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "code_not_found")
    return _link_body("waiting", now + LIFE[LINK], pairings.shown(them))


async def ask(
    session: AsyncSession,
    user_id: uuid.UUID,
    link: PenPalLink,
    limiter: SlidingWindowLimiter,
    sends: SlidingWindowLimiter,
) -> dict:
    """Sends the link's owner a request. Always answers `asked`, as a
    one-time code does; the next look tells of a pairing."""
    count_attempt(limiter, user_id)
    me = await pairings.user(session, user_id)
    await pairings.lock(session, me.student_id, link.student_id)
    # Read again: the owner may have reset it or left while the call waited.
    link = await find(session, link.code)
    if link is None or not await open_to_all(session, link):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "code_not_found")
    await send(session, user_id, link.student_id, LINK, sends)
    them = await pairings.account(session, link.student_id)
    return _link_body("asked", datetime.now(UTC) + LIFE[LINK], pairings.shown(them))


async def _block(session: AsyncSession, me: User, other: str, name: str | None) -> None:
    """Ends what the two have and lets nothing more of the other through. The
    caller holds both locks. The student's own request reads as withdrawn to
    the other, whose own one goes on reading as sent. A student whose account
    was deleted while the call waited for the locks blocks nobody."""
    still = await pairings.account(session, me.student_id)
    if still is None or still.id != me.id:
        return
    them = await pairings.account(session, other)
    pairing = None if them is None else await pairings.between(session, me.id, them.id)
    if pairing is not None:
        await pairings.end(session, pairing)
    await _take_back(session, me.student_id, other)
    await session.execute(
        delete(PenPalReceived).where(PenPalReceived.target == me.student_id, PenPalReceived.sender == other)
    )
    await session.execute(
        insert(PenPalBlock)
        .values(blocker=me.student_id, blocked=other, blocked_name=name)
        .on_conflict_do_nothing()
    )


async def remove(session: AsyncSession, user_id: uuid.UUID, pairing_id: uuid.UUID, *, block: bool) -> None:
    """Ends one of the student's pairings. One that ended and one that is
    someone else's are left alone alike."""
    students = await pairings.find(session, pairing_id) or ()
    if user_id not in students:
        return
    if not block:
        await pairings.end(session, pairing_id)
        return
    me, them = [await session.get(User, i) for i in sorted(students, key=lambda i: i != user_id)]
    if me is None or them is None:
        return
    await pairings.lock(session, me.student_id, them.student_id)
    # The block stands also when the other student ended the pairing or left meanwhile.
    await _block(session, me, them.student_id, them.display_name)


async def blocked(session: AsyncSession, user_id: uuid.UUID) -> list[dict]:
    me = await pairings.user(session, user_id)
    rows = await session.scalars(
        select(PenPalBlock)
        .where(PenPalBlock.blocker == me.student_id)
        .order_by(PenPalBlock.created_at.desc(), PenPalBlock.blocked)
    )
    return [
        {"student_id": row.blocked, "name": row.blocked_name, "blocked_at": row.created_at.isoformat()} for row in rows
    ]


async def unblock(session: AsyncSession, user_id: uuid.UUID, other: str) -> None:
    me = await pairings.user(session, user_id)
    await pairings.lock(session, me.student_id, other)
    await session.execute(
        delete(PenPalBlock).where(PenPalBlock.blocker == me.student_id, PenPalBlock.blocked == other)
    )


async def report(
    session: AsyncSession, user_id: uuid.UUID, other: str, reason: str, details: str, *, block: bool
) -> None:
    """Files a report of a student who asked the reporter or is their pen
    pal. It refuses the request; only a block ends a pairing."""
    me = await pairings.user(session, user_id)
    await pairings.lock(session, me.student_id, other)
    now = datetime.now(UTC)
    row = await _received(session, me.student_id, other)
    them = await pairings.account(session, other)
    paired = them is not None and await pairings.between(session, me.id, them.id) is not None
    if row is None and not paired:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "student_not_found")
    today = select(func.count()).where(
        PenPalReport.reporter == me.student_id, PenPalReport.created_at > now - timedelta(days=1)
    )
    if await session.scalar(today) >= MAX_REPORTS_A_DAY:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_pen_pal_reports")
    name = them.display_name if paired else row.sender_name
    session.add(
        PenPalReport(
            reporter=me.student_id, reporter_name=me.display_name,
            reported=other, reported_name=name, reason=reason, details=details,
        )
    )
    if block:
        await _block(session, me, other, name)
    elif row is not None:
        await session.delete(row)
    logger.info("pen_pals.reported", reason=reason, blocked=block)
