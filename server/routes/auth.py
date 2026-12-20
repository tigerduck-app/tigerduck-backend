"""/v3 auth endpoints: login, refresh, logout, credential refresh."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import exists, select

from server.auth.crypto import CredentialCipher, build_credential_aad
from server.auth.dependencies import AnyAppVersionDep
from server.auth.models import (
    CredentialStatus,
    ExternalAccount,
    ExternalAccountCredential,
    UserDevice,
)

from server.auth import refusals, service
from server.auth.moodle import display_name_from
from server.auth.schemas import (
    LoginRequest,
    LoginResponse,
    RefreshRequest,
    RefreshResponse,
    UpdateCredentialsRequest,
    UpdateCredentialsResponse,
    UpdateCredentialsV4Response,
    UserOut,
)
from server.db import SessionDep
from server.syncjobs.credentials import credential_holds, revive_credentials

router = APIRouter(prefix="/auth", tags=["auth"])
# /v4's own variants of this router's routes (server/main.py, `_mount_api_v4`).
v4_router = APIRouter(prefix="/auth", tags=["auth"])
logger = structlog.get_logger(__name__)

# Per-IP rate limit for /auth/refresh — separate from login_limiter so
# the two windows don't interfere with each other.
_REFRESH_MAX_ATTEMPTS = 10
_REFRESH_WINDOW_SECONDS = 60

# Per-user rate limit for PATCH /auth/credentials — every call makes a live
# Moodle verification, so an unthrottled loop would amplify traffic against
# NTUST Moodle. Legitimate traffic is one call per app foreground.
_CREDENTIALS_MAX_ATTEMPTS = 10
_CREDENTIALS_WINDOW_SECONDS = 300
# The stored token, sent again this soon after Moodle last accepted it, is
# taken without asking Moodle: apps send it on every return to the foreground.
CREDENTIALS_RECHECK_AFTER = timedelta(hours=24)


def _client_ip(request: Request) -> str:
    # The proxy headers middleware (`forwarded_allow_ips`) has already put
    # the client's address here when a trusted proxy sent the request.
    return request.client.host if request.client else "unknown"


@router.post("/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest, request: Request, session: SessionDep
) -> LoginResponse:
    state = request.app.state
    try:
        result = await service.login(
            session,
            state.settings,
            state.moodle_verifier,
            state.login_limiter,
            state.credential_cipher,
            student_id=payload.student_id,
            moodle_token=payload.moodle_token,
            moodle_private_token=payload.moodle_private_token,
            device_info=payload.device_info,
            client_ip=_client_ip(request),
        )
    except HTTPException as refused:
        if refusals.is_refusal(refused.status_code):
            await session.rollback()
            await refusals.record_login_refusal(
                state.session_factory,
                str(refused.detail),
                student_id=payload.student_id,
                client_device_id=payload.device_info.client_device_id,
            )
        raise
    # The sign-in is stored first, so a failed name write cannot cost it.
    await session.commit()
    stored = await service.try_store_display_name(
        state.session_factory, result.user.id, result.fullname
    )
    return LoginResponse(
        access_token=result.access_token,
        refresh_token=result.refresh_token,
        expires_in=result.expires_in,
        user=UserOut(
            id=str(result.user.id),
            student_id=result.user.student_id,
            display_name=(
                (stored and display_name_from(result.fullname))
                or result.user.display_name
            ),
        ),
        device_id=str(result.device.id),
    )


@router.post("/refresh", response_model=RefreshResponse)
async def refresh(
    payload: RefreshRequest, request: Request, session: SessionDep
) -> RefreshResponse:
    ip = _client_ip(request)
    limiter = request.app.state.refresh_limiter
    if not limiter.allow(ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many refresh attempts, try again later",
        )
    limiter.record(ip)
    settings = request.app.state.settings
    try:
        result = await service.refresh(session, settings, refresh_token=payload.refresh_token)
    except HTTPException as refused:
        if settings.auth_refresh_hmac_key and refusals.is_refusal(refused.status_code):
            await session.rollback()
            await refusals.record_refresh_refusal(
                request.app.state.session_factory,
                settings.auth_refresh_hmac_key,
                str(refused.detail),
                refresh_token=payload.refresh_token,
            )
        raise
    return RefreshResponse(
        access_token=result.access_token,
        refresh_token=result.refresh_token,
        expires_in=result.expires_in,
    )


@router.patch("/credentials", response_model=UpdateCredentialsResponse)
async def update_credentials(
    payload: UpdateCredentialsRequest,
    auth: AnyAppVersionDep,
    request: Request,
    session: SessionDep,
) -> UpdateCredentialsResponse:
    """Accept a fresh Moodle token from the app (called on every foreground)."""
    updated, _ = await _update_credentials(payload, auth, request, session)
    return UpdateCredentialsResponse(updated=updated)


@v4_router.patch("/credentials", response_model=UpdateCredentialsV4Response)
async def update_credentials_v4(
    payload: UpdateCredentialsRequest,
    auth: AnyAppVersionDep,
    request: Request,
    session: SessionDep,
) -> UpdateCredentialsV4Response:
    """As /v3's, also saying whether Moodle was asked this time."""
    updated, verified = await _update_credentials(payload, auth, request, session)
    return UpdateCredentialsV4Response(updated=updated, verified=verified)


