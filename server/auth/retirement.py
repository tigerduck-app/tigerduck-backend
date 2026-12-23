"""Deregister the devices that are gone, once a day.

A device with no live session cannot call the API, and one nothing has heard
from or reached for `_SILENT_FOR` is most likely deleted or reset. It is
deregistered the way the portal's deregister does it
(`portal/app/routes/devices.py`): soft-deleted, its active push tokens
invalidated and an audit row written. Signing in on it brings it back.

The same run then forgets the Moodle token of every student left with no
device whose sessions all ran out more than `_SIGNED_OUT_FOR` ago, as a
sign-out of their last device would have (`forget_credentials_once_signed_out`).
The wait is what makes it safe without the session locks a refresh takes: a
refresh token works until its session's `expires_at`, even revoked (a retry of
a rotation whose answer was lost, `_handle_revoked_reuse`), so none can still
be in use, or a refresh in flight, on a session that ran out a day ago.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.admin_audit import AdminAuditLog
from server.auth.switch_overrides import release_signed_out
from server.auth.models import (
    AuthSession,
    DevicePushToken,
    ExternalAccount,
    ExternalAccountCredential,
    PushTokenKind,
    PushTokenStatus,
    UserDevice,
)
from server.auth.service import forget_credentials_once_signed_out, lock_accounts
from server.db import in_array, lift_timeouts, session_scope
from server.models import DeviceRegistration

logger = structlog.get_logger(__name__)

_SILENT_FOR = timedelta(days=7)
# How long every session of a student with no device left must have run out
# before the job forgets their Moodle token: past any refresh in flight, and
# past the access token's lifetime (`auth_access_token_ttl_seconds`, 15 minutes),
# since `require_user` takes an access token without reading its session's
# `expires_at` and can bring a deregistered device back with it.
_SIGNED_OUT_FOR = timedelta(days=1)
# The actor of the audit rows this job writes; an operator's is an email.
SYSTEM_ACTOR = "system"


async def retire_dead_devices(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
) -> int:
    """Deregister the dead devices (`_retire`), then forget the Moodle tokens
    of the students signed out of every device (`_forget_signed_out_tokens`).
    Returns how many devices it deregistered."""
    now = now or datetime.now(UTC)
    retired = await _retire(session_factory, now)
    await _forget_signed_out_tokens(session_factory, now)
    return retired


async def _retire(
    session_factory: async_sessionmaker[AsyncSession], now: datetime
) -> int:
    """Deregister every device with no live session that was not seen, did
    not announce itself and took no standard push in the last `_SILENT_FOR`.

    An app without a session still launches and takes reminders, so its
    announce (`POST /v3/devices/anonymous`) and an accepted push count as
    signs of life. The devices' accounts are locked first, as a sign-in
    locks them (`lock_accounts`), and the devices are picked again under the
    lock, so a sign-in either finds its device deregistered or keeps it.
    Returns how many it deregistered.
    """
    since = now - _SILENT_FOR
    live_session = AuthSession.live_on(UserDevice.user_id, UserDevice.id, now)
    announced = exists().where(
        DeviceRegistration.device_id == UserDevice.client_device_id,
        DeviceRegistration.updated_at > since,
        # Linked to another student, the phone announces for them.
        or_(
            DeviceRegistration.linked_user_id.is_(None),
            DeviceRegistration.linked_user_id == UserDevice.user_id,
        ),
    )
    reached = exists().where(
        DevicePushToken.device_id == UserDevice.id,
        DevicePushToken.token_kind == PushTokenKind.standard.value,
        DevicePushToken.status == PushTokenStatus.active.value,
        DevicePushToken.last_success_at > since,
    )
    dead = (
        UserDevice.deleted_at.is_(None),
        or_(UserDevice.last_seen_at.is_(None), UserDevice.last_seen_at < since),
        ~live_session,
        ~announced,
        ~reached,
    )
    async with session_scope(session_factory) as session:
        await lift_timeouts(session)
        users = (
            await session.execute(select(UserDevice.user_id).where(*dead).distinct())
        ).scalars().all()
        if not users:
            return 0
        await lock_accounts(session, *users)
        retired = (
            await session.execute(
                update(UserDevice)
                .where(in_array(UserDevice.user_id, users), *dead)
                # Not a change the device made: the portal lists devices by
                # updated_at, and its own deregister leaves it alone.
                .values(deleted_at=now, updated_at=UserDevice.updated_at)
                .returning(UserDevice.id, UserDevice.user_id)
            )
        ).all()
        if not retired:
            return 0
        await release_signed_out(session, [r.id for r in retired], now)
        invalidated = (
            await session.execute(
                update(DevicePushToken)
                .where(
                    in_array(DevicePushToken.device_id, [row.id for row in retired]),
                    DevicePushToken.status == PushTokenStatus.active.value,
                )
                .values(status=PushTokenStatus.invalidated.value)
                .returning(DevicePushToken.device_id, DevicePushToken.id)
            )
        ).all()
        token_ids = defaultdict(list)
        for device_id, token_id in invalidated:
            token_ids[device_id].append(token_id)
        session.add_all(
            AdminAuditLog(
                actor=SYSTEM_ACTOR,
                action="device.deregister",
                target_user_id=row.user_id,
                target_device_id=row.id,
                detail={"invalidated_token_ids": sorted(token_ids[row.id])},
            )
            for row in retired
        )
    logger.info(
        "devices.retirement.done", retired=len(retired), tokens=len(invalidated)
    )
    return len(retired)


def _session_running_at(user_id, cutoff: datetime):
    """Whether the student has a session that had not run out at `cutoff`,
    revoked or not: a revoked one's token can still be rotated until then."""
    return exists().where(
        AuthSession.user_id == user_id, AuthSession.expires_at > cutoff
    )


async def _forget_signed_out_tokens(
    session_factory: async_sessionmaker[AsyncSession], now: datetime
) -> int:
    """Forget the Moodle token of every student with no device left and no
    session that ran out less than `_SIGNED_OUT_FOR` ago. Each student is
    decided again under their account lock, in a short transaction of its
    own, so a sign-in that lands in between keeps its token. Returns how many
    students it decided for."""
    cutoff = now - _SIGNED_OUT_FOR
    has_token = exists().where(
        ExternalAccountCredential.external_account_id == ExternalAccount.id
    )
    has_device = exists().where(
        UserDevice.user_id == ExternalAccount.user_id, UserDevice.deleted_at.is_(None)
    )
    async with session_scope(session_factory) as session:
        # No index covers a student's revoked sessions: a scan, like the
        # retirement's own, and both run at night.
        await lift_timeouts(session)
        users = (
            await session.execute(
                select(ExternalAccount.user_id)
                .where(
                    has_token,
                    ~has_device,
                    ~_session_running_at(ExternalAccount.user_id, cutoff),
                )
                .distinct()
            )
        ).scalars().all()
    decided = 0
    for user_id in users:
        async with session_scope(session_factory) as session:
            await lift_timeouts(session)
            await lock_accounts(session, user_id)
            # A sign-in may have landed since the read above.
            if await session.scalar(select(_session_running_at(user_id, cutoff))):
                continue
            # Deletes nothing if the token went another way meanwhile.
            await forget_credentials_once_signed_out(session, user_id)
            decided += 1
    if decided:
        logger.info("devices.retirement.tokens_forgotten", students=decided)
    return decided
