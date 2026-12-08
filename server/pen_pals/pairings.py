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
from server.sync.changelog import append_change, lock_sync_state
from server.sync.models import UserSettingsDocument, UserSyncState

MAX_PEN_PALS = 50
#: The settings document of a student's nicknames, order and sections.
NAMESPACE = "pen_pals"


def course_sync_on(user_id: sa.ColumnElement[uuid.UUID] | uuid.UUID) -> sa.Exists:
    """A device of the student that is not deleted and has TigerSync and its
    course sync both on."""
    return sa.exists().where(
        UserDevice.user_id == user_id,
        UserDevice.deleted_at.is_(None),
        effective("cloud_sync"),
        UserDevice.sync_courses.is_(True),
    )


async def shares(session: AsyncSession, user_id: uuid.UUID) -> bool:
    """Whether the student's account is active and their course sync is on."""
    return bool(
        await session.scalar(
            select(sa.and_(User.status == UserStatus.active.value, course_sync_on(User.id))).where(
                User.id == user_id
            )
        )
    )


def _of(user_id: uuid.UUID) -> sa.ColumnElement[bool]:
    return sa.or_(PenPalPairing.low_user_id == user_id, PenPalPairing.high_user_id == user_id)


async def lock_students(session: AsyncSession, *user_ids: uuid.UUID) -> dict[uuid.UUID, UserSyncState]:
    """Each student's sync lock, in the order of their ids so two requests
    that name the same two students cannot wait on each other."""
    return {user_id: await lock_sync_state(session, user_id) for user_id in sorted(set(user_ids))}


async def own_ids(session: AsyncSession, user_id: uuid.UUID) -> set[str]:
    return {str(i) for i in (await session.scalars(select(PenPalPairing.id).where(_of(user_id)))).all()}


async def count(session: AsyncSession, user_id: uuid.UUID) -> int:
    return await session.scalar(select(func.count()).select_from(PenPalPairing).where(_of(user_id))) or 0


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


def _pen_pal(pairing: PenPalPairing, viewer: uuid.UUID, other: User) -> dict:
    return {
        "id": str(pairing.id),
        "student_id": other.student_id,
        "name": other.display_name,
        "paired_at": pairing.paired_at.isoformat(),
        "allows_me": pairing.allowed_by(other.id),
        "i_allow": pairing.allowed_by(viewer),
    }


def _with_other(viewer: uuid.UUID) -> sa.Select[tuple[PenPalPairing, User]]:
    other = sa.case((PenPalPairing.low_user_id == viewer, PenPalPairing.high_user_id), else_=PenPalPairing.low_user_id)
    return select(PenPalPairing, User).join(User, User.id == other).where(_of(viewer))


async def listed(session: AsyncSession, viewer: uuid.UUID) -> list[dict]:
    rows = await session.execute(_with_other(viewer).order_by(PenPalPairing.paired_at, PenPalPairing.id))
    return [_pen_pal(pairing, viewer, other) for pairing, other in rows.all()]


async def one(session: AsyncSession, viewer: uuid.UUID, pairing_id: uuid.UUID | None) -> dict | None:
    """The pen pal as `viewer` sees them, or None when the pairing is not
    one of the viewer's."""
    if pairing_id is None:
        return None
    row = (await session.execute(_with_other(viewer).where(PenPalPairing.id == pairing_id))).first()
    return None if row is None else _pen_pal(row[0], viewer, row[1])


async def allow(session: AsyncSession, viewer: uuid.UUID, pairing_id: uuid.UUID, changes: dict[str, bool]) -> dict | None:
    """Sets the switches `changes` names among the viewer's own three."""
    pairing = (
        await session.execute(
            select(PenPalPairing).where(PenPalPairing.id == pairing_id, _of(viewer)).with_for_update()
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
    """What a write of the student's `pen_pals` document stores: nothing of a
    pairing that is not theirs, so a device that was offline cannot put an
    ended one back. Takes the student's sync lock, as `end` does, before it
    reads their pairings."""
    await lock_sync_state(session, user_id)
    return kept(document, await own_ids(session, user_id))


async def _forget(session: AsyncSession, user_id: uuid.UUID, state: UserSyncState) -> None:
    """Takes ended pairings out of the student's `pen_pals` document."""
    document = (
        await session.execute(
            select(UserSettingsDocument)
            .where(
                UserSettingsDocument.user_id == user_id,
                UserSettingsDocument.namespace == NAMESPACE,
                UserSettingsDocument.deleted_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if document is None:
        return
    cleaned = kept(document.document, await own_ids(session, user_id))
    if cleaned == document.document:
        return
    document.document = cleaned
    document.revision += 1
    document.updated_by_device_id = None
    await session.flush()
    await append_change(
        session,
        user_id=user_id,
        entity_type="settings_document",
        entity_id=NAMESPACE,
        operation="upsert",
        payload={"revision": document.revision},
        locked_state=state,
    )


async def find(session: AsyncSession, pairing_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID] | None:
    """The two students of a pairing."""
    row = (
        await session.execute(
            select(PenPalPairing.low_user_id, PenPalPairing.high_user_id).where(PenPalPairing.id == pairing_id)
        )
    ).first()
    return None if row is None else (row[0], row[1])


async def end(session: AsyncSession, pairing_id: uuid.UUID) -> bool:
    """Ends the pairing for both students: deletes its row and takes its
    entry out of each one's `pen_pals` document. False when it had ended."""
    students = await find(session, pairing_id)
    if students is None:
        return False
    states = await lock_students(session, *students)
    gone = await session.execute(
        delete(PenPalPairing).where(PenPalPairing.id == pairing_id).returning(PenPalPairing.id)
    )
    if gone.first() is None:
        return False
    for user_id in students:
        await _forget(session, user_id, states[user_id])
    return True
