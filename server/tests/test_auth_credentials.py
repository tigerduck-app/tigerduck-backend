"""End-to-end tests for PATCH /v3/auth/credentials and its /v4 variant."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import structlog
from sqlalchemy import delete, select, text, update
from structlog.testing import capture_logs

from server.auth import service

from server.auth.models import ExternalAccount, ExternalAccountCredential, User
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier
from server.db import build_session_factory
from server.syncjobs.models import SyncJob

pytestmark = pytest.mark.asyncio(loop_scope="session")

LOGIN_BODY = {
    "student_id": "B11015000",
    "password": "pw",
    "moodle_token": "moodle-tok-1",
    "device_info": {"client_device_id": "iphone-abc", "platform": "ios"},
}


def allow_moodle(client, fullname: str | None = None) -> None:
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="b11015000", fullname=fullname)
    )


def deny_moodle(
    client, error: str = "invalid_token", fullname: str | None = None
) -> None:
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=False, error=error, fullname=fullname)
    )


async def _login(client) -> dict:
    allow_moodle(client)
    response = await client.post("/v3/auth/login", json=LOGIN_BODY)
    assert response.status_code == 200, response.text
    return response.json()


async def _mark_account_invalid_with_disabled_jobs(client) -> None:
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        account = (
            await session.execute(select(ExternalAccount))
        ).scalar_one()
        account.credential_status = "invalid"
        await session.execute(
            update(SyncJob).values(status="disabled", attempts=3)
        )
        await session.commit()


async def test_rejected_token_does_not_activate_or_revive(client) -> None:
    login = await _login(client)
    await _mark_account_invalid_with_disabled_jobs(client)

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        original_ciphertext = (
            await session.execute(select(ExternalAccountCredential))
        ).scalar_one().ciphertext

    deny_moodle(client)
    response = await client.patch(
        "/v3/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": "stale-tok"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["updated"] is False

    async with factory() as session:
        account = (
            await session.execute(select(ExternalAccount))
        ).scalar_one()
        assert account.credential_status == "invalid"

        jobs = (await session.execute(select(SyncJob))).scalars().all()
        assert jobs
        for job in jobs:
            assert job.status == "disabled"
            assert job.attempts == 3

        credential = (
            await session.execute(select(ExternalAccountCredential))
        ).scalar_one()
        assert credential.ciphertext == original_ciphertext
        assert credential.rotated_at is None


async def test_unreachable_moodle_does_not_activate_or_revive(client) -> None:
    login = await _login(client)
    await _mark_account_invalid_with_disabled_jobs(client)

    deny_moodle(client, error="unreachable")
    response = await client.patch(
        "/v3/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": "maybe-fine-tok"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["updated"] is False

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        account = (
            await session.execute(select(ExternalAccount))
        ).scalar_one()
        assert account.credential_status == "invalid"
        jobs = (await session.execute(select(SyncJob))).scalars().all()
        assert all(j.status == "disabled" for j in jobs)


async def test_verified_token_activates_and_revives(client) -> None:
    login = await _login(client)
    await _mark_account_invalid_with_disabled_jobs(client)

    allow_moodle(client)
    response = await client.patch(
        "/v3/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": "fresh-tok"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["updated"] is True

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        account = (
            await session.execute(select(ExternalAccount))
        ).scalar_one()
        assert account.credential_status == "active"
        assert account.last_auth_success_at is not None

        jobs = (await session.execute(select(SyncJob))).scalars().all()
        assert jobs
        for job in jobs:
            assert job.status == "pending"
            assert job.attempts == 0

        credential = (
            await session.execute(select(ExternalAccountCredential))
        ).scalar_one()
        assert credential.rotated_at is not None


async def test_credentials_rate_limited_per_user(client) -> None:
    """A new token is verified against Moodle, so the endpoint must throttle
    per user to prevent amplification against NTUST Moodle."""
    from server.routes.auth import _CREDENTIALS_MAX_ATTEMPTS

    login = await _login(client)
    allow_moodle(client)

    headers = {"Authorization": f"Bearer {login['access_token']}"}
    for _ in range(_CREDENTIALS_MAX_ATTEMPTS):
        response = await client.patch(
            "/v3/auth/credentials", headers=headers, json={"moodle_token": "tok"}
        )
        assert response.status_code == 200, response.text

    response = await client.patch(
        "/v3/auth/credentials", headers=headers, json={"moodle_token": "tok"}
    )
    assert response.status_code == 429


class _PoolWatchingVerifier:
    """Accepts every token, noting how many pooled connections are checked
    out while it answers."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.checked_out: int | None = None

    async def verify(self, *, token: str, student_id: str) -> MoodleVerifyResult:
        self.checked_out = self.engine.pool.checkedout()
        return MoodleVerifyResult(ok=True, username=student_id.lower())


