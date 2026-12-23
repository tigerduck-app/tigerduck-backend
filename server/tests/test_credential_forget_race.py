"""The Moodle token dropped at the last sign-out, when a sign-out races
another sign-out or a sign-in of the same student, each in a transaction
of its own (tigerduck-backend#85)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import func, select, text, update

from server.auth import service
from server.auth.crypto import CredentialCipher
from server.auth.dependencies import CurrentAuth, require_any_app_version
from server.auth.models import (
    ExternalAccount,
    ExternalAccountCredential,
    User,
    UserDevice,
)
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier
from server.auth.rate_limit import SlidingWindowLimiter
from server.auth.schemas import DeviceInfo, DeviceRegisterV3Request
from server.db import build_session_factory
from server.models import DeviceRegistration
from server.routes import user_devices
from server.routes.user_devices import delete_device, register_device

pytestmark = pytest.mark.asyncio(loop_scope="session")

_STUDENT = "b11203058"
_SECRET = "s" * 43
# Long enough for a statement that is not blocked to finish first.
_BLOCKED_FOR = 0.5


async def _student(session, devices: list[str], student_id: str = _STUDENT):
    user = User(student_id=student_id)
    session.add(user)
    await session.flush()
    account = ExternalAccount(
        user_id=user.id, provider="ntust_sso", external_user_id=student_id
    )
    session.add(account)
    session.add_all(
        UserDevice(user_id=user.id, client_device_id=d, platform="ios") for d in devices
    )
    await session.flush()
    session.add(
        ExternalAccountCredential(
            external_account_id=account.id,
            encryption_key_id="v1",
            ciphertext=b"c",
            nonce=b"n",
            aad="a",
        )
    )
    await session.commit()
    return user.id


async def _soft_delete(session, client_device_id: str) -> None:
    await session.execute(
        update(UserDevice)
        .where(UserDevice.client_device_id == client_device_id)
        .values(deleted_at=func.now())
    )


async def _forget_while_the_other_is_open(other, session, user_id) -> None:
    """Start the drop, let `other` commit, then commit the drop."""
    racing = asyncio.create_task(
        service.forget_credentials_once_signed_out(session, user_id)
    )
    await asyncio.wait({racing}, timeout=_BLOCKED_FOR)
    await other.commit()
    await racing
    await session.commit()


async def _login(session, settings, student_id: str, client_device_id: str):
    return await service.login(
        session,
        settings,
        StaticMoodleVerifier(MoodleVerifyResult(ok=True, username=student_id)),
        SlidingWindowLimiter(max_attempts=10, window_seconds=60),
        CredentialCipher(
            keys={"v1": base64.b64encode(b"0" * 32).decode()}, active_key_id="v1"
        ),
        student_id=student_id,
        moodle_token="tok-2",
        moodle_private_token=None,
        device_info=DeviceInfo(client_device_id=client_device_id, platform="ios"),
        client_ip="127.0.0.1",
    )


def _registration(client_device_id: str, linked_user_id) -> DeviceRegistration:
    return DeviceRegistration(
        linked_user_id=linked_user_id,
        device_id=client_device_id,
        user_id="anon",
        pts_token_hex="",
        bundle_id="org.ntust.app.TigerDuck",
        attrs_type="TigerDuckActivityAttributes",
        apns_env="development",
        secret_hash=hashlib.sha256(_SECRET.encode()).hexdigest(),
    )


async def _register(session, user_id, client_device_id: str):
    return await register_device(
        DeviceRegisterV3Request(
            client_device_id=client_device_id, platform="ios", device_secret=_SECRET
        ),
        CurrentAuth(user_id=user_id, session_id=0, device_id=None),
        session,
    )


def _hold_the_forgetting(monkeypatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Stop a register that signs the student before out, its account locks
    held and their row written, until the second event is set."""
    reached, go_on = asyncio.Event(), asyncio.Event()
    real = user_devices.forget_credentials_once_signed_out

    async def held(session, user_id):
        reached.set()
        await go_on.wait()
        await real(session, user_id)

    monkeypatch.setattr(user_devices, "forget_credentials_once_signed_out", held)
    return reached, go_on


