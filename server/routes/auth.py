"""/v3 auth endpoints: login, refresh, logout, credential refresh."""

from __future__ import annotations

from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import exists, select

from server.auth.crypto import (
    CredentialCipher,
    CredentialCipherError,
    EncryptedBlob,
    build_credential_aad,
)
from server.auth.dependencies import AnyAppVersionDep
from server.auth.models import (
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
    UserOut,
)
from server.db import SessionDep
from server.syncjobs.credentials import revive_credentials

router = APIRouter(prefix="/auth", tags=["auth"])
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
    """Accept a fresh Moodle token from the app (called on every foreground).
    Verifies the token against Moodle, then updates the encrypted credential
    blob and auto-revives disabled sync jobs so a token-invalid outage heals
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
        return UpdateCredentialsResponse(updated=False)

    account = (
        await session.execute(
            select(ExternalAccount).where(ExternalAccount.user_id == auth.user_id)
        )
    ).scalar_one_or_none()
    if account is None:
        return UpdateCredentialsResponse(updated=False)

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
        return UpdateCredentialsResponse(updated=False)

    # Read again, locked: the account may have changed, or gone, while Moodle
    # answered, and a sync run's invalidation must not land between here and commit.
    account = await session.get(
        ExternalAccount, account.id, populate_existing=True, with_for_update=True
    )
    if account is None:
        return UpdateCredentialsResponse(updated=False)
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
        return UpdateCredentialsResponse(updated=False)
    credential = await session.get(ExternalAccountCredential, account.id)
    now = datetime.now(UTC)
    tokens = {
        "moodle_token": payload.moodle_token,
        "moodle_private_token": payload.moodle_private_token,
    }
    # An app sends its token on every return to the foreground, most often
    # the one already stored.
    if credential is None or not _holds(cipher, credential, tokens):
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
    return UpdateCredentialsResponse(updated=True)


def _holds(
    cipher: CredentialCipher, credential: ExternalAccountCredential, tokens: dict
) -> bool:
    """Whether the stored credential is these tokens under the active key."""
    if credential.encryption_key_id != cipher.active_key_id:
        return False
    try:
        stored = cipher.decrypt(
            EncryptedBlob(
                key_id=credential.encryption_key_id,
                nonce=credential.nonce,
                ciphertext=credential.ciphertext,
                aad=credential.aad,
            )
        )
    except CredentialCipherError:
        return False
    cache = stored.get("token_cache") or {}
    return all(cache.get(name) == value for name, value in tokens.items())


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(auth: AnyAppVersionDep, session: SessionDep) -> None:
    """Revoke the calling session. Idempotent — repeated logouts 204."""
    await service.logout(session, session_id=auth.session_id)
