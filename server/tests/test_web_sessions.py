"""TigerDuck Web's read-only sessions (docs/web-sessions.md): pairing with an
app, the cookie refresh and sign-out, read only, no sync side effects, the
app's list of web sessions, and their end with the approving device."""

from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt as pyjwt
import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, update

from server.api_v4 import CODES
from server.auth import web_sessions
from server.auth.moodle import MoodleVerifyResult, StaticMoodleVerifier
from server.auth.models import (
    AuthSession,
    PushDelivery,
    PushDeliveryStatus,
    PushJob,
    User,
    UserDevice,
    WebPairing,
)
from server.auth.rate_limit import SlidingWindowLimiter
from server.auth.retention import prune_web_pairings
from server.auth.retirement import retire_dead_devices
from server.auth.tokens import issue_access_token
from server.config import Settings
from server.sync.models import UserAssignment
from server.syncjobs.models import SyncLogEntry
from server.tests.conftest import PRODUCTION_SECRETS
from server.tests.test_api_v4 import bearer, login

pytestmark = pytest.mark.asyncio(loop_scope="session")

CHROME_ON_MAC = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    " (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
WEB = {"Origin": "http://localhost:5173", "User-Agent": CHROME_ON_MAC}
COOKIE = "tigerduck_web"
JWT_SECRET = "test-jwt-secret-0123456789abcdef0123456789abcdef"


def factory(client):
    return client.app.state.session_factory


async def start_pairing(client, headers=WEB) -> dict:
    response = await client.post("/v4/web-auth/pairings", headers=headers, json={})
    assert response.status_code == 200, response.text
    return response.json()


async def poll(client, pairing, headers=WEB):
    return await client.post(
        f"/v4/web-auth/pairings/{pairing['pairing_id']}/poll",
        headers=headers,
        json={"poll_secret": pairing["poll_secret"]},
    )


async def cancel(client, pairing):
    return await client.post(
        f"/v4/web-auth/pairings/{pairing['pairing_id']}/cancel",
        headers=WEB,
        json={"poll_secret": pairing["poll_secret"]},
    )


async def app_call(client, app, action: str, pairing):
    return await client.post(
        f"/v4/web-pairings/{action}", headers=bearer(app), json={"code": pairing["code"]}
    )


async def sign_in(client, app) -> SimpleNamespace:
    """A web session `app` approved, as the page holds it."""
    pairing = await start_pairing(client)
    assert (await app_call(client, app, "approve", pairing)).status_code == 200
    picked = await poll(client, pairing)
    assert picked.status_code == 200, picked.text
    cookie = picked.cookies[COOKIE]
    client.cookies.clear()
    body = picked.json()
    return SimpleNamespace(
        access=body["access_token"], cookie=cookie, body=body, pairing=pairing, response=picked
    )


def web_bearer(web) -> dict:
    return {"Authorization": f"Bearer {web.access}"}


def with_cookie(cookie: str, **extra) -> dict:
    return {**WEB, "Cookie": f"{COOKIE}={cookie}", **extra}


async def refresh(client, cookie: str | None, headers=None):
    sent = headers or (with_cookie(cookie) if cookie else WEB)
    return await client.post("/v4/web-auth/session/refresh", headers=sent)


async def web_row(client, access: str) -> AuthSession:
    sid = pyjwt.decode(access, options={"verify_signature": False})["sid"]
    async with factory(client)() as s:
        return await s.get(AuthSession, sid)


async def set_row(client, model, row_id, **values) -> None:
    async with factory(client)() as s:
        await s.execute(update(model).where(model.id == row_id).values(**values))
        await s.commit()


def error(response) -> str:
    return response.json()["error"]


# --- Pairing (B1) -----------------------------------------------------------


async def test_a_pairing_hands_out_its_secrets_and_keeps_only_their_hashes(client) -> None:
    pairing = await start_pairing(client)

    assert set(pairing) == {
        "pairing_id", "code", "poll_secret", "confirmation_number",
        "expires_at", "expires_in", "poll_interval",
    }
    assert len(pairing["code"]) == len(pairing["poll_secret"]) == 43
    assert pairing["code"] != pairing["poll_secret"]
    assert len(pairing["confirmation_number"]) == 4
    assert pairing["confirmation_number"].isdigit()
    assert (pairing["expires_in"], pairing["poll_interval"]) == (120, 2)
    async with factory(client)() as s:
        row = await s.get(WebPairing, uuid.UUID(pairing["pairing_id"]))
    assert row.code_hash == hashlib.sha256(pairing["code"].encode()).hexdigest()
    assert row.poll_secret_hash == hashlib.sha256(pairing["poll_secret"].encode()).hexdigest()
    assert row.status == "pending"
    assert row.expires_at - row.created_at == timedelta(seconds=120)
    assert row.client == {
        "browser": "Chrome", "os": "macOS", "city": None, "region": None,
        "country": None, "latitude": None, "longitude": None, "network": "127.0.0.0/24",
    }


async def test_the_whole_sign_in(client) -> None:
    app = await login(client)
    pairing = await start_pairing(client)
    waiting = (await poll(client, pairing)).json()
    assert waiting["status"] == "pending"
    assert 115 <= waiting["expires_in"] <= 120

    shown = await app_call(client, app, "inspect", pairing)
    assert shown.status_code == 200, shown.text
    assert shown.json()["confirmation_number"] == pairing["confirmation_number"]
    assert shown.json()["client"]["browser"] == "Chrome"
    assert set(shown.json()) == {
        "confirmation_number", "client", "created_at", "expires_at", "expires_in"
    }
    approved = await app_call(client, app, "approve", pairing)
    assert approved.json() == shown.json()

    picked = await poll(client, pairing)
    assert picked.status_code == 200, picked.text
    body = picked.json()
    assert set(body) == {"status", "access_token", "token_type", "expires_in", "user"}
    assert (body["status"], body["token_type"], body["expires_in"]) == ("approved", "Bearer", 900)
    assert body["user"] == {"student_id": "B11015000", "display_name": None}

    claims = pyjwt.decode(body["access_token"], options={"verify_signature": False})
    assert claims["scope"] == "read"
    assert "did" not in claims
    assert claims["exp"] - claims["iat"] == 900
    row = await web_row(client, body["access_token"])
    assert (row.kind, row.device_id) == ("web", None)
    assert str(row.approved_by_device_id) == app["device_id"]
    assert row.client["os"] == "macOS"
    assert row.expires_at - row.issued_at == timedelta(days=30)

    again = await poll(client, pairing)
    assert (again.status_code, error(again)) == (409, "pairing_used")