async def _owners(session) -> list[tuple[str, str]]:
    rows = await session.execute(
        select(UserDevice.client_device_id, User.student_id)
        .join(User, User.id == UserDevice.user_id)
        .where(UserDevice.deleted_at.is_(None))
        .order_by(UserDevice.client_device_id, User.student_id)
    )
    return [tuple(row) for row in rows]


def _hold_logins_before_the_device(monkeypatch) -> tuple[dict, asyncio.Event]:
    """Stop each login just before it writes its device, holding its account
    locks, until the returned event is set."""
    reached: dict[str, asyncio.Event] = {}
    release = asyncio.Event()
    real = service._upsert_device

    async def held(session, *, user, info, now):
        reached.setdefault(info.client_device_id, asyncio.Event()).set()
        await release.wait()
        return await real(session, user=user, info=info, now=now)

    monkeypatch.setattr(service, "_upsert_device", held)
    return reached, release


async def _until(prepared_engine, done) -> None:
    """Wait until `done()` or another transaction waits on a lock."""
    async with prepared_engine.connect() as conn:
        for _ in range(200):
            if done():
                return
            waiting = await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
            await conn.commit()
            if waiting:
                return
            await asyncio.sleep(0.05)
    raise AssertionError("nothing reached the point the test waits for")


async def _stored(session) -> int:
    return len((await session.execute(select(ExternalAccountCredential))).all())


async def test_the_last_two_devices_signing_out_together_drop_the_token(
    db_session, prepared_engine
):
    """Each saw the other's device still signed in, so neither dropped it."""
    user_id = await _student(db_session, ["iphone-1", "ipad-1"])
    factory = build_session_factory(prepared_engine)

    async with factory() as first, factory() as second:
        await _soft_delete(first, "iphone-1")
        await service.forget_credentials_once_signed_out(first, user_id)
        await _soft_delete(second, "ipad-1")
        await _forget_while_the_other_is_open(first, second, user_id)

    assert await _stored(db_session) == 0


async def test_a_sign_in_during_the_last_sign_out_keeps_its_token(
    db_session, prepared_engine, test_settings
):
    """The sign-out waited on the token row the sign-in wrote, then deleted
    it, judging by a snapshot without the new device."""
    user_id = await _student(db_session, ["iphone-1"])
    factory = build_session_factory(prepared_engine)

    async with factory() as signing_in, factory() as signing_out:
        await _login(signing_in, test_settings, _STUDENT, "ipad-1")
        await _soft_delete(signing_out, "iphone-1")
        await _forget_while_the_other_is_open(signing_in, signing_out, user_id)

    assert await _stored(db_session) == 1


