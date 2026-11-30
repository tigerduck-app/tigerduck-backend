"""Credential blob handling for the sync worker (token-only, no password)."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from server.auth.crypto import CredentialCipher, build_credential_aad
from server.auth.models import (
    ExternalAccount,
    ExternalAccountCredential,
    PushJob,
    User,
    UserDevice,
)
from server.db import build_session_factory
from server.push.retention import DEDUPE_KEY_HOLD, release_held_keys
from server.syncjobs.credentials import (
    CredentialInvalid,
    load_credential_blob,
    mark_credentials_invalid,
)
from server.syncjobs.models import SyncJob

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _cipher() -> CredentialCipher:
    return CredentialCipher(
        keys={"v1": base64.b64encode(b"0" * 32).decode()}, active_key_id="v1"
    )


async def _setup(session, cipher):
    user = User(student_id="b11203058")
    session.add(user)
    await session.flush()
    # An iPhone with course sync on: without one, `mark_credentials_invalid`
    # queues no push at all (spec §4.5 — nothing else can repair the
    # credential). The gate itself is covered in `test_reauth_push.py`;
    # here the device is only present so the notification path runs.
    session.add(
        UserDevice(
            user_id=user.id,
            client_device_id="iphone-1",
            platform="ios",
            cloud_sync_enabled=True,
        )
    )
    account = ExternalAccount(
        user_id=user.id, provider="ntust_sso", external_user_id="b11203058"
    )
    session.add(account)
    await session.flush()
    blob = cipher.encrypt(
        {"token_cache": {"moodle_token": "old-tok"}},
        build_credential_aad(account.id, "ntust_sso"),
    )
    session.add(
        ExternalAccountCredential(
            external_account_id=account.id,
            encryption_key_id=blob.key_id,
            ciphertext=blob.ciphertext,
            nonce=blob.nonce,
            aad=blob.aad,
        )
    )
    job = SyncJob(
        user_id=user.id,
        external_account_id=account.id,
        job_type="moodle_assignments",
    )
    session.add(job)
    await session.commit()
    return user, account, job


async def test_load_credential_blob_roundtrip(db_session):
    cipher = _cipher()
    _, account, _ = await _setup(db_session, cipher)
    loaded_account, blob = await load_credential_blob(
        db_session, cipher, external_account_id=account.id
    )
    assert loaded_account.id == account.id
    assert blob["token_cache"]["moodle_token"] == "old-tok"


async def test_load_rejects_non_active_credential_status(db_session):
    cipher = _cipher()
    _, account, _ = await _setup(db_session, cipher)
    account.credential_status = "invalid"
    await db_session.commit()
    with pytest.raises(CredentialInvalid):
        await load_credential_blob(
            db_session, cipher, external_account_id=account.id
        )


async def test_mark_credentials_invalid_disables_and_notifies(db_session):
    cipher = _cipher()
    user, account, job = await _setup(db_session, cipher)
    await mark_credentials_invalid(
        db_session,
        account=account,
        user_id=user.id,
        error="credential_invalid",
    )
    await db_session.commit()

    assert account.credential_status == "invalid"
    assert account.last_auth_error == "credential_invalid"
    refreshed_job = await db_session.get(SyncJob, job.id)
    await db_session.refresh(refreshed_job)
    assert refreshed_job.status == "disabled"

    push = (
        await db_session.execute(
            select(PushJob).where(PushJob.user_id == user.id)
        )
    ).scalar_one()
    assert push.channel == "system"
    assert push.scenario == "reauth_required"
    assert push.dedupe_key == f"system:account:{account.id}:reauth_required"
    # Routing only — the copy is resolved per recipient device at send time.
    assert push.payload["kind"] == "reauth_required"

    # Idempotent: second invalidation does not duplicate the push job.
    await mark_credentials_invalid(
        db_session, account=account, user_id=user.id, error="credential_invalid"
    )
    await db_session.commit()
    pushes = (
        (
            await db_session.execute(
                select(PushJob).where(PushJob.user_id == user.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(pushes) == 1


async def test_a_later_credential_that_fails_prompts_again(db_session):
    """A sent prompt keeps its key for a week (DEDUPE_KEY_HOLD), so a
    fixed key left a student whose next token failed that week unprompted
    (#91)."""
    cipher = _cipher()
    user, account, _ = await _setup(db_session, cipher)
    signed_in = datetime.now(UTC) - timedelta(days=2)
    account.last_auth_success_at = signed_in
    await mark_credentials_invalid(
        db_session, account=account, user_id=user.id, error="credential_invalid"
    )
    await db_session.commit()
    first = (
        await db_session.execute(select(PushJob).where(PushJob.user_id == user.id))
    ).scalar_one()
    first.status = "sent"
    # The app signs in again and stores a new token, which fails in turn.
    account.credential_status = "active"
    account.last_auth_success_at = signed_in + timedelta(days=1)
    await db_session.commit()

    await mark_credentials_invalid(
        db_session, account=account, user_id=user.id, error="credential_invalid"
    )
    await db_session.commit()

    keys = (
        await db_session.execute(
            select(PushJob.dedupe_key).where(PushJob.user_id == user.id)
        )
    ).scalars()
    assert len(set(keys)) == 2


async def test_a_sent_prompt_lets_its_key_go_a_week_after_it_went_out(
    db_session, prepared_engine
):
    """Finished jobs are kept a year, and a sent prompt's key without the
    credential's time in it held off the next prompt for as long."""
    cipher = _cipher()
    user, account, _ = await _setup(db_session, cipher)
    assert account.last_auth_success_at is None
    factory = build_session_factory(prepared_engine)

    async def prompts() -> list[tuple[str, datetime]]:
        rows = await db_session.execute(
            select(PushJob.dedupe_key, PushJob.updated_at)
            .where(PushJob.user_id == user.id)
            .order_by(PushJob.id)
            .execution_options(populate_existing=True)
        )
        return [tuple(row) for row in rows]

    async def fail_again() -> None:
        await mark_credentials_invalid(
            db_session, account=account, user_id=user.id, error="credential_invalid"
        )
        await db_session.commit()

    await fail_again()
    first = (await db_session.execute(select(PushJob))).scalar_one()
    key = first.dedupe_key
    first.status = "sent"
    first.updated_at = datetime.now(UTC) - DEDUPE_KEY_HOLD + timedelta(hours=1)
    await db_session.commit()
    assert await release_held_keys(factory) == 0
    await fail_again()
    assert [k for k, _ in await prompts()] == [key]

    sent_at = datetime.now(UTC) - DEDUPE_KEY_HOLD - timedelta(hours=1)
    first.updated_at = sent_at
    await db_session.commit()
    assert await release_held_keys(factory) == 1
    await fail_again()

    rows = await prompts()
    assert [k for k, _ in rows] == [f"{key}:finished:{first.id}", key]
    # Its settling time stays, which the portal and the exporter read.
    assert rows[0][1] == sent_at