async def test_the_cookie_is_host_only_http_only_strict_and_narrow(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    header = web.response.headers["set-cookie"]
    parts = [p.strip() for p in header.split(";")]

    assert parts[0] == f"{COOKIE}={web.cookie}"
    assert len(web.cookie) == 64
    assert {"HttpOnly", "Path=/v4/web-auth/session", "SameSite=strict", "Max-Age=2592000"} <= set(
        parts
    )
    assert not any(p.lower().startswith("domain") for p in parts)
    # Development serves plain http://localhost.
    assert "Secure" not in parts
    async with factory(client)() as s:
        row = await s.scalar(select(AuthSession).where(AuthSession.kind == "web"))
    assert row.refresh_token_hash != web.cookie


async def test_production_names_the_cookie_secure_and_marks_it_so() -> None:
    settings = Settings(_env_file=None, env="production", **PRODUCTION_SECRETS)
    response = web_sessions.Response()
    web_sessions.set_cookie(response, settings, "v", 60)
    parts = [p.strip() for p in response.headers["set-cookie"].split(";")]

    assert parts[0] == "__Secure-tigerduck_web=v"
    assert {"Secure", "HttpOnly", "SameSite=strict", "Path=/v4/web-auth/session"} <= set(parts)
    assert web_sessions.cookie_name(Settings(_env_file=None, env="development")) == COOKIE


async def test_the_browser_routes_take_the_web_origin_only(client) -> None:
    refused = [
        {"User-Agent": CHROME_ON_MAC},
        {"Origin": "https://evil.example"},
        {"Origin": "https://share.tigerduck.app"},
        {"Origin": "null"},
        {**WEB, "Sec-Fetch-Site": "cross-site"},
        {**WEB, "Sec-Fetch-Site": "none"},
    ]
    for headers in refused:
        for path in (
            "/v4/web-auth/pairings",
            f"/v4/web-auth/pairings/{uuid.uuid4()}/poll",
            f"/v4/web-auth/pairings/{uuid.uuid4()}/cancel",
            "/v4/web-auth/session/refresh",
            "/v4/web-auth/session/sign-out",
        ):
            answer = await client.post(path, headers=headers, json={"poll_secret": "x"})
            assert (answer.status_code, answer.json()) == (
                403,
                {"error": "origin_not_allowed", "message": CODES["origin_not_allowed"]},
            ), (headers, path)
    for headers in (
        {**WEB, "Sec-Fetch-Site": "same-site"},
        {**WEB, "Sec-Fetch-Site": "same-origin"},
        {**WEB, "Origin": "https://web.tigerduck.app"},
    ):
        await start_pairing(client, headers)


async def test_the_development_origin_is_development_only() -> None:
    production = Settings(_env_file=None, env="production", **PRODUCTION_SECRETS)
    development = Settings(_env_file=None, env="development")

    assert production.web_allowed_origins == {"https://web.tigerduck.app"}
    assert development.web_allowed_origins == {
        "https://web.tigerduck.app", "http://localhost:5173"
    }


async def test_an_expired_pairing_is_refused_everywhere(client) -> None:
    app = await login(client)
    pairing = await start_pairing(client)
    await set_row(
        client, WebPairing, uuid.UUID(pairing["pairing_id"]),
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )

    for answer in (
        await poll(client, pairing),
        await app_call(client, app, "inspect", pairing),
        await app_call(client, app, "approve", pairing),
        await app_call(client, app, "deny", pairing),
    ):
        assert (answer.status_code, error(answer)) == (409, "pairing_expired")
    assert (await cancel(client, pairing)).status_code == 204


async def test_an_approval_is_picked_up_within_30_seconds_or_never(client) -> None:
    app = await login(client)
    pairing = await start_pairing(client)
    assert (await app_call(client, app, "approve", pairing)).status_code == 200
    # Past the pairing's own expiry, inside the pickup window: still good.
    await set_row(
        client, WebPairing, uuid.UUID(pairing["pairing_id"]),
        expires_at=datetime.now(UTC) - timedelta(seconds=5),
        decided_at=datetime.now(UTC) - timedelta(seconds=25),
    )
    assert (await poll(client, pairing)).status_code == 200

    late = await start_pairing(client)
    assert (await app_call(client, app, "approve", late)).status_code == 200
    await set_row(
        client, WebPairing, uuid.UUID(late["pairing_id"]),
        decided_at=datetime.now(UTC) - timedelta(seconds=31),
    )
    answer = await poll(client, late)
    assert (answer.status_code, error(answer)) == (409, "pairing_expired")
    again = await app_call(client, app, "approve", late)
    assert (again.status_code, error(again)) == (409, "pairing_expired")
    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).where(AuthSession.kind == "web")) == 1


async def test_deny(client) -> None:
    app = await login(client)
    pairing = await start_pairing(client)

    assert (await app_call(client, app, "deny", pairing)).status_code == 204
    assert (await app_call(client, app, "deny", pairing)).status_code == 204
    for answer in (
        await poll(client, pairing),
        await app_call(client, app, "approve", pairing),
        await app_call(client, app, "inspect", pairing),
    ):
        assert (answer.status_code, error(answer)) == (409, "pairing_denied")
    other = await login(client, student_id="B11015001")
    answer = await app_call(client, other, "deny", pairing)
    assert (answer.status_code, error(answer)) == (409, "pairing_denied")
    assert (await cancel(client, pairing)).status_code == 204


async def test_cancel(client) -> None:
    app = await login(client)
    pairing = await start_pairing(client)
    assert (await cancel(client, pairing)).status_code == 204
    assert (await cancel(client, pairing)).status_code == 204
    for answer in (
        await poll(client, pairing),
        await app_call(client, app, "inspect", pairing),
        await app_call(client, app, "approve", pairing),
        await app_call(client, app, "deny", pairing),
    ):
        assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")

    # An approval not picked up yet is dropped.
    approved = await start_pairing(client)
    assert (await app_call(client, app, "approve", approved)).status_code == 200
    assert (await cancel(client, approved)).status_code == 204
    answer = await poll(client, approved)
    assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")

    web = await sign_in(client, app)
    answer = await cancel(client, web.pairing)
    assert (answer.status_code, error(answer)) == (409, "pairing_used")


async def test_an_approval_repeats_for_its_device_only(client) -> None:
    app = await login(client)
    other_phone = await login(client, device="pixel")
    other_student = await login(client, student_id="B11015001")
    pairing = await start_pairing(client)

    assert (await app_call(client, app, "approve", pairing)).status_code == 200
    assert (await app_call(client, app, "approve", pairing)).status_code == 200
    for rival in (other_phone, other_student):
        answer = await app_call(client, rival, "approve", pairing)
        assert (answer.status_code, error(answer)) == (409, "pairing_used")
        answer = await app_call(client, rival, "inspect", pairing)
        assert (answer.status_code, error(answer)) == (409, "pairing_used")
    answer = await app_call(client, app, "deny", pairing)
    assert (answer.status_code, error(answer)) == (409, "pairing_used")

    assert (await poll(client, pairing)).status_code == 200
    assert (await app_call(client, app, "approve", pairing)).status_code == 200
    answer = await app_call(client, other_phone, "approve", pairing)
    assert (answer.status_code, error(answer)) == (409, "pairing_used")


async def test_two_approvals_racing_one_wins(client) -> None:
    first = await login(client)
    second = await login(client, student_id="B11015001")
    pairing = await start_pairing(client)

    answers = await asyncio.gather(
        app_call(client, first, "approve", pairing),
        app_call(client, second, "approve", pairing),
    )
    assert sorted(a.status_code for a in answers) == [200, 409]
    picked = await poll(client, pairing)
    winner = first if answers[0].status_code == 200 else second
    assert picked.json()["user"]["student_id"] == winner["user"]["student_id"]


async def test_two_polls_racing_for_the_pickup_make_one_session(client) -> None:
    app = await login(client)
    pairing = await start_pairing(client)
    assert (await app_call(client, app, "approve", pairing)).status_code == 200

    answers = await asyncio.gather(poll(client, pairing), poll(client, pairing))
    assert sorted(a.status_code for a in answers) == [200, 409]
    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).where(AuthSession.kind == "web")) == 1


async def test_a_guess_learns_nothing(client) -> None:
    app = await login(client)
    pairing = await start_pairing(client)
    for bad in (
        {**pairing, "poll_secret": "wrong"},
        {**pairing, "pairing_id": str(uuid.uuid4())},
    ):
        for answer in (await poll(client, bad), await cancel(client, bad)):
            assert (answer.status_code, error(answer)) == (404, "pairing_not_found")
    for action in ("inspect", "approve", "deny"):
        answer = await app_call(client, app, action, {"code": "x" * 43})
        assert (answer.status_code, error(answer)) == (404, "pairing_not_found")


async def test_only_an_app_session_on_a_device_approves(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    pairing = await start_pairing(client)

    for action in ("inspect", "approve", "deny"):
        answer = await client.post(
            f"/v4/web-pairings/{action}", headers=web_bearer(web), json={"code": pairing["code"]}
        )
        assert (answer.status_code, error(answer)) == (403, "read_only_session")

    async with factory(client)() as s:
        user = await s.scalar(select(User).where(User.student_id == "B11015000"))
        bare = AuthSession(
            user_id=user.id, refresh_token_hash="bare",
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
        s.add(bare)
        await s.commit()
        token = issue_access_token(
            JWT_SECRET, user_id=str(user.id), session_id=bare.id, device_id=None,
            ttl_seconds=900,
        )
    answer = await client.post(
        "/v4/web-pairings/approve",
        headers={"Authorization": f"Bearer {token}"},
        json={"code": pairing["code"]},
    )
    assert (answer.status_code, error(answer)) == (400, "device_id_required")


async def test_a_pickup_after_the_approver_signed_out_makes_nothing(client) -> None:
    app = await login(client)
    pairing = await start_pairing(client)
    assert (await app_call(client, app, "approve", pairing)).status_code == 200
    signed_out = await client.delete(
        "/v4/devices/iphone-B11015000", headers=bearer(app)
    )
    assert signed_out.status_code == 204

    answer = await poll(client, pairing)
    assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")
    # Signing in again on the phone does not bring the approval back.
    again = await login(client)
    assert again["device_id"] == app["device_id"]
    answer = await poll(client, pairing)
    assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")
    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).where(AuthSession.kind == "web")) == 0