async def test_a_token_sent_while_the_last_device_signs_out_is_not_stored(client):
    """PATCH /auth/credentials waits on Moodle with no transaction open; a
    sign-out of the last device then drops the token, and the PATCH must not
    store it again for an account with no device left."""
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username=_STUDENT)
    )
    login = await client.post(
        "/v3/auth/login",
        json={
            "student_id": _STUDENT,
            "moodle_token": "tok-1",
            "device_info": {"client_device_id": "iphone-1", "platform": "ios"},
        },
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    class SignedOutWhileVerifying:
        async def verify(self, *, token, student_id):
            signed_out = await client.delete("/v3/devices/iphone-1", headers=headers)
            assert signed_out.status_code == 204
            return MoodleVerifyResult(ok=True, username=student_id)

    client.app.state.moodle_verifier = SignedOutWhileVerifying()
    response = await client.patch(
        "/v3/auth/credentials", headers=headers, json={"moodle_token": "tok-2"}
    )

    assert response.status_code == 200
    assert response.json() == {"updated": False}
    factory = build_session_factory(client.app.state.engine)
    async with factory() as session:
        assert await _stored(session) == 0


async def test_a_sign_out_and_a_sign_in_on_the_same_device_do_not_deadlock(
    db_session, prepared_engine, test_settings, monkeypatch
):
    """The sign-out wrote the device row and then waited for the account,
    which the sign-in held while it waited for that device row."""
    user_id = await _student(db_session, ["iphone-1"])
    factory = build_session_factory(prepared_engine)
    reached, release = _hold_logins_before_the_device(monkeypatch)

    async with factory() as signing_in, factory() as signing_out:
        login = asyncio.create_task(_login(signing_in, test_settings, _STUDENT, "iphone-1"))
        await _until(prepared_engine, lambda: "iphone-1" in reached)
        sign_out = asyncio.create_task(
            delete_device(
                "iphone-1",
                CurrentAuth(user_id=user_id, session_id=0, device_id=None),
                signing_out,
            )
        )
        await _until(prepared_engine, sign_out.done)
        release.set()
        await login
        await signing_in.commit()
        await sign_out
        await signing_out.commit()

    assert await _stored(db_session) == 0


async def test_two_students_swapping_devices_do_not_deadlock(
    db_session, prepared_engine, test_settings, monkeypatch
):
    """Each has signed in on the other's phone, and both phones register at
    once: either takes both accounts' locks."""
    ids = {}
    for student_id, device in [("b00000001", "phone-a"), ("b00000002", "phone-b")]:
        ids[student_id] = await _student(db_session, [device], student_id=student_id)
        db_session.add(_registration(device, ids[student_id]))
    await db_session.commit()
    factory = build_session_factory(prepared_engine)
    async with factory() as session:
        await _login(session, test_settings, "b00000001", "phone-b")
        await _login(session, test_settings, "b00000002", "phone-a")
        await session.commit()
    forgetting, go_on = _hold_the_forgetting(monkeypatch)

    async with factory() as first, factory() as second:
        on_b = asyncio.create_task(_register(first, ids["b00000001"], "phone-b"))
        await _until(prepared_engine, forgetting.is_set)
        on_a = asyncio.create_task(_register(second, ids["b00000002"], "phone-a"))
        await _until(prepared_engine, on_a.done)
        go_on.set()
        await on_b
        await first.commit()
        await on_a
        await second.commit()

    assert await _owners(db_session) == [("phone-a", "b00000002"), ("phone-b", "b00000001")]
    assert await _stored(db_session) == 2


async def test_a_sign_out_from_a_deregistered_device_and_a_sign_in_do_not_deadlock(
    db_session, prepared_engine, test_settings, monkeypatch
):
    """The portal's deregister left the device's session live before
    tigerduck-backend#96. The sign-out's request brought the device back,
    writing its row, before its route locked the account, which a sign-in
    held while it waited for that row."""
    await _student(db_session, [])
    factory = build_session_factory(prepared_engine)
    async with factory() as setup:
        signed_in = await _login(setup, test_settings, _STUDENT, "iphone-1")
        await setup.commit()
    await db_session.execute(update(UserDevice).values(deleted_at=func.now()))
    await db_session.commit()
    reached, release = _hold_logins_before_the_device(monkeypatch)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=test_settings)), headers={}
    )

    async def sign_out(session) -> None:
        auth = await require_any_app_version(
            request, session, BackgroundTasks(), f"Bearer {signed_in.access_token}"
        )
        await delete_device("iphone-1", auth, session)

    async with factory() as signing_in, factory() as signing_out:
        login = asyncio.create_task(_login(signing_in, test_settings, _STUDENT, "iphone-1"))
        await _until(prepared_engine, lambda: "iphone-1" in reached)
        out = asyncio.create_task(sign_out(signing_out))
        await _until(prepared_engine, out.done)
        release.set()
        await login
        await signing_in.commit()
        await out
        await signing_out.commit()

    assert await _stored(db_session) == 0


