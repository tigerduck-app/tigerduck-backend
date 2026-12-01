"""Refused sign-ins, refreshes and credential updates of an account that
exists (`AuthAttempt`), which the portal's Student page shows. A refused
request's session rolls back, so each is written in a session of its own; a
failed write is logged and never replaces the refusal the app gets.

Only a 4xx refusal is recorded. A rate-limit refusal is not: the limiter
bounds the attempts it follows, which are, and nothing bounds the refusals
themselves. Nor is an outage, such as Moodle not answering, which is no
fault of the account's."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

import structlog
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.auth.models import AuthAttempt, AuthSession, ExternalAccount, UserDevice
from server.auth.service import PROVIDER_NTUST_SSO, REPLACED_REASONS
from server.auth.tokens import hash_refresh_token
from server.db import session_scope

logger = structlog.get_logger(__name__)

# The account, device and code of a refusal, or None for no account.
Found = tuple[uuid.UUID, uuid.UUID | None, str] | None


def is_refusal(status_code: int) -> bool:
    return 400 <= status_code < 500 and status_code != 429


async def _write(
    factory: async_sessionmaker[AsyncSession],
    stage: str,
    find: Callable[[AsyncSession], Awaitable[Found]],
) -> None:
    try:
        async with session_scope(factory) as session:
            found = await find(session)
            if found is not None:
                user_id, device_id, code = found
                session.add(AuthAttempt(user_id=user_id, device_id=device_id, stage=stage, code=code))
    except SQLAlchemyError as error:
        # Not `logger.exception`: the statement's parameters hold the student id.
        logger.error("auth.refusal_not_recorded", stage=stage, error=type(error).__name__)


async def record_refusal(
    factory: async_sessionmaker[AsyncSession],
    stage: str,
    code: str,
    *,
    user_id: uuid.UUID,
    device_id: uuid.UUID | None,
) -> None:
    async def find(session: AsyncSession) -> Found:
        return user_id, device_id, code

    await _write(factory, stage, find)


async def record_login_refusal(
    factory: async_sessionmaker[AsyncSession], code: str, *, student_id: str, client_device_id: str
) -> None:
    """A refused sign-in of the student's account, on their device if it is signed in."""

    async def find(session: AsyncSession) -> Found:
        user_id = await session.scalar(
            select(ExternalAccount.user_id).where(
                ExternalAccount.provider == PROVIDER_NTUST_SSO,
                ExternalAccount.external_user_id == student_id,
            )
        )
        if user_id is None:
            return None
        device_id = await session.scalar(
            select(UserDevice.id).where(
                UserDevice.user_id == user_id, UserDevice.client_device_id == client_device_id
            )
        )
        return user_id, device_id, code

    await _write(factory, "login", find)


def refresh_code(code: str, revoked_reason: str | None, reuse_detected: bool) -> str:
    """The refusal's code, with a rotated token's `session_revoked` told
    apart (R15): a duplicate within the grace period, or a reuse after it
    (`_handle_revoked_reuse` in server/auth/service.py)."""
    if code != "session_revoked" or revoked_reason not in REPLACED_REASONS:
        return code
    return "refresh_reuse" if reuse_detected else "refresh_duplicate"


async def record_refresh_refusal(
    factory: async_sessionmaker[AsyncSession], hmac_key: str, code: str, *, refresh_token: str
) -> None:
    """A refused refresh of a token the server issued; an unknown one names no account."""

    async def find(session: AsyncSession) -> Found:
        row = (
            await session.execute(
                select(
                    AuthSession.user_id,
                    AuthSession.device_id,
                    AuthSession.revoked_reason,
                    AuthSession.reuse_detected_at,
                ).where(AuthSession.refresh_token_hash == hash_refresh_token(hmac_key, refresh_token))
            )
        ).first()
        if row is None:
            return None
        reused = row.reuse_detected_at is not None
        return row.user_id, row.device_id, refresh_code(code, row.revoked_reason, reused)

    await _write(factory, "refresh", find)