async def test_a_pickup_checks_the_approver_and_the_account_itself(client) -> None:
    """Even when no sign-out path dropped the approval first."""
    app = await login(client)
    gone = await start_pairing(client)
    suspended = await start_pairing(client)
    for pairing in (gone, suspended):
        assert (await app_call(client, app, "approve", pairing)).status_code == 200

    await set_row(client, UserDevice, uuid.UUID(app["device_id"]), deleted_at=datetime.now(UTC))
    answer = await poll(client, gone)
    assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")
    await set_row(client, UserDevice, uuid.UUID(app["device_id"]), deleted_at=None)
    async with factory(client)() as s:
        await s.execute(
            update(User).where(User.student_id == "B11015000").values(status="suspended")
        )
        await s.commit()
    answer = await poll(client, suspended)
    assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")
    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).where(AuthSession.kind == "web")) == 0


async def test_an_approval_resuming_after_its_sessions_logout_is_refused(client) -> None:
    """The approval passed `require_user`, and a logout of its session ran
    before it went on (Codex round 1): it must not approve."""
    app = await login(client)
    pairing = await start_pairing(client)
    claims = pyjwt.decode(app["access_token"], options={"verify_signature": False})
    assert (await client.post("/v3/auth/logout", headers=bearer(app))).status_code == 204

    async with factory(client)() as s:
        with pytest.raises(HTTPException) as refused:
            await web_sessions.approve(
                s,
                user_id=uuid.UUID(claims["sub"]),
                session_id=claims["sid"],
                device_id=uuid.UUID(claims["did"]),
                code=pairing["code"],
                now=datetime.now(UTC),
            )
    assert (refused.value.status_code, refused.value.detail) == (401, "session_revoked")
    async with factory(client)() as s:
        row = await s.get(WebPairing, uuid.UUID(pairing["pairing_id"]))
    assert row.status == "pending"


async def test_a_pickup_needs_the_approver_still_signed_in(client) -> None:
    """Even when its device stays registered, as after a logout."""
    app = await login(client)
    pairing = await start_pairing(client)
    assert (await app_call(client, app, "approve", pairing)).status_code == 200
    async with factory(client)() as s:
        await s.execute(
            update(AuthSession)
            .where(AuthSession.device_id == uuid.UUID(app["device_id"]))
            .values(revoked_at=datetime.now(UTC), revoked_reason="logout")
        )
        await s.commit()

    answer = await poll(client, pairing)
    assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")


async def test_a_web_snapshot_holds_one_connection_at_a_time(client, test_settings) -> None:
    """Its request session gives its connection back before the snapshot
    takes one, as an app's does (Codex round 1)."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from server.db import build_session_factory

    app = await login(client)
    web = await sign_in(client, app)
    engine = create_async_engine(
        test_settings.database_url, pool_size=1, max_overflow=0, pool_timeout=2
    )
    saved = client.app.state.session_factory
    client.app.state.session_factory = build_session_factory(engine)
    try:
        full = await client.get("/v4/sync/full", headers=web_bearer(web))
    finally:
        client.app.state.session_factory = saved
        await engine.dispose()
    assert full.status_code == 200, full.text


async def test_a_pairing_id_spelled_another_way_shares_its_limit(client) -> None:
    client.app.state.web_pairing_poll_limiter = SlidingWindowLimiter(2, 60)
    pairing = await start_pairing(client)
    await poll(client, pairing)
    await poll(client, pairing)
    for spelling in (pairing["pairing_id"].upper(), pairing["pairing_id"].replace("-", "")):
        answer = await poll(client, {**pairing, "pairing_id": spelling})
        assert answer.status_code == 429, spelling
        answer = await cancel(client, {**pairing, "pairing_id": spelling})
        assert answer.status_code == 429, spelling


async def test_a_pairing_id_that_is_no_uuid_is_refused_before_any_count(client) -> None:
    """Security review M1: a made-up path segment of any length is refused
    before a limiter keeps anything of it."""
    state = client.app.state
    pairing = await start_pairing(client)
    for bad in ("not-a-uuid", "x" * 8000, pairing["pairing_id"] + "0"):
        for answer in (
            await poll(client, {**pairing, "pairing_id": bad}),
            await cancel(client, {**pairing, "pairing_id": bad}),
        ):
            assert (answer.status_code, error(answer)) == (422, "invalid_request"), bad
    assert not state.web_pairing_poll_limiter._attempts
    assert not state.web_pairing_poll_ip_limiter._attempts


async def test_polls_and_cancels_share_a_limit_per_client_address(client) -> None:
    """Security review M1: counted first, made-up pairing ids too, so one
    address cannot fill the per-pairing limiter."""
    state = client.app.state
    limiter = state.web_pairing_poll_ip_limiter
    assert (limiter._max_attempts, limiter._window) == (1800, 60)
    state.web_pairing_poll_ip_limiter = SlidingWindowLimiter(3, 60)
    pairing = await start_pairing(client)
    unknown = {**pairing, "pairing_id": str(uuid.uuid4())}
    assert (await poll(client, unknown)).status_code == 404
    assert (await cancel(client, unknown)).status_code == 404
    assert (await poll(client, pairing)).status_code == 200
    for answer in (await poll(client, pairing), await cancel(client, pairing)):
        assert (answer.status_code, error(answer)) == (429, "rate_limited")
    # Another address has a budget of its own.
    transport = ASGITransport(app=client.app, client=("203.0.113.9", 4000))
    async with AsyncClient(transport=transport, base_url="http://test") as other:
        assert (await poll(other, pairing)).status_code == 200


async def test_a_wrong_poll_secret_spends_the_addresss_budget_not_the_pairings(client) -> None:
    """Security review I5: the pairing id is in every access log line of its
    URL, so knowing it must not let anyone use up the page's budget."""
    client.app.state.web_pairing_poll_limiter = SlidingWindowLimiter(2, 60)
    pairing = await start_pairing(client)
    wrong = {**pairing, "poll_secret": "wrong"}
    for _ in range(3):
        assert (await poll(client, wrong)).status_code == 404
        assert (await cancel(client, wrong)).status_code == 404
    answer = await poll(client, pairing)
    assert (answer.status_code, answer.json()["status"]) == (200, "pending")


async def test_every_web_limiter_keeps_a_bounded_number_of_keys(client) -> None:
    state = client.app.state
    for name in (
        "web_pairing_ip_limiter",
        "web_pairing_poll_limiter",
        "web_pairing_poll_ip_limiter",
        "web_pairing_app_limiter",
        "web_refresh_session_limiter",
        "web_refresh_unknown_limiter",
    ):
        limiter = getattr(state, name)
        assert limiter._max_keys == web_sessions.LIMITER_MAX_KEYS, name
        assert limiter._max_overflow_keys >= web_sessions.OVERFLOW_BUCKETS, name
    assert web_sessions.LIMITER_MAX_KEYS == 10_000


async def test_a_flood_of_new_addresses_resets_no_live_limit(client) -> None:
    """Codex review P2: rotating through new addresses must neither free a
    blocked address nor lock out a client of another network."""
    state = client.app.state
    for name in (
        "web_pairing_ip_limiter",
        "web_pairing_poll_ip_limiter",
        "web_refresh_unknown_limiter",
    ):
        setattr(state, name, SlidingWindowLimiter(2, 60, max_keys=3))
    unknown = {"pairing_id": str(uuid.uuid4()), "poll_secret": "x"}

    async def answers(host: str) -> list[int]:
        transport = ASGITransport(app=client.app, client=(host, 4000))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            return [
                (await c.post("/v4/web-auth/pairings", headers=WEB, json={})).status_code,
                (await poll(c, unknown)).status_code,
                (await refresh(c, "unknown-cookie")).status_code,
            ]

    served, refused = [200, 404, 401], [429, 429, 429]
    victim = "203.0.113.1"
    assert [await answers(victim) for _ in range(3)] == [served, served, refused]
    # /64s of one /48: two take the room left, the rest count as their /48.
    flood = [await answers(f"2001:db8:1:{n:x}::1") for n in range(1, 8)]
    assert await answers(victim) == refused
    assert flood == [served] * 4 + [refused] * 3
    # A client of another network is still served.
    assert await answers("198.51.100.7") == served


def _bucket(kind: str, of) -> str:
    return web_sessions.overflow_bucket(kind, of)


def _pairing_bucket(pairing: dict) -> str:
    return _bucket("web-poll", uuid.UUID(pairing["pairing_id"]))


