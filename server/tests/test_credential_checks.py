"""Checks of one account's Moodle token that overlap: sign-ins,
PATCH /auth/credentials and sync runs, and the name each gives."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select, text, update

from server.auth import service
from server.auth.models import (
    ExternalAccount,
    ExternalAccountCredential,
    User,
    UserDevice,
)
from server.auth.moodle import MoodleVerifyResult
from server.db import build_session_factory
from server.syncjobs import executor
from server.syncjobs.credentials import credential_holds, mark_credentials_invalid
from server.syncjobs.models import SyncJob
from server.tests.test_credential_forget_race import _until
from server.tests.test_syncjobs_executor import _worker

pytestmark = pytest.mark.asyncio(loop_scope="session")


class _Moodle:
    """Accepts every token under `name`; `meanwhile` runs while its first
    check waits for the answer."""

    def __init__(self, name: str | None = None, meanwhile=None) -> None:
        self.name = name
        self.meanwhile = meanwhile

    async def verify(self, *, token: str, student_id: str) -> MoodleVerifyResult:
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile is not None:
            await meanwhile()
        return MoodleVerifyResult(ok=True, username=student_id.lower(), fullname=self.name)


async def _sign_in(client, device: str, token: str, name: str | None = None, meanwhile=None):
    client.app.state.moodle_verifier = _Moodle(name, meanwhile)
    response = await client.post(
        "/v3/auth/login",
        json={
            "student_id": "B11015000",
            "moodle_token": token,
            "device_info": {"client_device_id": device, "platform": "ios"},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _bearer(login: dict) -> dict:
    return {"Authorization": f"Bearer {login['access_token']}"}


async def _send(client, login: dict, token: str, name: str | None = None, meanwhile=None) -> bool:
    client.app.state.moodle_verifier = _Moodle(name, meanwhile)
    response = await client.patch(
        "/v4/auth/credentials", headers=_bearer(login), json={"moodle_token": token}
    )
    assert response.status_code == 200, response.text
    return response.json()["updated"]


async def _refuse_stored(client) -> None:
    """What a sync run does once Moodle refuses the stored token."""
    async with client.app.state.session_factory() as session:
        account = (await session.execute(select(ExternalAccount).with_for_update())).scalar_one()
        await mark_credentials_invalid(
            session, account=account, user_id=account.user_id, error="credential_invalid"
        )
        await session.commit()


async def _state(client, token: str) -> tuple[bool, str, set[str], str | None]:
    """Whether `token` is the stored one, the credential's status, the jobs'
    statuses and the student's name."""
    async with client.app.state.session_factory() as session:
        credential = (await session.execute(select(ExternalAccountCredential))).scalar_one()
        return (
            credential_holds(
                client.app.state.credential_cipher, credential, {"moodle_token": token}
            ),
            await session.scalar(select(ExternalAccount.credential_status)),
            set((await session.execute(select(SyncJob.status))).scalars()),
            await session.scalar(select(User.display_name)),
        )


async def test_a_token_refused_while_its_check_waits_is_not_revived(client) -> None:
    login = await _sign_in(client, "iphone", "tok-1", "First")

    assert not await _send(client, login, "tok-2", "Second", lambda: _refuse_stored(client))
    assert await _state(client, "tok-1") == (True, "invalid", {"disabled"}, "First")

    assert await _send(client, login, "tok-2", "Second")
    assert await _state(client, "tok-2") == (True, "active", {"pending"}, "Second")


@pytest.mark.parametrize("signed_out_by", ["device removal", "logout"])
async def test_a_device_signed_out_while_its_check_waits_writes_nothing(
    client, signed_out_by
) -> None:
    await _sign_in(client, "ipad", "tok-1", "First")
    phone = await _sign_in(client, "iphone", "tok-1", "First")

    async def sign_out() -> None:
        if signed_out_by == "logout":
            response = await client.post("/v3/auth/logout", headers=_bearer(phone))
        else:
            response = await client.delete("/v3/devices/iphone", headers=_bearer(phone))
        assert response.status_code == 204

    assert not await _send(client, phone, "tok-2", "Second", sign_out)
    assert await _state(client, "tok-1") == (True, "active", {"pending"}, "First")


