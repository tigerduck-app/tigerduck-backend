"""Pen pal pairings: who is paired with whom, what each lets the other see,
and how a pairing ends."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.models import User, UserDevice
from server.auth.models.enums import UserStatus
from server.auth.switch_overrides import effective
from server.pen_pals.models import PenPalPairing
from server.sync.changelog import lock_sync_state
from server.sync.models import UserSyncState

MAX_PEN_PALS = 50
#: The settings documents that name a student's pairings: nicknames, order and
#: sections of the class table's list, and the pen pals page's own order. The
#: page's is apart, since released apps write `pen_pals` back without a field
#: they do not know.
NAMESPACES = ("pen_pals", "pen_pals_page")


def _course_syncing(user_id: sa.ColumnElement[uuid.UUID] | uuid.UUID) -> tuple[sa.ColumnElement[bool], ...]:
    """What makes a device one of the student's that is not deleted and has
    TigerSync and its course sync both on."""
    return (
        UserDevice.user_id == user_id,
        UserDevice.deleted_at.is_(None),
        effective("cloud_sync"),
        UserDevice.sync_courses.is_(True),
    )


def course_sync_on(user_id: sa.ColumnElement[uuid.UUID] | uuid.UUID) -> sa.Exists:
    """A device of the student that is not deleted and has TigerSync and its
    course sync both on."""
    return sa.exists().where(*_course_syncing(user_id))


async def last_sharing_device(session: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID | None) -> bool | None:
    """Whether `device_id` alone keeps the student's pen pals from pausing, so
    that turning TigerSync or course sync off there pauses them. None for a
    session that names no device."""
    if device_id is None:
        return None
    sharing = await session.scalars(select(UserDevice.id).where(*_course_syncing(user_id)).limit(2))
    return sharing.all() == [device_id]


async def shares(session: AsyncSession, user_id: uuid.UUID) -> bool:
    """Whether the student's account is active and their course sync is on."""
    return bool(
        await session.scalar(
            select(sa.and_(User.status == UserStatus.active.value, course_sync_on(User.id))).where(
                User.id == user_id
            )
        )
    )


def of(user_id: uuid.UUID) -> sa.ColumnElement[bool]:
    return sa.or_(PenPalPairing.low_user_id == user_id, PenPalPairing.high_user_id == user_id)


async def lock_students(session: AsyncSession, *user_ids: uuid.UUID) -> dict[uuid.UUID, UserSyncState]:
    """Each student's sync lock, in the order of their ids so two requests
    that name the same two students cannot wait on each other."""
    return {user_id: await lock_sync_state(session, user_id) for user_id in sorted(set(user_ids))}


async def own_ids(session: AsyncSession, user_id: uuid.UUID) -> set[str]:
    return {str(i) for i in (await session.scalars(select(PenPalPairing.id).where(of(user_id)))).all()}


async def count(session: AsyncSession, user_id: uuid.UUID) -> int:
    return await session.scalar(select(func.count()).select_from(PenPalPairing).where(of(user_id))) or 0


def _pair(a: uuid.UUID, b: uuid.UUID) -> sa.ColumnElement[bool]:
    low, high = sorted((a, b))
    return sa.and_(PenPalPairing.low_user_id == low, PenPalPairing.high_user_id == high)


async def refusal(session: AsyncSession, me: uuid.UUID, them: uuid.UUID) -> str | None:
    """The code `me` is answered when the two cannot pair now, in the order
    the checks are promised (docs/api-v4.md)."""
    if await session.scalar(select(PenPalPairing.id).where(_pair(me, them))) is not None:
        return "already_pen_pals"
    if not await shares(session, me):
        return "sync_off"
    if not await shares(session, them):
        return "pen_pal_unavailable"
    if await count(session, me) >= MAX_PEN_PALS or await count(session, them) >= MAX_PEN_PALS:
        return "pen_pal_limit"
    return None


