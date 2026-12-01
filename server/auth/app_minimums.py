"""The minimum app version each channel serves (`app_min_versions`, set in
the portal, docs/portal/MOCK-SPEC.md 2.2): a signed-in request from a device
whose stored version is older answers 410 `app_version_retired`. Sign-in,
register and the other routes an app recovers through take
`AnyAppVersionDep` instead and are never refused."""

from __future__ import annotations

import time
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.models import AppMinVersion
from server.push.client_versions import parse_app_version, version_below

#: How long a worker serves the minimums it read before reading them again.
CACHE_SECONDS = 30.0

RETIRED = "app_version_retired"

#: `app_channel()` (server/auth/activity.py) to `app_min_versions.channel`;
#: an Android device whose version is unknown has no channel to gate.
MINIMUM_CHANNELS = {"apple": "apple", "android_play": "play", "android_fdroid": "fdroid"}


@dataclass(frozen=True)
class _Minimums:
    by_channel: dict[str, tuple[int, ...]]
    read_at: float


async def minimums(session: AsyncSession, state: object) -> dict[str, tuple[int, ...]]:
    """The channels' minimums, read again once `CACHE_SECONDS` have passed."""
    cached: _Minimums | None = getattr(state, "app_minimums", None)
    now = time.monotonic()
    if cached is not None and now - cached.read_at < CACHE_SECONDS:
        return cached.by_channel
    rows = await session.execute(
        select(AppMinVersion.channel, AppMinVersion.min_version).where(
            AppMinVersion.min_version.is_not(None)
        )
    )
    by_channel = {
        channel: parsed
        for channel, version in rows
        if (parsed := parse_app_version(version)) is not None
    }
    state.app_minimums = _Minimums(by_channel, now)  # type: ignore[attr-defined]
    return by_channel


async def refuse_retired(
    session: AsyncSession, state: object, channel: str | None, app_version: str | None
) -> None:
    """410 `app_version_retired` when the device's stored version is below
    its channel's minimum. `channel` is the device's `app_channel()`. A
    device that never sent a version, or one that does not parse, is not
    refused here."""
    gated = MINIMUM_CHANNELS.get(channel or "")
    parsed = parse_app_version(app_version)
    if gated is None or parsed is None:
        return
    minimum = (await minimums(session, state)).get(gated)
    if minimum is not None and version_below(parsed, minimum):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=RETIRED)