async def _update_credentials(
    payload: UpdateCredentialsRequest,
    auth: AnyAppVersionDep,
    request: Request,
    session: SessionDep,
) -> tuple[bool, bool]:
    """Whether the token is stored, and whether Moodle was asked. The token
    Moodle accepted for the account within `CREDENTIALS_RECHECK_AFTER` is
    taken as it is. Any other is verified against Moodle, then stored, and
    the sync jobs a token failure disabled come back, so an outage heals
    the moment the user opens the app."""
    limiter = request.app.state.credentials_limiter
    limit_key = f"credentials:{auth.user_id}"
    if not limiter.allow(limit_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too_many_credential_updates",
        )
    limiter.record(limit_key)

    cipher: CredentialCipher | None = request.app.state.credential_cipher
    if cipher is None:
        return False, False

    # Locked, so a sync run still marking the token invalid is waited for, not read past.
    account = (
        await session.execute(
            select(ExternalAccount)
            .where(ExternalAccount.user_id == auth.user_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if account is None:
        return False, False
    credential = await session.get(ExternalAccountCredential, account.id)
    tokens = {
        "moodle_token": payload.moodle_token,
        "moodle_private_token": payload.moodle_private_token,
    }
    checked_at = account.last_auth_success_at
    failed_at = account.last_auth_failure_at
    if (
        account.credential_status == CredentialStatus.active.value
        and checked_at is not None
        and datetime.now(UTC) - checked_at < CREDENTIALS_RECHECK_AFTER
        # Not refused by a sync run since: the portal's Reset Moodle sign-in
        # makes a refused token active again without asking Moodle.
        and (failed_at is None or failed_at < checked_at)
        and credential is not None
        and credential_holds(cipher, credential, tokens)
    ):
        await session.commit()
        return True, False
    read_nonce = None if credential is None else credential.nonce

    # Committed first, so no connection or row lock is held while Moodle answers.
    await session.commit()
    # Same live check as login: without it, a stale token would keep
    # flipping the account back to `active` and re-arming disabled sync
    # jobs with attempts=0, defeating the worker's back-off. The endpoint
    # retries on the next app foreground, so a failed check is a no-op
    # rather than an error.
    verify = await request.app.state.moodle_verifier.verify(
        token=payload.moodle_token, student_id=account.external_user_id
    )
    if not verify.ok:
        logger.info(
            "auth.credentials.moodle_rejected",
            user_id=str(auth.user_id),
            error=verify.error,
        )
        if verify.error != "unreachable":
            await refusals.record_refusal(
                request.app.state.session_factory,
                "credentials",
                f"moodle_{verify.error or 'rejected'}",
                user_id=auth.user_id,
                device_id=auth.device_id,
            )
        return False, True

    # Read again, locked: the account may have changed, or gone, while Moodle
    # answered, and a sync run's invalidation must not land between here and commit.
    account = await session.get(
        ExternalAccount, account.id, populate_existing=True, with_for_update=True
    )
    if account is None:
        return False, True
    # The last device may have signed out while Moodle answered, dropping
    # the token (service.forget_credentials_once_signed_out); keep it dropped.
    signed_in = await session.scalar(
        select(
            exists().where(
                UserDevice.user_id == auth.user_id, UserDevice.deleted_at.is_(None)
            )
        )
    )
    if not signed_in:
        return False, True
    credential = await session.get(
        ExternalAccountCredential, account.id, populate_existing=True
    )
    holds = credential is not None and credential_holds(cipher, credential, tokens)
    # Another request stored a different token, or signed in, while Moodle
    # answered: this check is of an older one and must not replace it. The
    # sync worker makes the same check (`_rejected_token_still_stored` in
    # server/syncjobs/executor.py).
    if not holds and (
        account.last_auth_success_at != checked_at
        or (None if credential is None else credential.nonce) != read_nonce
    ):
        return False, True
    now = datetime.now(UTC)
    if not holds:
        encrypted = cipher.encrypt(
            {"token_cache": {**tokens, "obtained_at": now.isoformat()}},
            build_credential_aad(account.id, account.provider),
        )
        if credential is None:
            credential = ExternalAccountCredential(
                external_account_id=account.id,
                encryption_key_id=encrypted.key_id,
                ciphertext=encrypted.ciphertext,
                nonce=encrypted.nonce,
                aad=encrypted.aad,
            )
            session.add(credential)
        else:
            credential.encryption_key_id = encrypted.key_id
            credential.ciphertext = encrypted.ciphertext
            credential.nonce = encrypted.nonce
            credential.aad = encrypted.aad
            credential.rotated_at = now

    account.last_auth_success_at = now
    await revive_credentials(session, account)
    # The token is stored first, so a failed name write cannot cost it.
    await session.commit()
    await service.try_store_display_name(
        request.app.state.session_factory, auth.user_id, verify.fullname
    )
    return True, True


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(auth: AnyAppVersionDep, session: SessionDep) -> None:
    """Revoke the calling session. Idempotent — repeated logouts 204."""
    await service.logout(session, session_id=auth.session_id)