def _claim(access: str, name: str):
    return pyjwt.decode(access, options={"verify_signature": False})[name]


def _full_object_limiter(attempts: int, window: int) -> SlidingWindowLimiter:
    """A limiter full after one key, with production's room for buckets:
    `max_keys=1` alone leaves room for one, and the next object would count
    in the shared counter (Codex review, round 3)."""
    return SlidingWindowLimiter(
        attempts, window, max_keys=1, max_overflow_keys=web_sessions.OVERFLOW_BUCKETS
    )


async def _in_distinct_buckets(make, bucket_of, count: int) -> list:
    """`count` objects from `make`, no two in one bucket."""
    found: dict[str, object] = {}
    while len(found) < count:
        made = await make()
        found.setdefault(bucket_of(made), made)
    return list(found.values())


def _used_buckets_only(limiter: SlidingWindowLimiter, count: int) -> None:
    """Each object in a bucket of its own counter, none in the shared one."""
    assert len(limiter._overflow) == count
    assert len(limiter._shared) == 0


async def test_a_full_pairing_limiter_counts_a_pairing_in_a_bucket_of_its_id(client) -> None:
    """Codex review P2 (round 2): a new pairing counted under its poller's
    network while the limiter was full, so polling it from another network
    got a fresh budget. It counts in a bucket of its own id now, from
    wherever it is polled, and each bucket has a budget of its own."""
    state = client.app.state
    limiter = state.web_pairing_poll_limiter = _full_object_limiter(2, 60)
    first, second, third, fourth = await _in_distinct_buckets(
        lambda: start_pairing(client), _pairing_bucket, 4
    )
    assert (await poll(client, first)).status_code == 200
    # The limiter is full: the others count in their ids' buckets...
    for pairing in (second, third):
        assert [(await poll(client, pairing)).status_code for _ in range(3)] == [200, 200, 429]
    # ...from any network.
    for host in ("198.51.100.7", "2001:db8:5::1"):
        transport = ASGITransport(app=client.app, client=(host, 4000))
        async with AsyncClient(transport=transport, base_url="http://test") as other:
            assert (await poll(other, second)).status_code == 429, host
            assert (await cancel(other, second)).status_code == 429, host
    # A pairing of another bucket has a whole budget of its own, from the
    # same network, and the first keeps its own count.
    assert [(await poll(client, fourth)).status_code for _ in range(3)] == [200, 200, 429]
    assert [(await poll(client, first)).status_code for _ in range(2)] == [200, 429]
    _used_buckets_only(limiter, 3)


async def test_a_full_refresh_limiter_keeps_one_session_from_blocking_the_others(client) -> None:
    """Codex review P2 (round 2): W4's per-session limit named no overflow
    key, so once its limiter was full every further session shared one
    counter, and one of them could block the rest, on any network, for 10
    minutes. A session counts in a bucket of its own id."""
    state = client.app.state
    limiter = state.web_refresh_session_limiter = _full_object_limiter(2, 600)
    app = await login(client)
    first, second, third, fourth = await _in_distinct_buckets(
        lambda: sign_in(client, app),
        lambda web: _bucket("web-refresh", _claim(web.access, "sid")),
        4,
    )
    assert (await refresh(client, first.cookie)).status_code == 200
    for web in (second, third):
        assert [(await refresh(client, web.cookie)).status_code for _ in range(3)] == [200, 200, 429]
    transport = ASGITransport(app=client.app, client=("198.51.100.7", 4000))
    async with AsyncClient(transport=transport, base_url="http://test") as other:
        assert (await refresh(other, second.cookie)).status_code == 429
        assert (await refresh(other, fourth.cookie)).status_code == 200
    assert [(await refresh(client, fourth.cookie)).status_code for _ in range(2)] == [200, 429]
    _used_buckets_only(limiter, 3)


async def test_a_full_app_limiter_keeps_one_account_from_blocking_the_others(client) -> None:
    """The same for A1 to A3's per-account limit."""
    state = client.app.state
    limiter = state.web_pairing_app_limiter = _full_object_limiter(2, 60)
    pairing = await start_pairing(client)
    numbers = iter(range(100))

    async def account() -> dict:
        return await login(client, student_id=f"B110150{next(numbers):02d}")

    first, second, third, fourth = await _in_distinct_buckets(
        account,
        lambda app: _bucket("web-app", uuid.UUID(_claim(app["access_token"], "sub"))),
        4,
    )
    assert (await app_call(client, first, "inspect", pairing)).status_code == 200
    for app in (second, third, fourth):
        answers = [(await app_call(client, app, "inspect", pairing)).status_code for _ in range(3)]
        assert answers == [200, 200, 429]
    _used_buckets_only(limiter, 3)


async def test_an_objects_bucket_is_stable_spread_and_keyed(monkeypatch) -> None:
    """Every bucket fits in a limiter's overflow table, so an object's limit
    never reaches the shared counter, and without the server's random key
    nobody can tell which objects share one."""
    assert web_sessions.OVERFLOW_BUCKETS == 1_000
    ids = [uuid.uuid4() for _ in range(5_000)]
    buckets = [_bucket("web-poll", of) for of in ids]
    assert buckets == [_bucket("web-poll", str(of)) for of in ids]
    numbers = {int(name.removeprefix("web-poll-bucket:")) for name in buckets}
    assert numbers <= set(range(web_sessions.OVERFLOW_BUCKETS))
    assert len(numbers) > 950
    monkeypatch.setattr(web_sessions, "_BUCKET_KEY", bytes(16))
    moved = sum(_bucket("web-poll", of) != name for of, name in zip(ids, buckets, strict=True))
    assert moved > 4_900


async def test_a_pairing_outlives_its_deciders_rows_with_its_answer(client) -> None:
    """Deleting the deciding device (another student's sign-in on it) or the
    account keeps the pairing, so the page still gets a 409 (review r5)."""
    app = await login(client)
    approved, denied, other = [await start_pairing(client) for _ in range(3)]
    assert (await app_call(client, app, "approve", approved)).status_code == 200
    assert (await app_call(client, app, "deny", denied)).status_code == 204
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="b11015001")
    )
    taken = await client.post(
        "/v4/auth/login",
        json={
            "student_id": "B11015001",
            "moodle_token": "tok",
            "device_info": {"client_device_id": "iphone-B11015000", "platform": "ios"},
        },
    )
    assert taken.status_code == 200, taken.text

    answer = await poll(client, approved)
    assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")
    answer = await poll(client, denied)
    assert (answer.status_code, error(answer)) == (409, "pairing_denied")

    second = await login(client, device="ipad")
    assert (await app_call(client, second, "approve", other)).status_code == 200
    async with factory(client)() as s:
        await s.execute(delete(User).where(User.student_id == "B11015000"))
        await s.commit()
    answer = await poll(client, other)
    assert (answer.status_code, error(answer)) == (409, "pairing_cancelled")
    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).where(AuthSession.kind == "web")) == 0


async def test_a_decision_from_a_phone_another_student_took_is_refused(client) -> None:
    """The phone's row went with another student's sign-in on it, while the
    old session stays live without it: deciding with it is a 401, not a
    foreign key failure (review r6)."""
    app = await login(client)
    pairings = [await start_pairing(client) for _ in range(2)]
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="b11015001")
    )
    taken = await client.post(
        "/v4/auth/login",
        json={
            "student_id": "B11015001",
            "moodle_token": "tok",
            "device_info": {"client_device_id": "iphone-B11015000", "platform": "ios"},
        },
    )
    assert taken.status_code == 200, taken.text
    for action, pairing in zip(("deny", "approve"), pairings, strict=True):
        answer = await app_call(client, app, action, pairing)
        assert (answer.status_code, error(answer)) == (401, "session_revoked"), action


async def test_the_pairing_rate_limits(client) -> None:
    state = client.app.state
    assert (state.web_pairing_ip_limiter._max_attempts, state.web_pairing_ip_limiter._window) == (30, 60)
    assert (state.web_pairing_poll_limiter._max_attempts, state.web_pairing_poll_limiter._window) == (60, 60)
    assert (state.web_pairing_app_limiter._max_attempts, state.web_pairing_app_limiter._window) == (20, 60)
    state.web_pairing_ip_limiter = SlidingWindowLimiter(2, 60)
    state.web_pairing_poll_limiter = SlidingWindowLimiter(2, 60)
    state.web_pairing_app_limiter = SlidingWindowLimiter(2, 60)
    app = await login(client)

    pairing = await start_pairing(client)
    await start_pairing(client)
    created = await client.post("/v4/web-auth/pairings", headers=WEB, json={})
    await poll(client, pairing)
    await cancel(client, pairing)
    polled = await poll(client, pairing)
    await app_call(client, app, "inspect", pairing)
    await app_call(client, app, "inspect", pairing)
    inspected = await app_call(client, app, "inspect", pairing)

    for answer in (created, polled, inspected):
        assert answer.status_code == 429
        assert answer.json() == {
            "error": "rate_limited",
            "message": CODES["rate_limited"],
            "retry_after": int(answer.headers["retry-after"]),
        }
        assert 1 <= int(answer.headers["retry-after"]) <= 60


