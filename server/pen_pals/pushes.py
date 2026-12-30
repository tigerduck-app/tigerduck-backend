"""The two pen pal pushes: a request arrived, and a pairing was made by the
other student. Filed in the transaction of what they tell of; which device
gets one, and in which language, is the pipeline's (`server/push/pipeline.py`)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.models import DevicePushToken, PushJob, PushTokenKind, User, UserDevice
from server.pen_pals.models import PenPalRequestPush
from server.push.notification_copy import PEN_PAL_PAIRED, PEN_PAL_REQUEST

CHANNEL = "system"
#: Request pushes a day from one sender to one target.
A_DAY_FROM_ONE = 3
#: Request pushes an hour to one target that name their sender. The next one
#: names nobody, and the hour's later ones are not sent.
AN_HOUR = 5


async def _wanted(session: AsyncSession, to: User, kind: str, now: datetime) -> bool:
    """Whether the pipeline would deliver to a device of the student. Without
    one, each job would settle as failed."""
    # The pipeline imports what imports this module.
    from server.push.pipeline import recipient_conditions

    takes = (
        select(UserDevice.id)
        .join(DevicePushToken, DevicePushToken.device_id == UserDevice.id)
        .where(
            UserDevice.user_id == to.id,
            *recipient_conditions(CHANNEL, kind, PushTokenKind.standard.value, now),
        )
    )
    return bool(await session.scalar(select(takes.exists())))


def _file(session: AsyncSession, to: User, kind: str, about: uuid.UUID, now: datetime, **payload: str) -> None:
    session.add(
        PushJob(
            user_id=to.id,
            dedupe_key=f"{kind}:{about}",
            channel=CHANNEL,
            scenario=kind,
            fire_at=now,
            payload={"kind": kind, **payload},
        )
    )


async def requested(session: AsyncSession, target: User, sender: User, request_id: uuid.UUID, now: datetime) -> None:
    """The caller holds the target's lock, so two requests at once count each other."""
    if not await _wanted(session, target, PEN_PAL_REQUEST, now):
        return
    recent = (
        await session.execute(
            select(PenPalRequestPush.sender, PenPalRequestPush.at).where(
                PenPalRequestPush.target == target.student_id, PenPalRequestPush.at > now - timedelta(days=1)
            )
        )
    ).all()
    this_hour = sum(at > now - timedelta(hours=1) for _, at in recent)
    if this_hour > AN_HOUR or sum(one == sender.student_id for one, _ in recent) >= A_DAY_FROM_ONE:
        return
    session.add(PenPalRequestPush(target=target.student_id, sender=sender.student_id, at=now))
    named = {"name": sender.display_name or sender.student_id} if this_hour < AN_HOUR else {}
    _file(session, target, PEN_PAL_REQUEST, request_id, now, **named)


async def paired(session: AsyncSession, to: User, by: User, pairing_id: uuid.UUID, now: datetime) -> None:
    if await _wanted(session, to, PEN_PAL_PAIRED, now):
        _file(
            session, to, PEN_PAL_PAIRED, pairing_id, now,
            pairing_id=str(pairing_id), name=by.display_name or by.student_id,
        )
