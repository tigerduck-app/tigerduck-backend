"""Pairing codes: the one-time code a student shows, the single request it
takes, and what each of the two reads of it."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import structlog
from fastapi import HTTPException, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.auth.models import User
from server.auth.rate_limit import SlidingWindowLimiter
from server.config import Settings
from server.db import delete_in_batches
from server.pen_pals import links, pairings, requests
from server.pen_pals.links import LINK, count_attempt, new_code
from server.pen_pals.models import PenPalCode

logger = structlog.get_logger(__name__)

#: How long a code can be asked with and accepted.
CODE_LIFE = timedelta(minutes=10)
#: How long a request stands after it was made or its requester last read it.
REQUEST_LIFE = timedelta(seconds=10)
#: How long a code's row answers its two students after it was issued, so a
#: read just after the code's life, or a retry, still learns how it ended.
ANSWERED_FOR = timedelta(hours=1)
#: The nightly purge deletes rows this long after they expired.
RETENTION_DAYS = 1

#: Looks and asks one student may make in a minute with codes that are not
#: their own, so a code cannot be found by guessing.
CODE_ATTEMPTS = 10
CODE_ATTEMPT_WINDOW_SECONDS = 60
#: Reads of a code's owner without a session, per caller's address. A campus
#: shares few addresses, and a code cannot be guessed, so this bounds load.
PUBLIC_READS = 60
PUBLIC_READ_WINDOW_SECONDS = 60

# "TDPP"; the two-int4 form cannot collide with the one-bigint locks used elsewhere.
_ISSUE_LOCK = 0x54445050

_LIVE = ("waiting", "asked")


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def _conflict(code: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, code)


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "code_not_found")


def _stands(row: PenPalCode, now: datetime) -> bool:
    """Whether the request `row` took is still there."""
    if row.state != "asked" or row.expires_at <= now:
        return False
    return (row.requester_read_at or row.asked_at) + REQUEST_LIFE > now


def _spend_a_request_that_ended(row: PenPalCode, now: datetime) -> None:
    if row.state == "asked" and not _stands(row, now):
        row.state = "spent"


def _answered(now: datetime):
    return PenPalCode.created_at > now - ANSWERED_FOR


async def _by_code(session: AsyncSession, code: str) -> tuple[PenPalCode | None, datetime]:
    """The code's row, locked, and the time once the lock was had: a call that
    waited for the row judges and extends a request by the time it got there."""
    row = (
        await session.execute(
            select(PenPalCode)
            .where(PenPalCode.code_hash == _hash(code), _answered(datetime.now(UTC)))
            .with_for_update()
        )
    ).scalar_one_or_none()
    return row, datetime.now(UTC)


async def _own(session: AsyncSession, owner: uuid.UUID, code_id: uuid.UUID) -> tuple[PenPalCode, datetime]:
    """The owner's code, as `_by_code` returns one."""
    row = (
        await session.execute(
            select(PenPalCode)
            .where(PenPalCode.id == code_id, PenPalCode.owner_user_id == owner, _answered(datetime.now(UTC)))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        raise _not_found()
    return row, datetime.now(UTC)


async def _student(session: AsyncSession, user_id: uuid.UUID) -> dict:
    return pairings.shown(await pairings.user(session, user_id))


def _body(row: PenPalCode, state: str, *, student: dict | None = None, pen_pal: dict | None = None) -> dict:
    return {"status": state, "expires_at": row.expires_at.isoformat(), "student": student, "pen_pal": pen_pal}


async def issue(session: AsyncSession, owner: uuid.UUID) -> dict:
    """A new code for `owner`, ending every earlier one of theirs."""
    # One issue per student at a time, so two cannot each leave a live code.
    await session.execute(select(func.pg_advisory_xact_lock(_ISSUE_LOCK, func.hashtext(str(owner)))))
    # A code nobody asked with answers no one once it is replaced, so a student
    # who asks for code after code leaves one row, not one each.
    await session.execute(
        delete(PenPalCode).where(PenPalCode.owner_user_id == owner, PenPalCode.requester_user_id.is_(None))
    )
    await session.execute(
        update(PenPalCode)
        .where(PenPalCode.owner_user_id == owner, PenPalCode.state.in_(_LIVE))
        .values(state="spent")
    )
    # Counted after the earlier codes ended: an accept of one of them has
    # committed its pairing by now.
    refused = await pairings.own_refusal(session, await pairings.user(session, owner))
    if refused is not None:
        raise _conflict(refused)
    if await pairings.count(session, owner) >= pairings.MAX_PEN_PALS:
        raise _conflict("pen_pal_limit")
    code = new_code()
    row = PenPalCode(code_hash=_hash(code), owner_user_id=owner, expires_at=datetime.now(UTC) + CODE_LIFE)
    session.add(row)
    await session.flush()
    return {"id": str(row.id), "code": code, "link": LINK + code, "expires_at": row.expires_at.isoformat()}


async def read_own(session: AsyncSession, owner: uuid.UUID, code_id: uuid.UUID) -> dict:
    """What became of the owner's code: `waiting`, `asked` with who asks,
    `paired` with the pen pal unless that pairing has ended, or `gone`."""
    row, now = await _own(session, owner, code_id)
    if row.state == "paired":
        return _body(row, "paired", pen_pal=await pairings.one(session, owner, row.pairing_id))
    if row.state == "waiting" and row.expires_at > now:
        return _body(row, "waiting")
    if not _stands(row, now):
        _spend_a_request_that_ended(row, now)
        return _body(row, "gone")
    # A request is shown from its requester's first read of the outcome: one that
    # reached the backend after its own withdrawal is never read.
    if row.requester_read_at is None:
        return _body(row, "waiting")
    return _body(row, "asked", student=await _student(session, row.requester_user_id))


async def take_back(session: AsyncSession, owner: uuid.UUID, code_id: uuid.UUID) -> None:
    """The owner takes the code back or refuses its request; a code that has
    paired stays as it is."""
    row, _ = await _own(session, owner, code_id)
    if row.state in _LIVE:
        row.state = "spent"


async def accept(session: AsyncSession, owner: uuid.UUID, code_id: uuid.UUID) -> dict | str:
    """Pairs the owner with the student who asked and returns the pen pal.

    Returns the error code instead when the refusal has to be kept: a
    raised error would roll back the code it spent.
    """
    asked_by = await session.scalar(
        select(PenPalCode.requester_user_id).where(PenPalCode.id == code_id, PenPalCode.owner_user_id == owner)
    )
    if asked_by is not None:
        await pairings.lock_students(session, owner, asked_by)
    row, now = await _own(session, owner, code_id)
    if row.state == "paired":
        pen_pal = await pairings.one(session, owner, row.pairing_id)
        if pen_pal is None:
            raise _conflict("request_gone")
        return pen_pal
    if row.expires_at <= now:
        raise _not_found()
    requester = row.requester_user_id
    if not _stands(row, now) or row.requester_read_at is None or requester != asked_by:
        _spend_a_request_that_ended(row, now)
        return "request_gone"
    refused = await pairings.refusal(session, owner, requester)
    if refused is None and await _blocks(session, requester, owner):
        refused = "pen_pal_unavailable"
    if refused is not None:
        row.state = "spent"
        return refused
    pairing = await pairings.pair(session, owner, requester)
    row.state = "paired"
    row.pairing_id = pairing.id
    logger.info("pen_pals.paired", pairing_id=str(pairing.id))
    return await pairings.one(session, owner, pairing.id)


async def _blocks(session: AsyncSession, blocker: uuid.UUID, blocked: uuid.UUID) -> bool:
    who, whom = await pairings.user(session, blocker), await pairings.user(session, blocked)
    return await pairings.blocks(session, who.student_id, whom.student_id)


async def _lock_with_owner(session: AsyncSession, user_id: uuid.UUID, code: str) -> None:
    """Both students' locks, before the code's row."""
    owner = await session.scalar(select(PenPalCode.owner_user_id).where(PenPalCode.code_hash == _hash(code)))
    if owner is not None:
        await pairings.lock_students(session, user_id, owner)


async def _outcome(session: AsyncSession, row: PenPalCode, requester: uuid.UUID, now: datetime) -> dict:
    """What the student who asked reads: `asked`, `paired` or `refused`.
    `paired` comes without a pen pal once that pairing has ended."""
    if row.state == "paired":
        return _body(row, "paired", pen_pal=await pairings.one(session, requester, row.pairing_id))
    if _stands(row, now):
        # Never read for one the owner blocked: the owner is shown nothing,
        # and the request lapses as one nobody answered.
        if not await _blocks(session, row.owner_user_id, requester):
            row.requester_read_at = now
        return _body(row, "asked")
    _spend_a_request_that_ended(row, now)
    return _body(row, "refused")


async def look(session: AsyncSession, user_id: uuid.UUID, code: str, limiter: SlidingWindowLimiter) -> dict:
    """Who a live code is from; for the student who asked with it, what
    became of the request, which also keeps the request standing."""
    link = await links.find(session, code)
    if link is not None:
        return await requests.look(session, user_id, link, limiter)
    row, now = await _by_code(session, code)
    if row is not None and row.requester_user_id == user_id:
        return await _outcome(session, row, user_id, now)
    if row is not None and row.owner_user_id == user_id:
        raise _conflict("own_code")
    count_attempt(limiter, user_id)
    if row is None or row.state != "waiting" or row.expires_at <= now:
        raise _not_found()
    return _body(row, "waiting", student=await _student(session, row.owner_user_id))


async def inviter(session: AsyncSession, code: str, address: str, limiter: SlidingWindowLimiter) -> dict:
    """Who a live code is from, for the page its link opens in a browser:
    asked without a session, changes nothing and takes no lock."""
    if not limiter.allow(address):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_pen_pal_codes")
    limiter.record(address)
    link = await links.find(session, code)
    if link is not None:
        if not await requests.open_to_all(session, link):
            raise _not_found()
        return {"student": None}
    now = datetime.now(UTC)
    owner = (
        await session.execute(
            select(User.student_id, User.display_name)
            .join(PenPalCode, PenPalCode.owner_user_id == User.id)
            .where(
                PenPalCode.code_hash == _hash(code),
                PenPalCode.state == "waiting",
                PenPalCode.expires_at > now,
            )
        )
    ).one_or_none()
    if owner is None:
        raise _not_found()
    return {"student": {"student_id": owner.student_id, "name": owner.display_name}}


async def ask(
    session: AsyncSession, user_id: uuid.UUID, code: str, limiter: SlidingWindowLimiter, sends: SlidingWindowLimiter
) -> dict:
    """Asks the code's owner to pair. A retry is answered as the first call
    while the request stands or once it paired."""
    link = await links.find(session, code)
    if link is not None:
        return await requests.ask(session, user_id, link, limiter, sends)
    await _lock_with_owner(session, user_id, code)
    row, now = await _by_code(session, code)
    if row is not None and row.requester_user_id == user_id:
        if row.state == "paired" or _stands(row, now):
            return _body(row, "asked")
        _spend_a_request_that_ended(row, now)
        return _body(row, "refused")
    if row is not None and row.owner_user_id == user_id:
        raise _conflict("own_code")
    count_attempt(limiter, user_id)
    if row is None or row.state != "waiting" or row.expires_at <= now:
        raise _not_found()
    refused = await pairings.refusal(session, user_id, row.owner_user_id)
    if refused is not None:
        raise _conflict(refused)
    row.state = "asked"
    row.requester_user_id = user_id
    # The 10 seconds start once the locks were had, not when the call came in.
    row.asked_at = datetime.now(UTC)
    row.requester_read_at = None
    return _body(row, "asked")


async def withdraw(session: AsyncSession, user_id: uuid.UUID, code: str) -> None:
    """The student who asked takes the request back, which spends the code.

    An app withdraws only while it shows the wait, so one that lands after
    the owner accepted is from a student who never saw the pairing: it ends.
    """
    link = await links.find(session, code)
    if link is not None:
        return await requests.withdraw(session, user_id, link.student_id)
    await _lock_with_owner(session, user_id, code)
    row, _ = await _by_code(session, code)
    if row is None or row.requester_user_id != user_id:
        return
    if row.state == "asked":
        row.state = "spent"
    elif row.state == "paired" and row.pairing_id is not None:
        await pairings.end(session, row.pairing_id)


async def prune_pen_pal_codes(session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> int:
    """Codes that expired more than `RETENTION_DAYS` ago."""
    cutoff = datetime.now(UTC) - timedelta(days=RETENTION_DAYS)
    deleted, stopped = await delete_in_batches(session_factory, PenPalCode, PenPalCode.expires_at < cutoff)
    logger.info("pen_pal_codes.retention.done", deleted=deleted, stopped_early=stopped)
    return deleted