# --- The session: refresh and sign-out (B4) --------------------------------


async def test_a_refresh_keeps_the_cookie_and_moves_the_idle_limit(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    await set_row(
        client, AuthSession, (await web_row(client, web.access)).id,
        last_used_at=datetime.now(UTC) - timedelta(days=3),
    )

    answers = await asyncio.gather(*(refresh(client, web.cookie) for _ in range(3)))
    for answer in answers:
        assert answer.status_code == 200, answer.text
        assert set(answer.json()) == {"access_token", "token_type", "expires_in", "user"}
        assert answer.json()["user"]["student_id"] == "B11015000"
        assert "set-cookie" not in answer.headers
    row = await web_row(client, answers[0].json()["access_token"])
    assert datetime.now(UTC) - row.last_used_at < timedelta(minutes=1)
    assert row.revoked_at is None
    full = await client.get(
        "/v4/sync/full", headers={"Authorization": f"Bearer {answers[2].json()['access_token']}"}
    )
    assert full.status_code == 200
    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).where(AuthSession.kind == "web")) == 1


async def test_a_refresh_without_a_live_session_clears_the_cookie(client) -> None:
    missing = await refresh(client, None)
    assert (missing.status_code, error(missing)) == (401, "web_session_missing")

    unknown = await refresh(client, "no-such-cookie")
    assert (unknown.status_code, error(unknown)) == (401, "web_session_ended")
    cleared = unknown.headers["set-cookie"]
    assert cleared.startswith(f"{COOKIE}=") and "Max-Age=0" in cleared
    assert "Path=/v4/web-auth/session" in cleared


async def test_the_idle_and_absolute_limits_end_a_session(client) -> None:
    app = await login(client)
    idle = await sign_in(client, app)
    old = await sign_in(client, app)
    await set_row(
        client, AuthSession, (await web_row(client, idle.access)).id,
        last_used_at=datetime.now(UTC) - timedelta(days=14, seconds=1),
    )
    await set_row(
        client, AuthSession, (await web_row(client, old.access)).id,
        issued_at=datetime.now(UTC) - timedelta(days=31),
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )

    for web in (idle, old):
        answer = await refresh(client, web.cookie)
        assert (answer.status_code, error(answer)) == (401, "web_session_ended")
        row = await web_row(client, web.access)
        assert row.revoked_reason == "expired"
        full = await client.get("/v4/sync/full", headers=web_bearer(web))
        assert (full.status_code, error(full)) == (401, "session_revoked")


async def test_an_access_token_never_outlives_its_session(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    await set_row(
        client, AuthSession, (await web_row(client, web.access)).id,
        expires_at=datetime.now(UTC) + timedelta(seconds=100),
    )
    answer = await refresh(client, web.cookie)
    assert answer.status_code == 200
    assert answer.json()["expires_in"] <= 100
    claims = pyjwt.decode(answer.json()["access_token"], options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] <= 100


async def test_the_refresh_rate_limits(client) -> None:
    state = client.app.state
    assert (state.web_refresh_session_limiter._max_attempts, state.web_refresh_session_limiter._window) == (30, 600)
    assert (state.web_refresh_unknown_limiter._max_attempts, state.web_refresh_unknown_limiter._window) == (30, 60)
    state.web_refresh_session_limiter = SlidingWindowLimiter(2, 600)
    state.web_refresh_unknown_limiter = SlidingWindowLimiter(2, 60)
    # Not /auth/refresh's per-address limiter.
    state.refresh_limiter = SlidingWindowLimiter(0, 60)
    app = await login(client)
    first, second = await sign_in(client, app), await sign_in(client, app)

    assert [(await refresh(client, first.cookie)).status_code for _ in range(3)] == [200, 200, 429]
    assert (await refresh(client, second.cookie)).status_code == 200
    unknown = [(await refresh(client, "nope")).status_code for _ in range(3)]
    assert unknown == [401, 401, 429]
    # The unknown cookies did not stop a live one at the same address.
    assert (await refresh(client, second.cookie)).status_code == 200


async def test_sign_out_ends_the_session_and_clears_the_cookie(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    other = await sign_in(client, app)

    out = await client.post("/v4/web-auth/session/sign-out", headers=with_cookie(web.cookie))
    assert out.status_code == 204
    cleared = out.headers["set-cookie"]
    assert cleared.startswith(f"{COOKIE}=") and "Max-Age=0" in cleared
    assert "Path=/v4/web-auth/session" in cleared
    assert (await web_row(client, web.access)).revoked_reason == "logout"
    full = await client.get("/v4/sync/full", headers=web_bearer(web))
    assert (full.status_code, error(full)) == (401, "session_revoked")
    answer = await refresh(client, web.cookie)
    assert (answer.status_code, error(answer)) == (401, "web_session_ended")
    # The other tab's session goes on.
    assert (await refresh(client, other.cookie)).status_code == 200

    for headers in (WEB, with_cookie(web.cookie), with_cookie("nope")):
        again = await client.post("/v4/web-auth/session/sign-out", headers=headers)
        assert again.status_code == 204
        assert "Max-Age=0" in again.headers["set-cookie"]


async def test_neither_kind_of_refresh_takes_the_others_token(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)

    for prefix in ("/v3", "/v4"):
        answer = await client.post(f"{prefix}/auth/refresh", json={"refresh_token": web.cookie})
        assert answer.status_code == 401
        assert answer.json().get("error", answer.json().get("detail")) == "invalid_refresh_token"
    answer = await refresh(client, app["refresh_token"])
    assert (answer.status_code, error(answer)) == (401, "web_session_ended")
    # The app's own refresh still works, and makes an app session.
    rotated = await client.post("/v4/auth/refresh", json={"refresh_token": app["refresh_token"]})
    assert rotated.status_code == 200
    assert (await web_row(client, rotated.json()["access_token"])).kind == "app"


# --- Read only (B2) ---------------------------------------------------------


def _requires_user(dependant) -> bool:
    from server.auth.dependencies import require_user

    return any(d.call is require_user or _requires_user(d) for d in dependant.dependencies)


def _fill(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


async def test_a_web_session_reads_sync_full_and_is_refused_everywhere_else(client) -> None:
    from fastapi.routing import iter_route_contexts

    app = await login(client)
    web = await sign_in(client, app)
    allowed = {("GET", "/v4/sync/full")}
    checked = []
    for context in iter_route_contexts(client.app.routes):
        route = context.original_route
        if not context.path or not hasattr(route, "dependant"):
            continue
        if not _requires_user(route.dependant):
            continue
        for method in sorted(context.methods or ()):
            path = context.path
            answer = await client.request(method, _fill(path), headers=web_bearer(web))
            checked.append((method, path))
            if (method, path) in allowed:
                assert answer.status_code == 200, answer.text
                continue
            assert answer.status_code == 403, (method, path, answer.text)
            body = answer.json()
            if path.startswith("/v4/"):
                assert body == {"error": "read_only_session", "message": CODES["read_only_session"]}
            else:
                assert body == {"detail": "read_only_session"}, (method, path)
    # Writes on both versions, the web-session routes and the v3 snapshot.
    for expected in (
        ("POST", "/v3/sync/courses/upload"),
        ("POST", "/v4/sync/courses/upload"),
        ("PUT", "/v4/settings/{namespace}"),
        ("POST", "/v3/sync-jobs/run-now"),
        ("DELETE", "/v4/devices/{device_id}"),
        ("POST", "/v4/schedule/sync"),
        ("POST", "/v4/live-activities/register"),
        ("PUT", "/v4/bulletin-subscriptions"),
        ("GET", "/v3/sync/full"),
        ("GET", "/v4/web-sessions"),
        ("DELETE", "/v4/web-sessions"),
        ("POST", "/v4/web-pairings/approve"),
    ):
        assert expected in checked, expected
    assert len(checked) > 60


async def test_the_allowlist_names_the_v4_snapshot() -> None:
    from server.auth.dependencies import READ_ONLY_ROUTES
    from server.routes.sync import snapshot

    endpoint = snapshot.full_sync_v4
    assert READ_ONLY_ROUTES == {("GET", f"{endpoint.__module__}.{endpoint.__qualname__}")}


async def test_any_scope_claim_makes_an_app_session_read_only(client) -> None:
    app = await login(client)
    claims = pyjwt.decode(app["access_token"], options={"verify_signature": False})
    token = issue_access_token(
        JWT_SECRET, user_id=claims["sub"], session_id=claims["sid"],
        device_id=claims["did"], ttl_seconds=900, scope="anything",
    )
    answer = await client.post(
        "/v4/sync/assignments/upload",
        headers={"Authorization": f"Bearer {token}"},
        json={"assignments": []},
    )
    assert (answer.status_code, error(answer)) == (403, "read_only_session")
    plain = await client.post(
        "/v4/sync/assignments/upload", headers=bearer(app), json={"assignments": []}
    )
    assert plain.status_code == 200


# --- No sync side effects (B3, B7) -------------------------------------------


async def test_a_web_read_changes_nothing_a_phone_sees(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    phone_id = uuid.UUID(app["device_id"])
    seen = datetime.now(UTC) - timedelta(days=60)
    async with factory(client)() as s:
        await s.execute(update(UserDevice).where(UserDevice.id == phone_id).values(last_seen_at=seen))
        user = await s.scalar(select(User).where(User.student_id == "B11015000"))
        job = PushJob(
            user_id=user.id, dedupe_key="sync_trigger:web-test", channel="system",
            scenario="sync_trigger", fire_at=datetime.now(UTC) + timedelta(minutes=5),
            payload={"kind": "sync_trigger", "source_device_id": None},
        )
        s.add(job)
        await s.flush()
        delivery = PushDelivery(
            push_job_id=job.id, user_id=user.id, device_id=phone_id,
            provider="apns", token_kind="standard", token_hash="h" * 64,
        )
        s.add(delivery)
        await s.commit()
        delivery_id, user_id = delivery.id, user.id
        logs = await s.scalar(select(func.count()).select_from(SyncLogEntry))

    full = await client.get("/v4/sync/full", headers=web_bearer(web))
    assert full.status_code == 200, full.text
    assert {"courses", "assignments", "course_overrides", "server_hlc"} <= set(full.json())

    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).select_from(SyncLogEntry)) == logs
        assert (await s.get(PushDelivery, delivery_id)).status == PushDeliveryStatus.pending.value
        devices = (await s.execute(select(UserDevice).where(UserDevice.user_id == user_id))).scalars().all()
        assert [d.id for d in devices] == [phone_id]
        assert devices[0].last_seen_at == seen
        assert not any(d.platform == "web" for d in devices)

    # The phone's own read still does all three.
    assert (await client.get("/v4/sync/full", headers=bearer(app))).status_code == 200
    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).select_from(SyncLogEntry)) == logs + 1
        assert (await s.get(PushDelivery, delivery_id)).status == PushDeliveryStatus.skipped.value
        assert (await s.get(UserDevice, phone_id)).last_seen_at > seen


