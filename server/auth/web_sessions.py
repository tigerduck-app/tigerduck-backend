"""TigerDuck Web's read-only sessions (docs/web-sessions.md): the pairing
that starts one, its cookie refresh and sign-out, and the app's list of
them.

A web session is an `auth_sessions` row of kind `web`: on no device, never
rotated, made when the page picks up an approved pairing, and ended when
the device that approved it signs out (`service.end_web_sessions_of_devices`).

Raises HTTPException directly, as `service.py` does; the route layer in
`server/routes/web_sessions.py` is a thin adapter.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog
from fastapi import HTTPException, status
from sqlalchemy import exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from server.auth.models import (
    AuthSession,
    AuthSessionKind,
    SessionRevokedReason,
    User,
    UserDevice,
    UserStatus,
    WebPairing,
    WebPairingStatus,
)
from server.auth.rate_limit import SlidingWindowLimiter
from server.auth.service import lock_accounts
from server.auth.tokens import (
    READ_SCOPE,
    generate_refresh_token,
    hash_refresh_token,
    issue_access_token,
)
from server.config import Settings
from server.db import in_array

logger = structlog.get_logger(__name__)

PAIRING_TTL = timedelta(seconds=120)
POLL_INTERVAL_SECONDS = 2
# How long the page has to pick an approval up.
PICKUP_WINDOW = timedelta(seconds=30)

# Rate limits (attempts, window seconds): docs/web-sessions.md, sections 2 and 3.
PAIRING_CREATE_LIMIT = (30, 60)  # per client address
# W2 and W3 together, per pairing, counted only with its poll secret.
PAIRING_POLL_LIMIT = (60, 60)
# W2 and W3 together, per client address, counted first: what 60 sign-in
# screens polling every 2 s send, and 60 is as many as W1's limit keeps
# open from one address (30 a minute, each living 2 minutes).
PAIRING_POLL_ADDRESS_LIMIT = (1800, 60)
PAIRING_APP_LIMIT = (20, 60)  # A1 to A3 together, per account
REFRESH_SESSION_LIMIT = (30, 600)  # per web session
REFRESH_UNKNOWN_LIMIT = (30, 60)  # cookies of no live web session, per address
# The keys each web limiter keeps at most, far above the sign-ins of two
# minutes, and about 10 MB each. A live counter is never dropped: while one
# is full, a new key counts under a coarser one (`check_limit`).
LIMITER_MAX_KEYS = 10_000
# The buckets a limit on one object (a pairing, a web session, an account)
# counts in while its limiter is full: as many as a limiter keeps overflow
# keys, so they never reach its shared counter.
OVERFLOW_BUCKETS = LIMITER_MAX_KEYS // 10
# Picks an object's bucket. Random per process, as the counters are, so
# nobody can tell which objects share a bucket and aim at another's.
_BUCKET_KEY = secrets.token_bytes(16)

_EXPIRED = "expired"
_CONFLICTS = {
    _EXPIRED: "pairing_expired",
    WebPairingStatus.approved.value: "pairing_used",
    WebPairingStatus.used.value: "pairing_used",
    WebPairingStatus.cancelled.value: "pairing_cancelled",
    WebPairingStatus.denied.value: "pairing_denied",
}
_WEB = AuthSessionKind.web.value


# --- the cookie -------------------------------------------------------------


def cookie_secure(settings: Settings) -> bool:
    return settings.env != "development"


def cookie_name(settings: Settings) -> str:
    # The prefix makes a browser refuse the name from anything but a Secure
    # set over HTTPS, so a plain-HTTP answer cannot plant one.
    return ("__Secure-" if cookie_secure(settings) else "") + "tigerduck_web"


def cookie_path(settings: Settings) -> str:
    return f"{settings.api_v4_base_path.rstrip('/')}/web-auth/session"


def set_cookie(response: Response, settings: Settings, value: str, max_age: int) -> None:
    """No `Domain`: the cookie is the API host's alone, none of its subdomains'."""
    response.set_cookie(
        cookie_name(settings),
        value,
        max_age=max_age,
        path=cookie_path(settings),
        secure=cookie_secure(settings),
        httponly=True,
        samesite="strict",
    )


def clear_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        cookie_name(settings),
        path=cookie_path(settings),
        secure=cookie_secure(settings),
        httponly=True,
        samesite="strict",
    )


def _clearing_cookie(settings: Settings) -> dict[str, str]:
    response = Response()
    clear_cookie(response, settings)
    return {"set-cookie": response.headers["set-cookie"]}


# --- errors -----------------------------------------------------------------


def _error(status_code: int, code: str, headers: dict[str, str] | None = None) -> HTTPException:
    return HTTPException(status_code=status_code, detail=code, headers=headers)


def rate_limited(retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={"error": "rate_limited", "retry_after": retry_after},
        headers={"Retry-After": str(retry_after)},
    )


def check_limit(
    limiter: SlidingWindowLimiter, key: str, overflow: str | None = None
) -> None:
    """Count an attempt on `key`, or refuse it with 429 `rate_limited`.
    `overflow` is where a new key counts while the limiter is full of live
    counters, and must follow from `key` alone. For a limit per client
    address it is the client's network, so a flood from one network neither
    frees a blocked client nor shuts out the others; a limit per object
    takes `check_object_limit`."""
    if not limiter.allow(key, overflow):
        raise rate_limited(limiter.retry_after(key, overflow))
    limiter.record(key, overflow)


def check_object_limit(limiter: SlidingWindowLimiter, kind: str, of: object) -> None:
    """`check_limit` for one object's budget: a pairing's, a web session's or
    an account's. Its key, and its bucket while the limiter is full, follow
    from the object alone. Under the caller's network instead, the object
    would get a fresh budget from another network; under no overflow key,
    one object could use up the shared counter for every other."""
    check_limit(limiter, f"{kind}:{of}", overflow_bucket(kind, of))


def overflow_bucket(kind: str, of: object) -> str:
    """The bucket of `kind`'s limit that the object `of` counts in while
    its limiter is full: from a keyed hash of the object alone."""
    digest = hashlib.blake2b(str(of).encode(), key=_BUCKET_KEY, digest_size=8).digest()
    return f"{kind}-bucket:{int.from_bytes(digest, 'big') % OVERFLOW_BUCKETS}"


def _ensure_configured(settings: Settings) -> None:
    if not settings.auth_jwt_secret or not settings.auth_refresh_hmac_key:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "auth_not_configured")


# --- pairing ----------------------------------------------------------------


@dataclass(frozen=True)
class NewPairing:
    pairing: WebPairing
    code: str
    poll_secret: str


@dataclass(frozen=True)
class SignedIn:
    """What a pickup and a refresh return; `cookie` only on a pickup."""

    access_token: str
    expires_in: int
    user: User
    cookie: str | None = None
    cookie_max_age: int = 0


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def pairing_state(pairing: WebPairing, now: datetime) -> str:
    """The stored status, or `expired` for a pending pairing past its time
    and an approval nobody picked up in time."""
    if pairing.status == WebPairingStatus.pending.value and now >= pairing.expires_at:
        return _EXPIRED
    if (
        pairing.status == WebPairingStatus.approved.value
        and pairing.decided_at is not None
        and now >= pairing.decided_at + PICKUP_WINDOW
    ):
        return _EXPIRED
    return pairing.status


def _conflict(state: str) -> HTTPException:
    return _error(status.HTTP_409_CONFLICT, _CONFLICTS[state])


def _not_found() -> HTTPException:
    return _error(status.HTTP_404_NOT_FOUND, "pairing_not_found")


def seconds_left(until: datetime, now: datetime) -> int:
    return max(0, int((until - now).total_seconds()))


async def create_pairing(session: AsyncSession, client: dict, now: datetime) -> NewPairing:
    code = secrets.token_urlsafe(32)
    poll_secret = secrets.token_urlsafe(32)
    pairing = WebPairing(
        code_hash=_hash(code),
        poll_secret_hash=_hash(poll_secret),
        confirmation_number=f"{secrets.randbelow(10_000):04d}",
        client=client,
        created_at=now,
        expires_at=now + PAIRING_TTL,
    )
    session.add(pairing)
    await session.flush()
    logger.info("web.pairing.created", pairing_id=str(pairing.id), browser=client.get("browser"))
    return NewPairing(pairing=pairing, code=code, poll_secret=poll_secret)


async def _by_poll_secret(
    session: AsyncSession, pairing_id: uuid.UUID, poll_secret: str, *, lock: bool = False
) -> WebPairing:
    stmt = select(WebPairing).where(WebPairing.id == pairing_id)
    if lock:
        stmt = stmt.with_for_update()
    pairing = (
        await session.execute(stmt.execution_options(populate_existing=True))
    ).scalar_one_or_none()
    if pairing is None or not hmac.compare_digest(
        pairing.poll_secret_hash, _hash(poll_secret)
    ):
        raise _not_found()
    return pairing


def _count_poll(limiter: SlidingWindowLimiter, pairing: WebPairing) -> None:
    """A pairing's budget, spent only by a request with its poll secret: its
    id is in the URL, and so in every access log, and knowing it alone must
    not use the page's budget up. Wrong guesses spend their address's."""
    check_object_limit(limiter, "web-poll", pairing.id)


async def poll(
    session: AsyncSession,
    settings: Settings,
    *,
    pairing_id: uuid.UUID,
    poll_secret: str,
    limiter: SlidingWindowLimiter,
    now: datetime,
) -> SignedIn | int:
    """The seconds the pairing has left while it waits, or the web session
    the first poll after its approval makes."""
    pairing = await _by_poll_secret(session, pairing_id, poll_secret)
    _count_poll(limiter, pairing)
    state = pairing_state(pairing, now)
    if state == WebPairingStatus.pending.value:
        return seconds_left(pairing.expires_at, now)
    if state != WebPairingStatus.approved.value:
        raise _conflict(state)
    _ensure_configured(settings)
    if pairing.user_id is None:
        # The account was deleted since it approved.
        raise await _cancel_for_no_approver(session, pairing)
    # The account first, as every sign-in and sign-out takes it, so a
    # sign-out of the approving device either ends this session or finds
    # the pairing cancelled.
    await lock_accounts(session, pairing.user_id)
    pairing = await _by_poll_secret(session, pairing_id, poll_secret, lock=True)
    state = pairing_state(pairing, now)
    if state != WebPairingStatus.approved.value:
        raise _conflict(state)
    # Still registered, and still signed in: a logout keeps the device.
    approver_live = await session.scalar(
        select(UserDevice.id).where(
            UserDevice.id == pairing.decided_by_device_id,
            UserDevice.deleted_at.is_(None),
            exists().where(
                AuthSession.device_id == UserDevice.id,
                AuthSession.kind == AuthSessionKind.app.value,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            ),
        )
    )
    user = await session.get(User, pairing.user_id) if pairing.user_id else None
    if approver_live is None or user is None or user.status != UserStatus.active.value:
        raise await _cancel_for_no_approver(session, pairing)

    cookie = generate_refresh_token()
    web = AuthSession(
        user_id=user.id,
        device_id=None,
        kind=_WEB,
        approved_by_device_id=pairing.decided_by_device_id,
        client=pairing.client,
        refresh_token_hash=hash_refresh_token(settings.auth_refresh_hmac_key, cookie),
        issued_at=now,
        expires_at=now + timedelta(days=settings.web_session_max_days),
        last_used_at=now,
        first_used_at=now,
    )
    session.add(web)
    await session.flush()
    pairing.status = WebPairingStatus.used.value
    pairing.picked_up_at = now
    pairing.web_session_id = web.id
    access_token, expires_in = _access_token(settings, web, now)
    logger.info(
        "web.session.started",
        session_id=web.id,
        user_id=str(user.id),
        approved_by_device_id=str(pairing.decided_by_device_id),
    )
    return SignedIn(
        access_token=access_token,
        expires_in=expires_in,
        user=user,
        cookie=cookie,
        cookie_max_age=seconds_left(web.expires_at, now),
    )


async def _cancel_for_no_approver(
    session: AsyncSession, pairing: WebPairing
) -> HTTPException:
    """The approval is void: its device signed out or went, or its account
    did. Committed, as the route rolls back on the error it returns."""
    pairing.status = WebPairingStatus.cancelled.value
    await session.commit()
    return _conflict(WebPairingStatus.cancelled.value)


async def cancel(
    session: AsyncSession,
    *,
    pairing_id: uuid.UUID,
    poll_secret: str,
    limiter: SlidingWindowLimiter,
    now: datetime,
) -> None:
    pairing = await _by_poll_secret(session, pairing_id, poll_secret, lock=True)
    _count_poll(limiter, pairing)
    if pairing.status == WebPairingStatus.used.value:
        raise _conflict(WebPairingStatus.used.value)
    if pairing_state(pairing, now) in (
        WebPairingStatus.pending.value,
        WebPairingStatus.approved.value,
    ):
        pairing.status = WebPairingStatus.cancelled.value


async def _by_code(session: AsyncSession, code: str, *, lock: bool) -> WebPairing:
    stmt = select(WebPairing).where(WebPairing.code_hash == _hash(code))
    if lock:
        stmt = stmt.with_for_update()
    pairing = (
        await session.execute(stmt.execution_options(populate_existing=True))
    ).scalar_one_or_none()
    if pairing is None:
        raise _not_found()
    return pairing


def _require_device(device_id: uuid.UUID | None) -> uuid.UUID:
    if device_id is None:
        raise _error(status.HTTP_400_BAD_REQUEST, "device_id_required")
    return device_id


def _decided_by(pairing: WebPairing, user_id: uuid.UUID, device_id: uuid.UUID) -> bool:
    return pairing.user_id == user_id and pairing.decided_by_device_id == device_id


async def inspect(
    session: AsyncSession, *, device_id: uuid.UUID | None, code: str, now: datetime
) -> WebPairing:
    _require_device(device_id)
    pairing = await _by_code(session, code, lock=False)
    state = pairing_state(pairing, now)
    if state != WebPairingStatus.pending.value:
        raise _conflict(state)
    return pairing


async def _require_still_signed_in(
    session: AsyncSession, user_id: uuid.UUID, session_id: int, device: uuid.UUID
) -> None:
    """Under the account lock every sign-in and sign-out takes, the deciding
    session again, still live and still on its device: a sign-out, an
    account deletion or another student's sign-in on the phone that ran
    since `require_user` let the request through has ended it, and the
    decision must not name a device or account that is gone."""
    await lock_accounts(session, user_id)
    signed_in = await session.scalar(
        select(AuthSession.id).where(
            AuthSession.id == session_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.device_id == device,
            exists().where(UserDevice.id == device, UserDevice.deleted_at.is_(None)),
        )
    )
    if signed_in is None:
        raise _error(
            status.HTTP_401_UNAUTHORIZED,
            "session_revoked",
            {"WWW-Authenticate": "Bearer"},
        )


async def approve(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    session_id: int,
    device_id: uuid.UUID | None,
    code: str,
    now: datetime,
) -> WebPairing:
    device = _require_device(device_id)
    await _require_still_signed_in(session, user_id, session_id, device)
    pairing = await _by_code(session, code, lock=True)
    state = pairing_state(pairing, now)
    if state == WebPairingStatus.pending.value:
        pairing.status = WebPairingStatus.approved.value
        pairing.user_id = user_id
        pairing.decided_by_device_id = device
        pairing.decided_at = now
        logger.info("web.pairing.approved", pairing_id=str(pairing.id), user_id=str(user_id))
        return pairing
    if state in (
        WebPairingStatus.approved.value,
        WebPairingStatus.used.value,
    ) and _decided_by(pairing, user_id, device):
        return pairing
    raise _conflict(state)


async def deny(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    session_id: int,
    device_id: uuid.UUID | None,
    code: str,
    now: datetime,
) -> None:
    device = _require_device(device_id)
    await _require_still_signed_in(session, user_id, session_id, device)
    pairing = await _by_code(session, code, lock=True)
    state = pairing_state(pairing, now)
    if state == WebPairingStatus.pending.value:
        pairing.status = WebPairingStatus.denied.value
        pairing.user_id = user_id
        pairing.decided_by_device_id = device
        pairing.decided_at = now
        logger.info("web.pairing.denied", pairing_id=str(pairing.id), user_id=str(user_id))
        return
    if state == WebPairingStatus.denied.value and _decided_by(pairing, user_id, device):
        return
    raise _conflict(state)


# --- the session ------------------------------------------------------------


def _access_token(settings: Settings, web: AuthSession, now: datetime) -> tuple[str, int]:
    """An access token that never outlives the session."""
    ttl = max(
        1,
        min(settings.auth_access_token_ttl_seconds, seconds_left(web.expires_at, now)),
    )
    token = issue_access_token(
        settings.auth_jwt_secret,
        user_id=str(web.user_id),
        session_id=web.id,
        device_id=None,
        ttl_seconds=ttl,
        now=now,
        scope=READ_SCOPE,
    )
    return token, ttl


def _ended(settings: Settings) -> HTTPException:
    return _error(
        status.HTTP_401_UNAUTHORIZED, "web_session_ended", _clearing_cookie(settings)
    )


def _idle_limit(settings: Settings) -> timedelta:
    return timedelta(days=settings.web_session_idle_days)


async def refresh(
    session: AsyncSession,
    settings: Settings,
    *,
    cookie: str | None,
    client_key: str,
    client_network: str,
    session_limiter: SlidingWindowLimiter,
    unknown_limiter: SlidingWindowLimiter,
    now: datetime,
) -> SignedIn:
    """A new access token for the cookie's web session. The cookie stays as
    it is: several tabs refresh side by side."""
    _ensure_configured(settings)
    if not cookie:
        raise _error(status.HTTP_401_UNAUTHORIZED, "web_session_missing")
    found = await session.scalar(
        select(AuthSession.id).where(
            AuthSession.refresh_token_hash
            == hash_refresh_token(settings.auth_refresh_hmac_key, cookie),
            AuthSession.kind == _WEB,
            AuthSession.revoked_at.is_(None),
        )
    )
    if found is None:
        check_limit(
            unknown_limiter,
            f"web-refresh:{client_key}",
            f"web-refresh-network:{client_network}",
        )
        raise _ended(settings)
    check_object_limit(session_limiter, "web-refresh", found)
    web = await session.get(
        AuthSession, found, with_for_update=True, populate_existing=True
    )
    if web is None or web.revoked_at is not None:
        raise _ended(settings)
    reason = await _end_reason(session, settings, web, now)
    if reason is not None:
        web.revoked_at = now
        web.revoked_reason = reason
        # The route's session rolls back on the error; the end must stay.
        await session.commit()
        logger.info("web.session.ended", session_id=found, reason=reason)
        raise _ended(settings)
    user = await session.get(User, web.user_id)
    if user is None or user.status != UserStatus.active.value:
        raise _ended(settings)
    web.last_used_at = now
    access_token, expires_in = _access_token(settings, web, now)
    return SignedIn(access_token=access_token, expires_in=expires_in, user=user)


async def _end_reason(
    session: AsyncSession, settings: Settings, web: AuthSession, now: datetime
) -> str | None:
    """Why the live `web` ends now, or None when it goes on."""
    if now >= web.expires_at or now >= web.last_used_at + _idle_limit(settings):
        return SessionRevokedReason.expired.value
    if web.approved_by_device_id is not None:
        deleted_at = await session.scalar(
            select(UserDevice.deleted_at).where(UserDevice.id == web.approved_by_device_id)
        )
        if deleted_at is not None:
            return SessionRevokedReason.approver_signed_out.value
    return None


async def sign_out(
    session: AsyncSession, settings: Settings, *, cookie: str | None, now: datetime
) -> None:
    if not cookie or not settings.auth_refresh_hmac_key:
        return
    ended = await session.scalar(
        update(AuthSession)
        .where(
            AuthSession.refresh_token_hash
            == hash_refresh_token(settings.auth_refresh_hmac_key, cookie),
            AuthSession.kind == _WEB,
            AuthSession.revoked_at.is_(None),
        )
        .values(
            revoked_at=now,
            revoked_reason=SessionRevokedReason.logout.value,
            last_used_at=now,
        )
        .returning(AuthSession.id)
        .execution_options(synchronize_session=False)
    )
    if ended is not None:
        logger.info("web.session.signed_out", session_id=ended)


# --- the app's list ---------------------------------------------------------


def _live(settings: Settings, now: datetime) -> tuple:
    """A web session that has not ended, by revocation, a limit or its
    approving device signing out."""
    return (
        AuthSession.kind == _WEB,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > now,
        AuthSession.last_used_at > now - _idle_limit(settings),
        or_(
            AuthSession.approved_by_device_id.is_(None),
            exists().where(
                UserDevice.id == AuthSession.approved_by_device_id,
                UserDevice.deleted_at.is_(None),
            ),
        ),
    )


async def list_live(
    session: AsyncSession, settings: Settings, *, user_id: uuid.UUID, now: datetime
) -> list[AuthSession]:
    rows = await session.execute(
        select(AuthSession)
        .where(AuthSession.user_id == user_id, *_live(settings, now))
        .order_by(AuthSession.issued_at.desc(), AuthSession.id.desc())
    )
    return list(rows.scalars())


def idle_expires_at(settings: Settings, web: AuthSession) -> datetime:
    return web.last_used_at + _idle_limit(settings)


async def end_one(
    session: AsyncSession, *, user_id: uuid.UUID, web_session_id: int, now: datetime
) -> None:
    web = await session.scalar(
        select(AuthSession)
        .where(
            AuthSession.id == web_session_id,
            AuthSession.user_id == user_id,
            AuthSession.kind == _WEB,
        )
        .with_for_update()
    )
    if web is None:
        raise _error(status.HTTP_404_NOT_FOUND, "web_session_not_found")
    if web.revoked_at is None:
        web.revoked_at = now
        web.revoked_reason = SessionRevokedReason.ended_by_app.value
        logger.info("web.session.ended", session_id=web.id, reason=web.revoked_reason)


async def end_all(
    session: AsyncSession, settings: Settings, *, user_id: uuid.UUID, now: datetime
) -> int:
    # In id order, as every writer of several web sessions locks them.
    ids = list(
        (
            await session.execute(
                select(AuthSession.id)
                .where(AuthSession.user_id == user_id, *_live(settings, now))
                .order_by(AuthSession.id)
                .with_for_update(of=AuthSession)
            )
        ).scalars()
    )
    if ids:
        await session.execute(
            update(AuthSession)
            .where(in_array(AuthSession.id, ids))
            .values(revoked_at=now, revoked_reason=SessionRevokedReason.ended_by_app.value)
            .execution_options(synchronize_session=False)
        )
        logger.info("web.session.ended", session_ids=sorted(ids), reason="ended_by_app")
    return len(ids)
