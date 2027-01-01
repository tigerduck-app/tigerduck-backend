"""What the apps' Home tab shows (docs/portal/MOCK-SPEC.md 2.12 and 3.4-3.5),
on `/v4` only and without a sign-in, since a signed-out device greets too:
the greeting rules for the caller's app and version, the default icon
order, whether Home snows and the oldest version each channel serves. The app
matches the rules to its own clock and draws one."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select

from server.app_home.models import HomeGreeting, HomeSettings
from server.auth.app_minimums import shown_minimums
from server.auth.models.enums import APP_FAMILIES
from server.db import SessionDep
from server.http_cache import not_modified
from server.push.client_versions import parse_app_version, version_below

router = APIRouter(tags=["app-home"])

# The platforms with a Home tab.
HomePlatform = Literal["ios", "ipados", "macos", "android", "windows", "linux"]


def _shown(rule: HomeGreeting, family: str | None, version: tuple[int, ...] | None) -> bool:
    if rule.family is not None and rule.family != family:
        return False
    if rule.min_version is None:
        return True
    minimum = parse_app_version(rule.min_version)
    return version is not None and minimum is not None and not version_below(version, minimum)


def _greeting(rule: HomeGreeting) -> dict:
    return {
        "id": rule.id,
        "start": rule.start_time.strftime("%H:%M"),
        "end": rule.end_time.strftime("%H:%M"),
        "weekdays": sorted(rule.weekdays),
        "date_from": rule.date_from.isoformat() if rule.date_from else None,
        "date_to": rule.date_to.isoformat() if rule.date_to else None,
        "weight": rule.weight,
        "text_zh": rule.text_zh,
        "text_en": rule.text_en,
    }


@router.get("/app-home")
async def app_home(
    request: Request,
    session: SessionDep,
    platform: HomePlatform,
    app_version: Annotated[str, Query(max_length=32)],
) -> Response:
    # Windows and Linux have no family-specific greetings or mobile version floor.
    family = APP_FAMILIES.get(platform)
    version = parse_app_version(app_version)
    rules = (
        await session.execute(
            select(HomeGreeting).where(HomeGreeting.enabled.is_(True)).order_by(HomeGreeting.id)
        )
    ).scalars()
    settings = (
        await session.execute(select(HomeSettings.icon_order, HomeSettings.snow).where(HomeSettings.id == 1))
    ).one_or_none()
    body = {
        "greetings": [_greeting(r) for r in rules if _shown(r, family, version)],
        "icon_order": (settings.icon_order if settings else None) or [],
        "snow": bool(settings and settings.snow),
        "minimum_versions": await shown_minimums(session, request.app.state),
    }
    # An app keeps only the fields its version knows, so the version is part of the
    # ETag: an updated app reads the whole answer again, unchanged or not.
    key = json.dumps([app_version, body], sort_keys=True)
    etag = 'W/"' + hashlib.sha256(key.encode()).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if not_modified(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return JSONResponse({**body, "fetched_at": datetime.now(UTC).isoformat()}, headers=headers)
