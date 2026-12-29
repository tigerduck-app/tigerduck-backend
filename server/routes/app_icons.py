"""The app's icons for websites and anything else without the app (docs/api-v4.md),
on `/v4` only and without a sign-in. `scripts/render_app_icons.py` draws them."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.app_home.models import HomeSettings
from server.db import SessionDep
from server.http_cache import not_modified
from server.state_cache import cached

router = APIRouter(prefix="/app-icons", tags=["app-icons"])

_PICTURES = Path(__file__).resolve().parents[1] / "app_home" / "app_icons"
_ETAGS = {
    (path.parent.name, path.stem): f'"{hashlib.sha256(path.read_bytes()).hexdigest()[:32]}"'
    for path in _PICTURES.glob("*/*.png")
}
ICONS = sorted({name for name, _ in _ETAGS})
_HEADERS = {"Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=300"}


async def _read_default(session: AsyncSession) -> str:
    order = await session.scalar(select(HomeSettings.icon_order).where(HomeSettings.id == 1))
    return next((name for name in order or [] if name in ICONS), "TigerDuck")


async def _default(session: AsyncSession, state: object) -> str:
    """The first icon of the portal's order drawn here, as an app takes the first it ships."""
    return await cached(state, "default_app_icon", lambda: _read_default(session))


@router.get("")
async def app_icons(request: Request, session: SessionDep) -> JSONResponse:
    default = await _default(session, request.app.state)
    return JSONResponse({"default": default, "icons": ICONS}, headers=_HEADERS)


@router.get("/{name}/{version}.png")
async def app_icon(name: str, version: str, request: Request, session: SessionDep) -> Response:
    if name == "default":
        name = await _default(session, request.app.state)
    etag = _ETAGS.get((name, version))
    if etag is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "app_icon_not_found", headers=_HEADERS)
    headers = {**_HEADERS, "ETag": etag}
    if not_modified(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return FileResponse(_PICTURES / name / f"{version}.png", headers=headers)
