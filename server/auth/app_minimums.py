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

from server.auth.activity import FDROID_SUFFIX
from server.auth.models import AppMinVersion
from server.auth.models.enums import APP_FAMILIES
from server.push.client_versions import parse_app_version

#: How long a worker serves the minimums it read before reading them again.
CACHE_SECONDS = 30.0

RETIRED = "app_version_retired"


@dataclass(frozen=True)
class _Minimums:
    by_channel: dict[str, tuple[int, ...]]
    read_at: float


def channel_of(platform: str, app_version: str) -> str | None:
    """`apple`, `play` or `fdroid`, as `app_min_versions.channel`."""
    family = APP_FAMILIES.get(platform)
    if family == "apple":
        return "apple"
    if family == "android":
        return "fdroid" if app_version.endswith(FDROID_SUFFIX) else "play"
    return None


def below(version: tuple[int, ...], minimum: tuple[int, ...]) -> bool:
    """`4.1` and `4.1.0` are the same version."""
    width = max(len(version), len(minimum))
    return version + (0,) * (width - len(version)) < minimum + (0,) * (width - len(minimum))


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
    session: AsyncSession, state: object, platform: str | None, app_version: str | None
) -> None:
    """410 `app_version_retired` when the device's stored version is below
    its channel's minimum. A device that never sent a version is not
    refused here."""
    version = (app_version or "").strip()
    if not platform or not version:
        return
    channel = channel_of(platform, version)
    parsed = parse_app_version(version)
    if channel is None or parsed is None:
        return
    minimum = (await minimums(session, state)).get(channel)
    if minimum is not None and below(parsed, minimum):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=RETIRED)