async def pair(session: AsyncSession, a: uuid.UUID, b: uuid.UUID) -> PenPalPairing:
    """Pairs the two with the switches of a new pairing. The caller holds
    both students' locks and has asked `refusal`."""
    low, high = sorted((a, b))
    pairing = PenPalPairing(low_user_id=low, high_user_id=high)
    session.add(pairing)
    await session.flush()
    return pairing


def pen_pal(pairing: PenPalPairing, viewer: uuid.UUID, other: User) -> dict:
    return {
        "id": str(pairing.id),
        "student_id": other.student_id,
        "name": other.display_name,
        "paired_at": pairing.paired_at.isoformat(),
        "allows_me": pairing.allowed_by(other.id),
        "i_allow": pairing.allowed_by(viewer),
    }


def with_other(viewer: uuid.UUID) -> sa.Select[tuple[PenPalPairing, User]]:
    other = sa.case((PenPalPairing.low_user_id == viewer, PenPalPairing.high_user_id), else_=PenPalPairing.low_user_id)
    return select(PenPalPairing, User).join(User, User.id == other).where(of(viewer))


async def one(session: AsyncSession, viewer: uuid.UUID, pairing_id: uuid.UUID | None) -> dict | None:
    """The pen pal as `viewer` sees them, or None when the pairing is not
    one of the viewer's."""
    if pairing_id is None:
        return None
    row = (await session.execute(with_other(viewer).where(PenPalPairing.id == pairing_id))).first()
    return None if row is None else pen_pal(row[0], viewer, row[1])


async def allow(session: AsyncSession, viewer: uuid.UUID, pairing_id: uuid.UUID, changes: dict[str, bool]) -> dict | None:
    """Sets the switches `changes` names among the viewer's own."""
    pairing = (
        await session.execute(
            select(PenPalPairing).where(PenPalPairing.id == pairing_id, of(viewer)).with_for_update()
        )
    ).scalar_one_or_none()
    if pairing is None:
        return None
    pairing.allow(viewer, changes)
    await session.flush()
    return await one(session, viewer, pairing_id)


def kept(document: dict, ids: set[str]) -> dict:
    """`document` with the entries and the places in `order` of the pairings
    in `ids` only. An id is matched whatever its case, and anything that is
    not one is dropped with the rest."""

    def own(key: object) -> bool:
        return isinstance(key, str) and key.lower() in ids

    cleaned = dict(document)
    entries = document.get("pen_pals")
    if isinstance(entries, dict):
        cleaned["pen_pals"] = {key: value for key, value in entries.items() if own(key)}
    order = document.get("order")
    if isinstance(order, dict) and isinstance(order.get("ids"), list):
        cleaned["order"] = {**order, "ids": [i for i in order["ids"] if own(i)]}
    return cleaned


async def own_entries(session: AsyncSession, user_id: uuid.UUID, document: dict) -> dict:
    """What a write of one of the student's `NAMESPACES` stores: nothing of a
    pairing that is not theirs, so a device that was offline cannot put an
    ended one back. Takes the student's sync lock, as the pairing's delete
    trigger does, before it reads their pairings."""
    await lock_sync_state(session, user_id)
    return kept(document, await own_ids(session, user_id))


async def find(session: AsyncSession, pairing_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID] | None:
    """The two students of a pairing."""
    row = (
        await session.execute(
            select(PenPalPairing.low_user_id, PenPalPairing.high_user_id).where(PenPalPairing.id == pairing_id)
        )
    ).first()
    return None if row is None else (row[0], row[1])


async def end(session: AsyncSession, pairing_id: uuid.UUID) -> bool:
    """Ends the pairing for both students by deleting its row; the row's
    trigger (`PAIRING_ENDED_SQL`) takes its entry out of each one's
    `pen_pals` document, under each one's sync lock. False when it had ended."""
    gone = await session.execute(
        delete(PenPalPairing).where(PenPalPairing.id == pairing_id).returning(PenPalPairing.id)
    )
    return gone.first() is not None