async def test_a_web_session_keeps_no_phone_and_no_moodle_token(client) -> None:
    """Retirement and the credential drop count devices: a web session is none."""
    from server.syncjobs.devices import has_syncing_device

    app = await login(client)
    web = await sign_in(client, app)
    phone_id = uuid.UUID(app["device_id"])
    long_ago = datetime.now(UTC) - timedelta(days=100)
    await set_row(client, UserDevice, phone_id, last_seen_at=long_ago)
    assert (await client.get("/v4/sync/full", headers=web_bearer(web))).status_code == 200

    settings = client.app.state.settings
    async with factory(client)() as s:
        syncing = await s.scalar(
            select(has_syncing_device(settings, datetime.now(UTC), User.id)).where(
                User.student_id == "B11015000"
            )
        )
    assert syncing is False


# --- Web sessions in the app (B6) -------------------------------------------


async def test_the_app_lists_and_ends_web_sessions(client) -> None:
    app = await login(client)
    mac = await login(client, device="mac")
    first, second = await sign_in(client, app), await sign_in(client, mac)
    ended = await sign_in(client, app)
    await client.post("/v4/web-auth/session/sign-out", headers=with_cookie(ended.cookie))
    idle = await sign_in(client, app)
    await set_row(
        client, AuthSession, (await web_row(client, idle.access)).id,
        last_used_at=datetime.now(UTC) - timedelta(days=15),
    )

    listed = await client.get("/v4/web-sessions", headers=bearer(app))
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    first_id = (await web_row(client, first.access)).id
    second_id = (await web_row(client, second.access)).id
    assert [i["id"] for i in items] == [second_id, first_id]
    assert set(items[0]) == {
        "id", "client", "created_at", "last_used_at", "expires_at",
        "idle_expires_at", "approved_by_this_device",
    }
    assert [i["approved_by_this_device"] for i in items] == [False, True]
    assert items[1]["client"]["browser"] == "Chrome"
    last_used = datetime.fromisoformat(items[1]["last_used_at"])
    assert datetime.fromisoformat(items[1]["idle_expires_at"]) - last_used == timedelta(days=14)

    assert (await client.delete(f"/v4/web-sessions/{first_id}", headers=bearer(mac))).status_code == 204
    assert (await client.delete(f"/v4/web-sessions/{first_id}", headers=bearer(app))).status_code == 204
    assert (await web_row(client, first.access)).revoked_reason == "ended_by_app"
    full = await client.get("/v4/sync/full", headers=web_bearer(first))
    assert (full.status_code, error(full)) == (401, "session_revoked")

    stranger = await login(client, student_id="B11015001")
    for path in (f"/v4/web-sessions/{second_id}", "/v4/web-sessions/999999"):
        answer = await client.delete(path, headers=bearer(stranger))
        assert (answer.status_code, error(answer)) == (404, "web_session_not_found")
    app_row = await web_row(client, app["access_token"])
    answer = await client.delete(f"/v4/web-sessions/{app_row.id}", headers=bearer(app))
    assert (answer.status_code, error(answer)) == (404, "web_session_not_found")

    assert (await client.delete("/v4/web-sessions", headers=bearer(app))).json() == {"ended": 1}
    assert (await client.delete("/v4/web-sessions", headers=bearer(app))).json() == {"ended": 0}
    assert (await client.get("/v4/web-sessions", headers=bearer(app))).json() == {"items": []}
    answer = await refresh(client, second.cookie)
    assert (answer.status_code, error(answer)) == (401, "web_session_ended")


async def _assert_ended(client, web, reason: str | None = "approver_signed_out") -> None:
    row = await web_row(client, web.access)
    if reason is None:
        assert row is None
    else:
        assert row.revoked_reason == reason
    full = await client.get("/v4/sync/full", headers=web_bearer(web))
    assert (full.status_code, error(full)) == (401, "session_revoked")
    answer = await refresh(client, web.cookie)
    assert (answer.status_code, error(answer)) == (401, "web_session_ended")


async def test_the_approving_phones_sign_out_ends_its_web_sessions(client) -> None:
    app = await login(client)
    mac = await login(client, device="mac")
    web, on_mac = await sign_in(client, app), await sign_in(client, mac)

    assert (await client.delete("/v4/devices/iphone-B11015000", headers=bearer(app))).status_code == 204
    await _assert_ended(client, web)
    # Signing in on the phone again does not bring it back.
    await login(client)
    await _assert_ended(client, web)
    # The Mac's web session goes on.
    assert (await refresh(client, on_mac.cookie)).status_code == 200