async def test_two_students_taking_a_device_over_at_once_leave_neither_behind(
    db_session, prepared_engine, test_settings, monkeypatch
):
    """Both read the first student's link, and the one that waited finds the
    other's."""
    a_id = await _student(db_session, ["shared"], student_id="b00000001")
    ids = [await _student(db_session, [], student_id=s) for s in ("b00000002", "b00000003")]
    db_session.add(_registration("shared", a_id))
    await db_session.commit()
    factory = build_session_factory(prepared_engine)
    async with factory() as session:
        await _login(session, test_settings, "b00000002", "shared")
        await session.commit()
    async with factory() as session:
        await _login(session, test_settings, "b00000003", "shared")
        await session.commit()
    forgetting, go_on = _hold_the_forgetting(monkeypatch)

    async with factory() as as_b, factory() as as_c:
        b_in = asyncio.create_task(_register(as_b, ids[0], "shared"))
        await _until(prepared_engine, forgetting.is_set)
        c_in = asyncio.create_task(_register(as_c, ids[1], "shared"))
        await _until(prepared_engine, c_in.done)
        go_on.set()
        await b_in
        await as_b.commit()
        await c_in
        await as_c.commit()

    assert await _owners(db_session) == [("shared", "b00000003")]


async def test_a_register_overtaken_while_it_waited_lets_its_accounts_go(
    db_session, prepared_engine, test_settings, monkeypatch
):
    """C read A's link and waited, and B took the device over meanwhile. C
    now waits for B's account, which a transaction that also needs C's holds."""
    a_id = await _student(db_session, ["shared"], student_id="b00000001")
    ids = [await _student(db_session, [], student_id=s) for s in ("b00000002", "b00000003")]
    db_session.add(_registration("shared", a_id))
    await db_session.commit()
    factory = build_session_factory(prepared_engine)
    for student_id in ("b00000002", "b00000003"):
        async with factory() as session:
            await _login(session, test_settings, student_id, "shared")
            await session.commit()
    forgetting, go_on = _hold_the_forgetting(monkeypatch)

    async with factory() as as_b, factory() as as_c, factory() as other:
        b_in = asyncio.create_task(_register(as_b, ids[0], "shared"))
        await _until(prepared_engine, forgetting.is_set)
        c_in = asyncio.create_task(_register(as_c, ids[1], "shared"))
        b_locked = asyncio.create_task(service.lock_accounts(other, ids[0]))
        await asyncio.wait({c_in, b_locked}, timeout=_BLOCKED_FOR)
        go_on.set()
        await b_in
        await as_b.commit()
        await b_locked
        await asyncio.wait({c_in}, timeout=_BLOCKED_FOR)
        await service.lock_accounts(other, ids[1])
        await other.commit()
        await c_in
        await as_c.commit()

    assert await _owners(db_session) == [("shared", "b00000003")]


async def test_a_device_taken_over_during_a_sign_out_does_not_deadlock(
    db_session, prepared_engine, test_settings, monkeypatch
):
    """The register that takes the device from B holds both accounts before
    it writes B's row, so B's sign-out, which locks B's account and then the
    row, waits for the first and finds the row signed out."""
    b_id = await _student(db_session, ["shared"], student_id="b00000002")
    c_id = await _student(db_session, [], student_id="b00000003")
    db_session.add(_registration("shared", b_id))
    await db_session.commit()
    factory = build_session_factory(prepared_engine)
    async with factory() as session:
        await _login(session, test_settings, "b00000003", "shared")
        await session.commit()
    forgetting, go_on = _hold_the_forgetting(monkeypatch)

    async with factory() as as_c, factory() as signing_out:
        taking = asyncio.create_task(_register(as_c, c_id, "shared"))
        await _until(prepared_engine, forgetting.is_set)
        b_out = asyncio.create_task(
            delete_device(
                "shared", CurrentAuth(user_id=b_id, session_id=0, device_id=None), signing_out
            )
        )
        await _until(prepared_engine, b_out.done)
        go_on.set()
        await taking
        await as_c.commit()
        with pytest.raises(HTTPException) as gone:
            await b_out
        assert gone.value.status_code == 404

    assert await _owners(db_session) == [("shared", "b00000003")]
    assert await _stored(db_session) == 1
