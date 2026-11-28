"""FastAPI dependency: authenticate /v3 requests via Bearer access JWT.

Besides verifying the JWT itself, this checks the backing auth_session is
not revoked and its user is active — so logout, device deletion, a session
superseded by a rival and a suspended user cut access immediately instead
of "within 15 minutes when the JWT expires".
Three lookups per authenticated request, the session, its user's status
and its device, plus one write on a session's first; the session object is shared with the route handler via FastAPI's
per-request dependency cache.

A read-only session, TigerDuck Web's (docs/web-sessions.md), is refused
on every route but those in `READ_ONLY_ROUTES`, with 403
`read_only_session`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.models import AuthSession, AuthSessionKind, UserDevice
from server.auth.service import (
    lock_accounts,
    lock_contest,
    settle_contest,
    user_is_active,
)
from server.auth.tokens import InvalidAccessToken, decode_access_token
from server.db import SessionDep


#: What a read-only session may call: method and endpoint, by its module
#: and name. A route outside it is refused, so a new one is refused until it
#: is named here (docs/web-sessions.md, section 4).
READ_ONLY_ROUTES = frozenset({("GET", "server.routes.sync.snapshot.full_sync_v4")})


@dataclass(frozen=True)
class CurrentAuth:
    user_id: uuid.UUID
    session_id: int
    device_id: uuid.UUID | None
    # TigerDuck Web's session: on no device, and kept to `READ_ONLY_ROUTES`.
    read_only: bool = False


async def require_user(
    request: Request,
    session: SessionDep,
    authorization: str | None = Header(default=None),
) -> CurrentAuth:
    secret: str = request.app.state.settings.auth_jwt_secret
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth_not_configured",
        )
    if authorization is None or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing_bearer_token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.removeprefix("Bearer ").strip()
    try:
        claims = decode_access_token(secret, token)
        user_id = uuid.UUID(claims.user_id)
        device_id = uuid.UUID(claims.device_id) if claims.device_id else None
    except (InvalidAccessToken, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid_access_token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    auth_session = await session.get(AuthSession, claims.session_id)
    if auth_session is None or auth_session.revoked_at is not None:
        raise _session_revoked()
    # Defense-in-depth: the JWT's sub must own the session it points at.
    # Not reachable today without the signing secret, but a free check on
    # the row we already loaded.
    if auth_session.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="session_user_mismatch",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not await user_is_active(session, user_id):
        raise _session_revoked()
    read_only = claims.read_only or auth_session.kind != AuthSessionKind.app.value
    if read_only:
        # Writes nothing, and never a device: a web session has none.
        await _require_approver(session, auth_session)
        if not _read_only_may_call(request):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="read_only_session"
            )
        return CurrentAuth(
            user_id=user_id, session_id=claims.session_id, device_id=None, read_only=True
        )
    if auth_session.first_used_at is None:
        await _record_first_use(session, auth_session)
    if device_id:
        await _bring_back(session, user_id, device_id)
    return CurrentAuth(
        user_id=user_id, session_id=claims.session_id, device_id=device_id
    )


def _read_only_may_call(request: Request) -> bool:
    # The matched APIRoute, which FastAPI puts in the scope before it
    # solves the route's dependencies.
    endpoint = getattr(request.scope.get("route"), "endpoint", None)
    name = f"{getattr(endpoint, '__module__', '')}.{getattr(endpoint, '__qualname__', '')}"
    return (request.method, name) in READ_ONLY_ROUTES


async def _require_approver(session: AsyncSession, auth_session: AuthSession) -> None:
    """A web session ends with the device that approved it: its sign-out
    revokes the session, and this refuses one that a path missed."""
    if auth_session.approved_by_device_id is None:
        return
    deleted_at = await session.scalar(
        select(UserDevice.deleted_at).where(
            UserDevice.id == auth_session.approved_by_device_id
        )
    )
    if deleted_at is not None:
        raise _session_revoked()


async def _bring_back(
    session: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID
) -> None:
    """Undelete the calling device: one the portal deregistered before
    tigerduck-backend#96 kept its sessions live. Under the account lock,
    taken before the device row as on every sign-in and sign-out
    (`lock_accounts`); the update reads the row again, since a sign-in may
    have brought it back meanwhile."""
    deleted_at = await session.scalar(
        select(UserDevice.deleted_at).where(UserDevice.id == device_id)
    )
    if deleted_at is None:
        return
    await lock_accounts(session, user_id)
    await session.execute(
        update(UserDevice)
        .where(UserDevice.id == device_id, UserDevice.deleted_at.isnot(None))
        .values(deleted_at=None)
    )


async def _record_first_use(session: AsyncSession, auth_session: AuthSession) -> None:
    """Note that the session's client holds its tokens, which a refresh of
    the previous token reads to tell a lost reply from a copy.

    `require_user` calls this only while the row it loaded has no
    `first_used_at`, so only a session's first requests write. It commits
    at once: a handler that fails must not undo it, and one that waits on
    Moodle must not hold the row lock the session's refresh needs.
    """
    if auth_session.replaced_by_session_id is None:
        # A refresh that rotates the token before it again holds this lock
        # while it decides, and links the session to a new rival.
        await session.get(
            AuthSession,
            auth_session.id,
            with_for_update=True,
            populate_existing=True,
        )
        if auth_session.revoked_at is not None:
            await session.commit()
            raise _session_revoked()
    if auth_session.replaced_by_session_id is not None:
        await _claim_contest(session, auth_session)
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == auth_session.id, AuthSession.first_used_at.is_(None))
        .values(first_used_at=datetime.now(UTC))
    )
    await session.commit()


async def _claim_contest(session: AsyncSession, auth_session: AuthSession) -> None:
    """A live session pointing at another is one of those that rotations of
    one token left (`settle_contest`); its first use supersedes the others,
    unless one of them was used first.

    They are locked in id order (`lock_contest`), so two first uses cannot
    deadlock, and the loser sees itself revoked once the winner commits.
    """
    await lock_contest(session, auth_session.id)
    await session.refresh(auth_session)
    if auth_session.revoked_at is not None:
        await session.commit()
        raise _session_revoked()
    if auth_session.replaced_by_session_id is not None:
        await settle_contest(session, auth_session, datetime.now(UTC))


def _session_revoked() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="session_revoked",
        headers={"WWW-Authenticate": "Bearer"},
    )


CurrentAuthDep = Annotated[CurrentAuth, Depends(require_user)]