async def test_a_v3_logout_of_the_approving_device_ends_its_web_sessions(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    assert (await client.post("/v3/auth/logout", headers=bearer(app))).status_code == 204
    await _assert_ended(client, web)


async def test_retirement_of_the_approving_device_ends_its_web_sessions(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    phone_id = uuid.UUID(app["device_id"])
    async with factory(client)() as s:
        await s.execute(
            update(AuthSession)
            .where(AuthSession.device_id == phone_id)
            .values(revoked_at=datetime.now(UTC), revoked_reason="logout")
        )
        await s.execute(
            update(UserDevice)
            .where(UserDevice.id == phone_id)
            .values(last_seen_at=datetime.now(UTC) - timedelta(days=8))
        )
        await s.commit()

    assert await retire_dead_devices(factory(client)) == 1
    await _assert_ended(client, web)


async def test_another_students_sign_in_on_the_phone_ends_its_web_sessions(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    client.app.state.moodle_verifier = StaticMoodleVerifier(
        MoodleVerifyResult(ok=True, username="b11015001")
    )
    other = await client.post(
        "/v4/auth/login",
        json={
            "student_id": "B11015001",
            "moodle_token": "tok",
            "device_info": {"client_device_id": "iphone-B11015000", "platform": "ios"},
        },
    )
    assert other.status_code == 200, other.text
    await _assert_ended(client, web, reason=None)


async def test_a_web_session_with_a_deleted_approver_is_refused(client) -> None:
    """A soft delete that a sign-out path missed still ends it."""
    app = await login(client)
    web = await sign_in(client, app)
    await set_row(client, UserDevice, uuid.UUID(app["device_id"]), deleted_at=datetime.now(UTC))

    full = await client.get("/v4/sync/full", headers=web_bearer(web))
    assert (full.status_code, error(full)) == (401, "session_revoked")
    answer = await refresh(client, web.cookie)
    assert (answer.status_code, error(answer)) == (401, "web_session_ended")
    assert (await web_row(client, web.access)).revoked_reason == "approver_signed_out"


async def test_the_purge_locks_a_web_sessions_approving_device_first(client) -> None:
    """The lock order of server/AGENTS.md: a retention batch locks the devices
    of its rows before it deletes them, the approving device of a web session
    too, so a sign-in deleting that phone, whose cascade deletes the web
    sessions, waits for the batch or the batch for it (review r5)."""
    from sqlalchemy import text

    from server.auth.retention import prune_expired_sessions

    app = await login(client)
    phone = uuid.UUID(app["device_id"])
    long_ago = datetime.now(UTC) - timedelta(days=60)
    async with factory(client)() as s:
        user = await s.scalar(select(User).where(User.student_id == "B11015000"))
        s.add_all(
            AuthSession(
                user_id=user.id, kind="web", approved_by_device_id=phone,
                refresh_token_hash=f"old-web-{n}", issued_at=long_ago - timedelta(days=30),
                expires_at=long_ago, revoked_at=long_ago, revoked_reason="expired",
            )
            for n in range(2)
        )
        await s.commit()

    async with factory(client)() as signing_in:
        await signing_in.execute(
            select(UserDevice.id).where(UserDevice.id == phone).with_for_update()
        )
        purge = asyncio.create_task(
            prune_expired_sessions(factory(client), client.app.state.settings)
        )
        await asyncio.sleep(1.0)
        waiting = not purge.done()
        # The batch has not taken the web sessions it would delete.
        free = await signing_in.execute(
            text(
                "SELECT id FROM auth_sessions WHERE refresh_token_hash LIKE 'old-web-%'"
                " FOR UPDATE NOWAIT"
            )
        )
        assert len(free.all()) == 2
        await signing_in.execute(delete(UserDevice).where(UserDevice.id == phone))
        await signing_in.commit()
    await asyncio.wait_for(purge, timeout=10)
    assert waiting, "the purge deleted web sessions without locking their approving device"


# --- CORS (B5) --------------------------------------------------------------

PUBLIC_GETS = (
    "/v4/calendar/semesters",
    "/v4/calendar/course-changes?term=1151",
    "/v4/bulletins/taxonomy",
    "/v4/bulletins",
    "/v4/bulletins/999999",
)


async def test_no_cache_keeps_a_web_sign_in_or_snapshot_answer(client, monkeypatch) -> None:
    """Security review L4: W1 to W5 hand out secrets and tokens and the
    snapshot a student's data, so every answer of theirs, an error too, is
    `no-store`, and stays out of a shared lab computer's disk cache."""
    app = await login(client)
    pairing = await start_pairing(client)
    answers = {
        "W1": await client.post("/v4/web-auth/pairings", headers=WEB, json={}),
        "W1 403": await client.post("/v4/web-auth/pairings", json={}),
        "W2 pending": await poll(client, pairing),
        "W2 404": await poll(client, {**pairing, "pairing_id": str(uuid.uuid4())}),
        "W2 422": await poll(client, {**pairing, "pairing_id": "not-a-uuid"}),
        "W3": await cancel(client, pairing),
        "W3 404": await cancel(client, {**pairing, "poll_secret": "wrong"}),
    }
    web = await sign_in(client, app)
    answers |= {
        "W2 pickup": web.response,
        "W4": await refresh(client, web.cookie),
        "W4 401": await refresh(client, "no-such-cookie"),
        "full, web": await client.get("/v4/sync/full", headers=web_bearer(web)),
        "full, app": await client.get("/v4/sync/full", headers=bearer(app)),
        "full 401": await client.get("/v4/sync/full"),
        "W5": await client.post("/v4/web-auth/session/sign-out", headers=with_cookie(web.cookie)),
    }

    async def broken(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("server.routes.sync.snapshot._read_full_snapshot", broken)
    transport = ASGITransport(app=client.app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as unraised:
        answers["full 500"] = await unraised.get("/v4/sync/full", headers=bearer(app))
    monkeypatch.undo()

    assert answers["full 500"].status_code == 500
    for name, answer in answers.items():
        assert answer.headers.get("cache-control") == "no-store", (name, answer.status_code)
    # The public reads keep their own caching, and other routes get nothing.
    for path in PUBLIC_GETS:
        answer = await client.get(path, headers=WEB)
        assert "no-store" not in answer.headers.get("cache-control", ""), path
    assert "cache-control" not in (await client.get("/v4/sync/revision", headers=bearer(app))).headers
    assert "cache-control" not in (await client.get("/v3/sync/full", headers=bearer(app))).headers


async def test_the_public_reads_answer_cors_without_credentials(client) -> None:
    for path in PUBLIC_GETS:
        answer = await client.get(path, headers={"Origin": "https://web.tigerduck.app"})
        assert answer.status_code in (200, 404), (path, answer.text)
        assert answer.headers["access-control-allow-origin"] == "https://web.tigerduck.app", path
        assert "access-control-allow-credentials" not in answer.headers, path
        assert "Origin" in answer.headers["vary"], path
        assert answer.headers["access-control-expose-headers"] == "Retry-After"
    # No preflight for these: a GET with no Authorization is a simple request.
    plain = await client.get("/v4/bulletins/taxonomy")
    assert "access-control-allow-origin" not in plain.headers
    assert "Origin" in plain.headers["vary"]


async def test_the_snapshot_answers_cors_for_a_bearer_token_without_credentials(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    pre = await client.options(
        "/v4/sync/full",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert pre.headers["access-control-allow-methods"] == "GET"
    assert pre.headers["access-control-allow-headers"] == "Authorization, Content-Type"
    assert pre.headers["access-control-max-age"] == "600"
    assert "access-control-allow-credentials" not in pre.headers

    full = await client.get("/v4/sync/full", headers={**web_bearer(web), **WEB})
    assert full.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "access-control-allow-credentials" not in full.headers
    refused = await client.get("/v4/sync/full", headers=WEB)
    assert refused.status_code == 401
    assert refused.headers["access-control-allow-origin"] == "http://localhost:5173"


async def test_credentials_only_on_the_cookie_routes(client) -> None:
    credentialed = {
        f"/v4/web-auth/pairings/{uuid.uuid4()}/poll",
        "/v4/web-auth/session/refresh",
        "/v4/web-auth/session/sign-out",
    }
    for path in credentialed | {
        "/v4/web-auth/pairings", f"/v4/web-auth/pairings/{uuid.uuid4()}/cancel"
    }:
        pre = await client.options(
            path,
            headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"},
        )
        assert pre.status_code == 204, path
        assert pre.headers["access-control-allow-methods"] == "POST"
        answer = await client.post(path, headers=WEB, json={"poll_secret": "x"})
        has = "access-control-allow-credentials" in answer.headers
        assert has == (path in credentialed), path
        assert pre.headers.get("access-control-allow-credentials") == (
            "true" if path in credentialed else None
        ), path


async def test_no_cors_for_other_origins_routes_methods_or_v3(client) -> None:
    cases = [
        ("https://evil.example", "/v4/sync/full", "GET"),
        ("https://evil.example", "/v4/web-auth/session/refresh", "POST"),
        ("http://localhost:5173", "/v4/sync/courses/upload", "POST"),
        ("http://localhost:5173", "/v4/sync/full", "DELETE"),
        ("http://localhost:5173", "/v4/sync/revision", "GET"),
        ("http://localhost:5173", "/v4/web-sessions", "GET"),
        ("http://localhost:5173", "/v4/web-pairings/approve", "POST"),
        ("http://localhost:5173", "/v3/sync/full", "GET"),
        ("http://localhost:5173", "/v3/calendar/semesters", "GET"),
    ]
    for origin, path, method in cases:
        pre = await client.options(
            path, headers={"Origin": origin, "Access-Control-Request-Method": method}
        )
        assert "access-control-allow-origin" not in pre.headers, (origin, path, method)
        assert pre.status_code == 405, (origin, path, method)
    for path in ("/v3/calendar/semesters", "/v4/sync/revision"):
        answer = await client.get(path, headers=WEB)
        assert "access-control-allow-origin" not in answer.headers, path
    evil = await client.get("/v4/calendar/semesters", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in evil.headers


# --- No Moodle token in served HTML (B8) ------------------------------------

TOKENIZED_INTRO = (
    '<p>Read <a href="https://moodle.ntust.edu.tw/webservice/pluginfile.php/9/a.pdf'
    '?forcedownload=1&amp;token=0123456789abcdef">this</a>'
    '<img src="https://moodle.ntust.edu.tw/tokenpluginfile.php/KEY123/9/b.png"></p>'
)
TOKENIZED_URL = "https://moodle.ntust.edu.tw/mod/assign/view.php?id=4&wstoken=0123456789abcdef"


async def test_a_web_session_gets_no_token_and_an_app_gets_the_html_as_stored(client) -> None:
    app = await login(client)
    web = await sign_in(client, app)
    async with factory(client)() as s:
        user = await s.scalar(select(User).where(User.student_id == "B11015000"))
        s.add(
            UserAssignment(
                user_id=user.id, moodle_course_id=7001, moodle_assignment_id=88,
                title="Essay", intro_html=TOKENIZED_INTRO, moodle_url=TOKENIZED_URL,
            )
        )
        await s.commit()

    for prefix in ("/v3", "/v4"):
        mine = (await client.get(f"{prefix}/sync/full", headers=bearer(app))).json()
        assert (mine["assignments"][0]["intro_html"], mine["assignments"][0]["moodle_url"]) == (
            TOKENIZED_INTRO, TOKENIZED_URL
        ), prefix
    served = (await client.get("/v4/sync/full", headers=web_bearer(web))).json()["assignments"][0]
    assert "0123456789abcdef" not in served["intro_html"]
    assert "KEY123" not in served["intro_html"]
    # The attributes that carried a token go; the text and the tags stay.
    assert served["intro_html"] == "<p>Read <a>this</a><img></p>"
    assert served["moodle_url"] is None


async def test_a_web_snapshot_is_scrubbed_off_the_event_loop(client, monkeypatch) -> None:
    """Security review M2: a student's own intros must not stall every other
    request, so the scrub runs in a worker thread."""
    import threading

    from server.sync import token_scrub

    threads: list[int] = []
    scrub = token_scrub.scrub_html

    def spy(text: str | None) -> str | None:
        threads.append(threading.get_ident())
        return scrub(text)

    monkeypatch.setattr(token_scrub, "scrub_html", spy)
    app = await login(client)
    web = await sign_in(client, app)
    async with factory(client)() as s:
        user = await s.scalar(select(User).where(User.student_id == "B11015000"))
        s.add(
            UserAssignment(
                user_id=user.id, moodle_course_id=7001, moodle_assignment_id=88,
                title="Essay", intro_html=TOKENIZED_INTRO, moodle_url=TOKENIZED_URL,
            )
        )
        await s.commit()

    served = await client.get("/v4/sync/full", headers=web_bearer(web))
    assert served.status_code == 200, served.text
    assert served.json()["assignments"][0]["intro_html"] == "<p>Read <a>this</a><img></p>"
    assert threads and threading.get_ident() not in threads


# --- Housekeeping -----------------------------------------------------------


async def test_pairings_go_a_day_after_they_expire(client) -> None:
    fresh = await start_pairing(client)
    old = await start_pairing(client)
    await set_row(
        client, WebPairing, uuid.UUID(old["pairing_id"]),
        expires_at=datetime.now(UTC) - timedelta(days=1, seconds=1),
    )

    assert await prune_web_pairings(factory(client)) == 1
    async with factory(client)() as s:
        assert await s.get(WebPairing, uuid.UUID(fresh["pairing_id"])) is not None
        assert await s.get(WebPairing, uuid.UUID(old["pairing_id"])) is None


async def test_the_pairing_purge_goes_in_batches_without_the_timeout(client, monkeypatch) -> None:
    """Security review L3: a day of W1 floods must not make one DELETE that
    the 30 s statement timeout cancels every night, so the table only grows."""
    from sqlalchemy import event

    from server.auth import retention

    monkeypatch.setattr(retention, "PRUNE_BATCH_ROWS", 2, raising=False)
    old = [uuid.UUID((await start_pairing(client))["pairing_id"]) for _ in range(5)]
    fresh = uuid.UUID((await start_pairing(client))["pairing_id"])
    async with factory(client)() as s:
        await s.execute(
            update(WebPairing)
            .where(WebPairing.id.in_(old))
            .values(expires_at=datetime.now(UTC) - timedelta(days=1, seconds=1))
        )
        await s.commit()

    statements: list[str] = []

    def seen(_conn, _cursor, statement, *_args) -> None:
        statements.append(" ".join(statement.split()))

    engine = client.app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", seen)
    try:
        assert await prune_web_pairings(factory(client)) == 5
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    deletes = [i for i, st in enumerate(statements) if st.startswith("DELETE FROM web_pairings")]
    # 2, 2 and the last 1.
    assert len(deletes) == 3
    for at in deletes:
        # Each batch in a transaction of its own, without the timeouts.
        assert "set_config('statement_timeout', '0', true)" in statements[at - 1]
    async with factory(client)() as s:
        assert await s.scalar(select(func.count()).select_from(WebPairing)) == 1
        assert await s.get(WebPairing, fresh) is not None


async def test_an_ipv6_client_is_limited_by_its_64(client) -> None:
    """Security review L3: a host or LAN holds a whole /64, so a per-address
    limit counts IPv6 by it, as it counts an IPv4 address whole."""
    state = client.app.state
    state.web_pairing_ip_limiter = SlidingWindowLimiter(2, 60)
    state.web_pairing_poll_ip_limiter = SlidingWindowLimiter(2, 60)
    state.web_refresh_unknown_limiter = SlidingWindowLimiter(2, 60)
    unknown = {"pairing_id": str(uuid.uuid4()), "poll_secret": "x"}

    async def answers(host: str) -> list[int]:
        transport = ASGITransport(app=client.app, client=(host, 4000))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            return [
                (await c.post("/v4/web-auth/pairings", headers=WEB, json={})).status_code,
                (await poll(c, unknown)).status_code,
                (await refresh(c, "unknown-cookie")).status_code,
            ]

    assert await answers("2001:db8:1:2::1") == [200, 404, 401]
    assert await answers("2001:db8:1:2:ffff:ffff:ffff:ffff") == [200, 404, 401]
    assert await answers("2001:db8:1:2::3") == [429, 429, 429]
    # The next /64 is another client, and IPv4 counts by the address.
    assert await answers("2001:db8:1:3::1") == [200, 404, 401]
    assert await answers("203.0.113.1") == [200, 404, 401]
    assert await answers("203.0.113.1") == [200, 404, 401]
    assert await answers("203.0.113.1") == [429, 429, 429]
    assert await answers("203.0.113.2") == [200, 404, 401]
    # An IPv4 address mapped into IPv6 is that IPv4 address.
    assert await answers("::ffff:203.0.113.2") == [200, 404, 401]
    assert await answers("::ffff:203.0.113.2") == [429, 429, 429]


async def test_the_v4_envelope_carries_a_detail_dicts_fields() -> None:
    from server.api_v4 import envelope

    assert envelope(429, {"detail": {"error": "rate_limited", "retry_after": 7}}) == {
        "error": "rate_limited", "message": CODES["rate_limited"], "retry_after": 7,
    }


async def test_every_cors_route_is_a_mounted_route(client) -> None:
    from fastapi.routing import iter_route_contexts

    from server.web_cors import WEB_ROUTES

    mounted = {
        (method, re.sub(r"\{[^}]+\}", "{}", context.path))
        for context in iter_route_contexts(client.app.routes)
        if context.path
        for method in context.methods or ()
    }
    for method, path, _credentials in WEB_ROUTES:
        assert (method, f"/v4{path}") in mounted, (method, path)