async def test_a_session_refreshed_while_its_check_waits_still_stores(client) -> None:
    login = await _sign_in(client, "iphone", "tok-1", "First")

    async def refresh() -> None:
        response = await client.post(
            "/v3/auth/refresh", json={"refresh_token": login["refresh_token"]}
        )
        assert response.status_code == 200

    assert await _send(client, login, "tok-2", "Second", refresh)
    assert await _state(client, "tok-2") == (True, "active", {"pending"}, "Second")


async def test_a_check_and_a_run_now_do_not_deadlock(client, prepared_engine) -> None:
    """A run-now holds its job while it marks the device seen; the check that
    brings that job back must not hold the device while it waits."""
    login = await _sign_in(client, "iphone", "tok-1", "First")
    await _refuse_stored(client)
    async with client.app.state.session_factory() as run_now:
        await run_now.execute(select(SyncJob).with_for_update())
        waiting = asyncio.create_task(_send(client, login, "tok-2", "Second"))
        await _until(prepared_engine, waiting.done)
        await run_now.execute(update(UserDevice).values(last_seen_at=text("now()")))
        await run_now.commit()

        assert await waiting
    assert await _state(client, "tok-2") == (True, "active", {"pending"}, "Second")


async def test_two_checks_of_one_token_store_the_first_accepted(client) -> None:
    login = await _sign_in(client, "iphone", "tok-1", "First")

    async def overtake() -> None:
        assert await _send(client, login, "tok-2", "Newer")

    assert not await _send(client, login, "tok-2", "Older", overtake)
    assert await _state(client, "tok-2") == (True, "active", {"pending"}, "Newer")


async def test_a_sign_in_waiting_on_moodle_holds_no_connection(client) -> None:
    await _sign_in(client, "iphone", "tok-1")
    held: list[int] = []

    async def count() -> None:
        held.append(client.app.state.engine.pool.checkedout())

    await _sign_in(client, "ipad", "tok-2", meanwhile=count)

    assert held == [0]


async def test_a_slower_sign_in_leaves_the_newer_ones_token_and_name(client) -> None:
    await _sign_in(client, "mac", "tok-0", "Before")

    async def overtake() -> None:
        await _sign_in(client, "ipad", "tok-b", "Newer")

    slower = await _sign_in(client, "iphone", "tok-a", "Older", overtake)

    assert slower["user"]["display_name"] == "Newer"
    assert await _state(client, "tok-b") == (True, "active", {"pending"}, "Newer")
    async with client.app.state.session_factory() as session:
        devices = await session.scalars(
            select(UserDevice.client_device_id).where(UserDevice.deleted_at.is_(None))
        )
        assert set(devices) == {"mac", "ipad", "iphone"}
    # The device it signed in is as good as any other.
    assert await _send(client, slower, "tok-c", "Newest")


async def test_a_sign_in_stores_its_token_once_the_credential_is_gone(client) -> None:
    ipad = await _sign_in(client, "ipad", "tok-b", "Before")

    async def last_device_leaves() -> None:
        await client.delete("/v3/devices/ipad", headers=_bearer(ipad))

    login = await _sign_in(client, "iphone", "tok-a", "After", last_device_leaves)

    assert login["user"]["display_name"] == "After"
    assert await _state(client, "tok-a") == (True, "active", {"pending"}, "After")


@pytest.mark.parametrize("overtaken", [True, False])
async def test_a_sign_in_does_not_revive_a_token_refused_meanwhile(client, overtaken) -> None:
    await _sign_in(client, "ipad", "tok-b", "Before")

    async def refused() -> None:
        if overtaken:
            await _sign_in(client, "mac", "tok-b", "Before")
        await _refuse_stored(client)

    login = await _sign_in(client, "iphone", "tok-a", "After", refused)

    assert await _state(client, "tok-b") == (True, "invalid", {"disabled"}, "Before")
    assert await _send(client, login, "tok-a", "After")
    assert await _state(client, "tok-a") == (True, "active", {"pending"}, "After")


async def test_a_sign_in_waiting_for_the_account_sees_the_refusal(client, prepared_engine) -> None:
    await _sign_in(client, "ipad", "tok-b", "Before")
    async with client.app.state.session_factory() as run:
        account = (await run.execute(select(ExternalAccount).with_for_update())).scalar_one()
        waiting = asyncio.create_task(_sign_in(client, "iphone", "tok-a", "After"))
        await _until(prepared_engine, waiting.done)
        await mark_credentials_invalid(
            run, account=account, user_id=account.user_id, error="credential_invalid"
        )
        await run.commit()
        await waiting

    assert await _state(client, "tok-b") == (True, "invalid", {"disabled"}, "Before")


