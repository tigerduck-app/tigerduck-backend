"""`/v4/app-builds` (docs/api-v4.md): the newest TestFlight builds, for an app
installed from TestFlight to tell whether it is behind."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response, status

from server.app_home.testflight import PLATFORMS, BetaBuilds

router = APIRouter(prefix="/app-builds", tags=["app-builds"])


@router.get("/testflight")
async def testflight_builds(
    request: Request, response: Response, platform: Literal["ios", "ipados", "macos"]
) -> dict[str, Any]:
    builds: BetaBuilds | None = request.app.state.testflight_builds
    newest = builds.newest.get(PLATFORMS[platform]) if builds else None
    if newest is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "testflight_builds_not_found")
    response.headers["Cache-Control"] = "no-cache"
    return {audience: asdict(build) if build else None for audience, build in newest.items()}