async def test_waiting_on_moodle_holds_no_connection(client) -> None:
    login = await _login(client)
    verifier = _PoolWatchingVerifier(client.app.state.engine)
    client.app.state.moodle_verifier = verifier

    response = await client.patch(
        "/v3/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": "fresh-tok"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["updated"] is True
    assert verifier.checked_out == 0


class _AccountDeletingVerifier:
    """Accepts every token, deleting the account while it answers."""

    def __init__(self, engine) -> None:
        self.engine = engine

    async def verify(self, *, token: str, student_id: str) -> MoodleVerifyResult:
        async with self.engine.begin() as conn:
            await conn.execute(delete(ExternalAccount))
        return MoodleVerifyResult(ok=True, username=student_id.lower())


async def test_an_account_deleted_while_moodle_answers_is_not_updated(client) -> None:
    login = await _login(client)
    client.app.state.moodle_verifier = _AccountDeletingVerifier(client.app.state.engine)

    response = await client.patch(
        "/v3/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": "fresh-tok"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["updated"] is False


async def _refresh_with_name(client, login: dict, fullname: str | None) -> None:
    allow_moodle(client, fullname=fullname)
    response = await client.patch(
        "/v3/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": "fresh-tok"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["updated"] is True


async def _stored_name_and_row_version(client) -> tuple[str | None, int]:
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        row = (
            await session.execute(
                select(User.display_name, text("users.xmin::text::bigint"))
            )
        ).one()
        return row[0], row[1]


async def test_a_credential_refresh_stores_the_moodle_full_name(client) -> None:
    login = await _login(client)

    await _refresh_with_name(client, login, "  Test Student  ")

    name, _ = await _stored_name_and_row_version(client)
    assert name == "Test Student"


@pytest.mark.parametrize("fullname", [None, "", "   "])
async def test_a_refresh_without_a_full_name_keeps_the_stored_one(
    client, fullname
) -> None:
    login = await _login(client)
    await _refresh_with_name(client, login, "Test Student")

    await _refresh_with_name(client, login, fullname)

    name, _ = await _stored_name_and_row_version(client)
    assert name == "Test Student"


async def test_a_refresh_cuts_a_long_full_name_to_the_column(client) -> None:
    login = await _login(client)

    await _refresh_with_name(client, login, "名" * 200)

    name, _ = await _stored_name_and_row_version(client)
    assert name == "名" * 128


async def test_a_refresh_with_the_same_name_leaves_the_row_alone(client) -> None:
    login = await _login(client)
    await _refresh_with_name(client, login, "Test Student")
    _, version = await _stored_name_and_row_version(client)

    await _refresh_with_name(client, login, " Test Student ")

    assert await _stored_name_and_row_version(client) == ("Test Student", version)


async def test_a_name_the_database_refuses_keeps_the_refreshed_token(
    client, monkeypatch
) -> None:
    login = await _login(client)
    await _mark_account_invalid_with_disabled_jobs(client)

    monkeypatch.setattr(service, "logger", structlog.get_logger(service.__name__))
    with capture_logs() as logs:
        # Postgres refuses a NUL in text, so the name write fails for real.
        await _refresh_with_name(client, login, "Test\x00Student")

    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        account = (await session.execute(select(ExternalAccount))).scalar_one()
        assert account.credential_status == "active"
        jobs = (await session.execute(select(SyncJob))).scalars().all()
        assert jobs and all(job.status == "pending" for job in jobs)
        credential = (
            await session.execute(select(ExternalAccountCredential))
        ).scalar_one()
        assert credential.rotated_at is not None
    name, _ = await _stored_name_and_row_version(client)
    assert name is None
    assert any(e["event"] == "auth.display_name.not_stored" for e in logs)
    assert "Student" not in repr(logs)


@pytest.mark.parametrize("error", ["invalid_token", "username_mismatch"])
async def test_a_rejected_refresh_stores_no_name(client, error) -> None:
    login = await _login(client)
    await _refresh_with_name(client, login, "Test Student")

    deny_moodle(client, error=error, fullname="Other Student")
    response = await client.patch(
        "/v3/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": "rejected-tok"},
    )
    assert response.json()["updated"] is False
    name, _ = await _stored_name_and_row_version(client)
    assert name == "Test Student"


async def test_a_refresh_with_the_stored_token_leaves_the_credential_alone(client) -> None:
    login = await _login(client)
    headers = {"Authorization": f"Bearer {login['access_token']}"}
    factory = build_session_factory(client.app.state.engine)

    async def stored() -> tuple:
        async with factory() as session:
            row = (await session.execute(select(ExternalAccountCredential))).scalar_one()
            return row.nonce, row.ciphertext, row.rotated_at

    before = await stored()
    await _mark_account_invalid_with_disabled_jobs(client)
    same = await client.patch(
        "/v3/auth/credentials", headers=headers, json={"moodle_token": LOGIN_BODY["moodle_token"]}
    )

    # Verified again, so the account and its jobs come back as with a new token.
    assert same.json()["updated"] is True
    assert await stored() == before
    async with factory() as session:
        assert (await session.execute(select(ExternalAccount))).scalar_one().credential_status == "active"

    private = await client.patch(
        "/v3/auth/credentials", headers=headers,
        json={"moodle_token": LOGIN_BODY["moodle_token"], "moodle_private_token": "private"},
    )
    assert private.json()["updated"] is True
    with_private = await stored()
    assert with_private[0] != before[0]

    other = await client.patch("/v3/auth/credentials", headers=headers, json={"moodle_token": "tok-2"})
    assert other.json()["updated"] is True
    assert (await stored())[0] != with_private[0]


class _CountingVerifier:
    """Accepts every token, counting the checks."""

    def __init__(self) -> None:
        self.tokens: list[str] = []

    async def verify(self, *, token: str, student_id: str) -> MoodleVerifyResult:
        self.tokens.append(token)
        return MoodleVerifyResult(ok=True, username=student_id.lower())


async def _account_and_credential(client) -> tuple:
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        account = (await session.execute(select(ExternalAccount))).scalar_one()
        credential = (await session.execute(select(ExternalAccountCredential))).scalar_one()
        return (
            account.credential_status,
            account.last_auth_success_at,
            credential.nonce,
            credential.rotated_at,
        )


@pytest.mark.parametrize("prefix", ["/v3", "/v4"])
async def test_the_stored_token_checked_lately_is_taken_without_moodle(client, prefix) -> None:
    login = await _login(client)
    verifier = _CountingVerifier()
    client.app.state.moodle_verifier = verifier
    before = await _account_and_credential(client)

    response = await client.patch(
        f"{prefix}/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": LOGIN_BODY["moodle_token"]},
    )

    assert response.status_code == 200, response.text
    expected = {"updated": True} if prefix == "/v3" else {"updated": True, "verified": False}
    assert response.json() == expected
    assert verifier.tokens == []
    assert await _account_and_credential(client) == before


@pytest.mark.parametrize("prefix", ["/v3", "/v4"])
async def test_a_new_token_is_checked_with_moodle(client, prefix) -> None:
    login = await _login(client)
    verifier = _CountingVerifier()
    client.app.state.moodle_verifier = verifier

    response = await client.patch(
        f"{prefix}/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json={"moodle_token": "fresh-tok"},
    )

    expected = {"updated": True} if prefix == "/v3" else {"updated": True, "verified": True}
    assert response.json() == expected
    assert verifier.tokens == ["fresh-tok"]


@pytest.mark.parametrize(
    "state", ["invalid", "reset_after_a_refusal", "checked_25_hours_ago", "private_token_differs"]
)
async def test_the_stored_token_is_checked_again_when_it_cannot_be_taken(client, state) -> None:
    login = await _login(client)
    factory = build_session_factory(client.app.state.engine)
    body = {"moodle_token": LOGIN_BODY["moodle_token"]}
    async with factory() as session:
        account = (await session.execute(select(ExternalAccount))).scalar_one()
        if state == "invalid":
            # Committed before the request, as a sync run marking the token invalid would be.
            account.credential_status = "invalid"
        elif state == "reset_after_a_refusal":
            # A sync run's refusal, then the portal's Reset Moodle sign-in.
            account.last_auth_failure_at = account.last_auth_success_at + timedelta(minutes=1)
        elif state == "checked_25_hours_ago":
            account.last_auth_success_at -= timedelta(hours=25)
        else:
            body["moodle_private_token"] = "private"
        await session.commit()
    verifier = _CountingVerifier()
    client.app.state.moodle_verifier = verifier

    response = await client.patch(
        "/v4/auth/credentials",
        headers={"Authorization": f"Bearer {login['access_token']}"},
        json=body,
    )

    assert response.json() == {"updated": True, "verified": True}
    assert verifier.tokens == [LOGIN_BODY["moodle_token"]]
    status_after, checked_after, *_ = await _account_and_credential(client)
    assert status_after == "active"
    assert datetime.now(UTC) - checked_after < timedelta(minutes=1)


class _OvertakenVerifier:
    """Accepts every token. While it first answers for `slow`, the same
    user's other device stores `fast` through the route."""

    def __init__(self, client, headers: dict, slow: str, fast: str) -> None:
        self.client = client
        self.headers = headers
        self.slow = slow
        self.fast = fast
        self.overtaken = False

    async def verify(self, *, token: str, student_id: str) -> MoodleVerifyResult:
        if token == self.slow and not self.overtaken:
            self.overtaken = True
            overtaking = await self.client.patch(
                "/v3/auth/credentials", headers=self.headers, json={"moodle_token": self.fast}
            )
            assert overtaking.json() == {"updated": True}
        return MoodleVerifyResult(ok=True, username=student_id.lower())


async def test_a_slower_check_of_an_older_token_does_not_replace_a_newer_one(client) -> None:
    login = await _login(client)
    headers = {"Authorization": f"Bearer {login['access_token']}"}
    client.app.state.moodle_verifier = _OvertakenVerifier(client, headers, "tok-a", "tok-b")

    response = await client.patch(
        "/v4/auth/credentials", headers=headers, json={"moodle_token": "tok-a"}
    )

    assert response.json() == {"updated": False, "verified": True}
    verifier = _CountingVerifier()
    client.app.state.moodle_verifier = verifier
    stored_b = await client.patch(
        "/v4/auth/credentials", headers=headers, json={"moodle_token": "tok-b"}
    )
    assert stored_b.json() == {"updated": True, "verified": False}
    assert verifier.tokens == []


async def test_two_checks_of_the_same_token_both_store_it(client) -> None:
    login = await _login(client)
    headers = {"Authorization": f"Bearer {login['access_token']}"}
    client.app.state.moodle_verifier = _OvertakenVerifier(client, headers, "tok-a", "tok-a")

    response = await client.patch(
        "/v4/auth/credentials", headers=headers, json={"moodle_token": "tok-a"}
    )

    assert response.json() == {"updated": True, "verified": True}