def _before_the_next_name_write(monkeypatch, meanwhile) -> None:
    """Run `meanwhile` between the next accepted check's commit and its name write."""
    real = service.try_store_display_name

    async def paused(*args):
        monkeypatch.setattr(service, "try_store_display_name", real)
        await meanwhile()
        return await real(*args)

    monkeypatch.setattr(service, "try_store_display_name", paused)


@pytest.mark.parametrize("last_device_left", [False, True])
@pytest.mark.parametrize("paused", ["sign-in", "credentials"])
async def test_an_older_checks_name_does_not_replace_a_newer_one(
    client, monkeypatch, paused, last_device_left
) -> None:
    phone = await _sign_in(client, "iphone", "tok-1", "First")

    async def overtake() -> None:
        if last_device_left:
            await client.delete("/v3/devices/iphone", headers=_bearer(phone))
        await _sign_in(client, "ipad", "tok-b", "Newer")

    _before_the_next_name_write(monkeypatch, overtake)
    if paused == "credentials":
        assert await _send(client, phone, "tok-a", "Older")
    else:
        slower = await _sign_in(client, "iphone", "tok-a", "Older")
        assert slower["user"]["display_name"] == "Newer"

    assert (await _state(client, "tok-b"))[3] == "Newer"


async def test_a_name_write_waiting_for_the_account_sees_the_newer_check(
    client, prepared_engine
) -> None:
    await _sign_in(client, "iphone", "tok-1", "First")
    factory = client.app.state.session_factory
    async with factory() as newer:
        account = (await newer.execute(select(ExternalAccount).with_for_update())).scalar_one()
        older_check = await newer.scalar(select(ExternalAccountCredential.verification_id))
        waiting = asyncio.create_task(
            service.try_store_display_name(factory, account.user_id, "Older", older_check)
        )
        await _until(prepared_engine, waiting.done)
        await newer.execute(
            update(ExternalAccountCredential).values(
                verification_id=text("gen_random_uuid()")
            )
        )
        await newer.execute(update(User).values(display_name="Newer"))
        await newer.commit()

        assert await waiting == "Newer"
    assert (await _state(client, "tok-1"))[3] == "Newer"


@pytest.mark.parametrize("first", ["sign-in", "sync run"])
async def test_a_sign_in_and_a_refused_sync_run_do_not_deadlock(
    client, prepared_engine, test_settings, monkeypatch, first
) -> None:
    """The run held its job and waited for the account, which the sign-in
    held while it waited for that job."""
    await _sign_in(client, "ipad", "tok-1", "First")
    worker = _worker(prepared_engine, test_settings)
    factory = build_session_factory(prepared_engine)
    async with factory() as session:
        job = (await session.execute(select(SyncJob).order_by(SyncJob.id).limit(1))).scalar_one()
        job.status = "running"
        job.locked_by = executor._lock_token(worker, 1)
        job.locked_at = text("now()")
        check = await session.scalar(select(ExternalAccountCredential.verification_id))
        await session.commit()
        job_id = job.id

    reached, go_on = asyncio.Event(), asyncio.Event()
    module, step = (
        (service, "ensure_sync_jobs")
        if first == "sign-in"
        else (executor, "mark_credentials_invalid")
    )
    real = getattr(module, step)

    async def held(*args, **kwargs):
        reached.set()
        await go_on.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(module, step, held)

    def refused_run():
        return executor._record_failure(
            worker, job_id=job_id, run_id=1, error="credential_invalid",
            disable=True, verification_id=check,
        )

    def sign_in():
        return _sign_in(client, "iphone", "tok-2", "Second")

    starts = [sign_in, refused_run] if first == "sign-in" else [refused_run, sign_in]
    one = asyncio.create_task(starts[0]())
    await _until(prepared_engine, reached.is_set)
    other = asyncio.create_task(starts[1]())
    await _until(prepared_engine, other.done)
    go_on.set()
    await asyncio.gather(one, other)

    stored, status, jobs, _ = await _state(client, "tok-2")
    if first == "sign-in":
        assert (stored, status, jobs) == (True, "active", {"pending"})
    else:
        # The sign-in asked Moodle before the refusal, so the refusal stands.
        assert (stored, status, jobs) == (False, "invalid", {"disabled"})
