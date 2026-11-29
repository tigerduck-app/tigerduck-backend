"""/v4 routes of TigerDuck Web's read-only sessions (docs/web-sessions.md).

`web_auth_router` is the browser's, under `/web-auth`: it takes no Bearer
token, and only requests from the web's origins (`require_web_origin`).
`pairings_router` and `sessions_router` are the apps', on their Bearer
session; `require_user` refuses a web session there. All three are mounted
on /v4 only (`server/main.py`).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from server.auth import web_client, web_sessions
from server.auth.dependencies import CurrentAuth, CurrentAuthDep
from server.auth.models import AuthSession, User, WebPairing
from server.config import Settings
from server.db import SessionDep
from server.routes.auth import _client_ip
from server.sync.merge import ArrivalDep
from server.sync.serializers import _iso

# A browser sends this of a request a page makes to its own site.
_SAME_SITE_FETCH = frozenset({"same-origin", "same-site"})


def require_web_origin(request: Request) -> None:
    """Only TigerDuck Web's pages: an `Origin` it lists, and a
    `Sec-Fetch-Site`, when sent, that is not another site's. Stricter than
    the portal's check (`portal/app/access.py`): no `Origin` is refused,
    since only a browser calls these routes."""
    settings: Settings = request.app.state.settings
    origin = request.headers.get("origin")
    site = request.headers.get("sec-fetch-site")
    if (
        origin is None
        or origin.rstrip("/") not in settings.web_allowed_origins
        or (site is not None and site not in _SAME_SITE_FETCH)
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="origin_not_allowed")


web_auth_router = APIRouter(
    prefix="/web-auth", tags=["web-auth"], dependencies=[Depends(require_web_origin)]
)
pairings_router = APIRouter(prefix="/web-pairings", tags=["web-sessions"])
sessions_router = APIRouter(prefix="/web-sessions", tags=["web-sessions"])


class PollSecretRequest(BaseModel):
    poll_secret: str = Field(min_length=1, max_length=128)


class CodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=128)


def _user(user: User) -> dict:
    return {"student_id": user.student_id, "display_name": user.display_name}


def _signed_in(result: web_sessions.SignedIn) -> dict:
    return {
        "access_token": result.access_token,
        "token_type": "Bearer",
        "expires_in": result.expires_in,
        "user": _user(result.user),
    }


def _client_key(request: Request) -> str:
    """The client's key in a per-address limit: its IPv4 address, or its
    IPv6 /64 (`web_client.limit_key`)."""
    return web_client.limit_key(_client_ip(request))


def _client_network(request: Request) -> str:
    """Where a new client counts while a limiter is full of live counters:
    its /24 or /48 (`web_client.network_of`)."""
    return web_client.network_of(_client_ip(request)) or "unknown"


def _poll_address_limit(request: Request) -> None:
    """W2 and W3's budget per client address, counted before anything else.
    A pairing id that is not a UUID never gets here: FastAPI refuses it
    with 422 first, so no limiter keeps any of it."""
    web_sessions.check_limit(
        request.app.state.web_pairing_poll_ip_limiter,
        f"web-poll-address:{_client_key(request)}",
        f"web-poll-address-network:{_client_network(request)}",
    )


def _settings(request: Request) -> Settings:
    return request.app.state.settings


SettingsDep = Annotated[Settings, Depends(_settings)]


# --- The browser's ----------------------------------------------------------


@web_auth_router.post("/pairings")
async def create_pairing(
    request: Request, session: SessionDep, settings: SettingsDep, now: ArrivalDep
) -> dict:
    web_sessions.check_limit(
        request.app.state.web_pairing_ip_limiter,
        f"web-pairing:{_client_key(request)}",
        f"web-pairing-network:{_client_network(request)}",
    )
    new = await web_sessions.create_pairing(
        session, web_client.describe(request, settings), now
    )
    return {
        "pairing_id": str(new.pairing.id),
        "code": new.code,
        "poll_secret": new.poll_secret,
        "confirmation_number": new.pairing.confirmation_number,
        "expires_at": _iso(new.pairing.expires_at),
        "expires_in": web_sessions.seconds_left(new.pairing.expires_at, now),
        "poll_interval": web_sessions.POLL_INTERVAL_SECONDS,
    }


@web_auth_router.post("/pairings/{pairing_id}/poll")
async def poll_pairing(
    pairing_id: uuid.UUID,
    payload: PollSecretRequest,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    now: ArrivalDep,
) -> Response:
    _poll_address_limit(request)
    result = await web_sessions.poll(
        session,
        settings,
        pairing_id=pairing_id,
        poll_secret=payload.poll_secret,
        limiter=request.app.state.web_pairing_poll_limiter,
        client_network=_client_network(request),
        now=now,
    )
    if isinstance(result, int):
        return JSONResponse({"status": "pending", "expires_in": result})
    assert result.cookie is not None  # a pickup sets it
    # Committed before the cookie goes out: a reply that fails to commit
    # must not hand over a session that does not exist.
    await session.commit()
    response = JSONResponse({"status": "approved", **_signed_in(result)})
    web_sessions.set_cookie(response, settings, result.cookie, result.cookie_max_age)
    return response


@web_auth_router.post(
    "/pairings/{pairing_id}/cancel", status_code=status.HTTP_204_NO_CONTENT
)
async def cancel_pairing(
    pairing_id: uuid.UUID,
    payload: PollSecretRequest,
    request: Request,
    session: SessionDep,
    now: ArrivalDep,
) -> None:
    _poll_address_limit(request)
    await web_sessions.cancel(
        session,
        pairing_id=pairing_id,
        poll_secret=payload.poll_secret,
        limiter=request.app.state.web_pairing_poll_limiter,
        client_network=_client_network(request),
        now=now,
    )


@web_auth_router.post("/session/refresh")
async def refresh_web_session(
    request: Request, session: SessionDep, settings: SettingsDep, now: ArrivalDep
) -> dict:
    result = await web_sessions.refresh(
        session,
        settings,
        cookie=request.cookies.get(web_sessions.cookie_name(settings)),
        client_key=_client_key(request),
        client_network=_client_network(request),
        session_limiter=request.app.state.web_refresh_session_limiter,
        unknown_limiter=request.app.state.web_refresh_unknown_limiter,
        now=now,
    )
    return _signed_in(result)


@web_auth_router.post("/session/sign-out", status_code=status.HTTP_204_NO_CONTENT)
async def sign_out_web_session(
    request: Request, session: SessionDep, settings: SettingsDep, now: ArrivalDep
) -> Response:
    await web_sessions.sign_out(
        session,
        settings,
        cookie=request.cookies.get(web_sessions.cookie_name(settings)),
        now=now,
    )
    await session.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    web_sessions.clear_cookie(response, settings)
    return response


# --- The app's --------------------------------------------------------------


def _pairing(pairing: WebPairing, now) -> dict:
    return {
        "confirmation_number": pairing.confirmation_number,
        "client": pairing.client,
        "created_at": _iso(pairing.created_at),
        "expires_at": _iso(pairing.expires_at),
        "expires_in": web_sessions.seconds_left(pairing.expires_at, now),
    }


def _app_limit(request: Request, auth: CurrentAuth) -> None:
    web_sessions.check_limit(
        request.app.state.web_pairing_app_limiter, f"web-app:{auth.user_id}"
    )


@pairings_router.post("/inspect")
async def inspect_pairing(
    payload: CodeRequest,
    auth: CurrentAuthDep,
    request: Request,
    session: SessionDep,
    now: ArrivalDep,
) -> dict:
    _app_limit(request, auth)
    pairing = await web_sessions.inspect(
        session, device_id=auth.device_id, code=payload.code, now=now
    )
    return _pairing(pairing, now)


@pairings_router.post("/approve")
async def approve_pairing(
    payload: CodeRequest,
    auth: CurrentAuthDep,
    request: Request,
    session: SessionDep,
    now: ArrivalDep,
) -> dict:
    _app_limit(request, auth)
    pairing = await web_sessions.approve(
        session,
        user_id=auth.user_id,
        session_id=auth.session_id,
        device_id=auth.device_id,
        code=payload.code,
        now=now,
    )
    return _pairing(pairing, now)


@pairings_router.post("/deny", status_code=status.HTTP_204_NO_CONTENT)
async def deny_pairing(
    payload: CodeRequest,
    auth: CurrentAuthDep,
    request: Request,
    session: SessionDep,
    now: ArrivalDep,
) -> None:
    _app_limit(request, auth)
    await web_sessions.deny(
        session,
        user_id=auth.user_id,
        session_id=auth.session_id,
        device_id=auth.device_id,
        code=payload.code,
        now=now,
    )


def _web_session(settings: Settings, web: AuthSession, auth: CurrentAuth) -> dict:
    return {
        "id": web.id,
        "client": web.client,
        "created_at": _iso(web.issued_at),
        "last_used_at": _iso(web.last_used_at),
        "expires_at": _iso(web.expires_at),
        "idle_expires_at": _iso(web_sessions.idle_expires_at(settings, web)),
        "approved_by_this_device": (
            auth.device_id is not None and web.approved_by_device_id == auth.device_id
        ),
    }


@sessions_router.get("")
async def list_web_sessions(
    auth: CurrentAuthDep, session: SessionDep, settings: SettingsDep, now: ArrivalDep
) -> dict:
    rows = await web_sessions.list_live(session, settings, user_id=auth.user_id, now=now)
    return {"items": [_web_session(settings, web, auth) for web in rows]}


@sessions_router.delete("/{web_session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def end_web_session(
    web_session_id: int, auth: CurrentAuthDep, session: SessionDep, now: ArrivalDep
) -> None:
    await web_sessions.end_one(
        session, user_id=auth.user_id, web_session_id=web_session_id, now=now
    )


@sessions_router.delete("")
async def end_web_sessions(
    auth: CurrentAuthDep, session: SessionDep, settings: SettingsDep, now: ArrivalDep
) -> dict:
    return {
        "ended": await web_sessions.end_all(
            session, settings, user_id=auth.user_id, now=now
        )
    }
