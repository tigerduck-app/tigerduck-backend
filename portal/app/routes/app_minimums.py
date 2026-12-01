"""Minimum app versions per channel (docs/portal/MOCK-SPEC.md 2.2): what each
minimum would cut off, whether stored versions are current enough to set
one, and setting it. The backend's gate reads `app_min_versions`
(server/auth/app_minimums.py)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..audit import audit
from ..db import get_pool
from ..operator_text import Reason
from .app_versions import version_key
from .users import ACCOUNT_DEVICES, ANDROID_PLATFORMS, APPLE_PLATFORMS

router = APIRouter(prefix="/api/app-versions/minimums")

FDROID_SUFFIX = "-fdroid"
# Sam's rule (docs/portal/PORTAL-REQUIREMENTS.md Q59): a minimum needs this
# share of the channel's devices active in 7 days to have registered their
# version in those 7 days, unless it is at or above `safe_from`.
THRESHOLD = 0.95
ACTIVE = timedelta(days=30)
NEWEST = timedelta(days=14)
REFRESH = timedelta(days=7)
_PLAIN = re.compile(r"\d{1,6}(\.\d{1,6}){0,3}", re.ASCII)


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    platforms: tuple[str, ...]
    # The first release that registers again after an update; None when
    # every release does.
    safe_from: str | None


_APPLE = tuple(p.strip("'") for p in APPLE_PLATFORMS.strip("()").split(", "))
_ANDROID = tuple(p.strip("'") for p in ANDROID_PLATFORMS.strip("()").split(", "))
CHANNELS = (
    Channel("apple", "Apple", _APPLE, None),
    Channel("play", "Android Play", _ANDROID, "4.2.0"),
    Channel("fdroid", "Android F-Droid", _ANDROID, "4.2.0"),
)


def numbers(version: str) -> tuple[int, ...] | None:
    """The leading dotted numbers, padded to four, as the gate compares
    (`version_below`, server/push/client_versions.py); None for a version
    the gate cannot read, which it never refuses."""
    match = re.match(r"\d+(?:\.\d+)*", version.strip())
    if match is None:
        return None
    parts = tuple(int(p) for p in match.group(0).split("."))
    return parts + (0,) * (4 - len(parts))


def channel_of(platform: str, version: str) -> str | None:
    """As `app_channel()` in server/auth/activity.py, by the gate's names."""
    if platform in _APPLE:
        return "apple"
    if platform in _ANDROID:
        return "fdroid" if version.endswith(FDROID_SUFFIX) else "play"
    return None


_DEVICES_SQL = f"""
SELECT ud.platform, btrim(ud.app_version) AS version, ud.version_registered_at,
       COALESCE(ud.last_seen_at, ud.created_at) AS seen
{ACCOUNT_DEVICES}
WHERE ud.deleted_at IS NULL AND NULLIF(btrim(ud.app_version), '') IS NOT NULL
  AND COALESCE(ud.last_seen_at, ud.created_at) > $1
"""

_SET_SQL = "SELECT channel, min_version, updated_at, updated_by FROM app_min_versions"

_MISSING_SQL = """
SELECT endpoint, sum(missing + blank) AS missing FROM version_reporting_days
WHERE day > (now() AT TIME ZONE 'Asia/Taipei')::date - 7
GROUP BY endpoint
"""


def _state(channel: Channel, devices: list, saved: Any, now: datetime) -> dict:
    own = [
        (d["version"].removesuffix(FDROID_SUFFIX), d)
        for d in devices
        if channel_of(d["platform"], d["version"]) == channel.id
        and numbers(d["version"]) is not None
    ]
    recent = [v for v, d in own if d["seen"] > now - NEWEST]
    newest = max(recent, key=version_key) if recent else ""
    seen_7d = [d for _, d in own if d["seen"] > now - REFRESH]
    shown = sorted(
        {v for v, _ in own if newest and version_key(v) <= version_key(newest)},
        key=version_key,
        reverse=True,
    )
    return {
        "id": channel.id,
        "name": channel.name,
        "platforms": list(channel.platforms),
        "minimum": saved and saved["min_version"],
        "set_at": saved and saved["updated_at"],
        "set_by": saved and saved["updated_by"],
        "newest_14d": newest,
        "active_30d": len(own),
        "options": [
            {"version": v, "blocked": sum(numbers(o) < numbers(v) for o, _ in own)}
            for v in shown
        ],
        "refresh": {
            "active_7d": len(seen_7d),
            "refreshed_7d": sum(
                1
                for d in seen_7d
                if d["version_registered_at"] and d["version_registered_at"] > now - REFRESH
            ),
            "threshold": THRESHOLD,
            "safe_from": channel.safe_from,
        },
    }


async def _channels(conn, now: datetime) -> list[dict]:
    devices = await conn.fetch(_DEVICES_SQL, now - ACTIVE)
    saved = {r["channel"]: r for r in await conn.fetch(_SET_SQL)}
    return [_state(c, devices, saved.get(c.id), now) for c in CHANNELS]


def allowed(state: dict, minimum: str) -> bool:
    """As `allowed` in portal/web/src/pages/analytics/minimum.ts."""
    refresh = state["refresh"]
    ready = bool(refresh["active_7d"]) and (
        refresh["refreshed_7d"] / refresh["active_7d"] >= refresh["threshold"]
    )
    safe = refresh["safe_from"]
    return ready or (safe is not None and numbers(minimum) >= numbers(safe))


@router.get("")
async def minimums(pool: Annotated[Any, Depends(get_pool)]) -> dict:
    async with pool.acquire() as conn:
        channels = await _channels(conn, datetime.now(UTC))
        missing = {r["endpoint"]: int(r["missing"]) for r in await conn.fetch(_MISSING_SQL)}
    return {
        "channels": channels,
        "missing_version": {
            "sign_in": missing.pop("auth/login", 0),
            "register": missing.pop("devices/register", 0),
            "other": sum(missing.values()),
        },
    }


class MinimumPut(BaseModel):
    minimum: str | None
    reason: Reason


@router.put("/{channel_id}")
async def set_minimum(
    channel_id: str,
    body: MinimumPut,
    request: Request,
    pool: Annotated[Any, Depends(get_pool)],
) -> dict:
    if channel_id not in {c.id for c in CHANNELS}:
        raise HTTPException(404, "channel not found")
    minimum = body.minimum.strip() if body.minimum is not None else None
    if minimum is not None and not _PLAIN.fullmatch(minimum):
        raise HTTPException(422, "minimum must be a version such as 4.1.0")
    async with pool.acquire() as conn, conn.transaction():
        # One change at a time per channel, so each checks the counts the last left.
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"app_min|{channel_id}"
        )
        now = datetime.now(UTC)
        state = next(c for c in await _channels(conn, now) if c["id"] == channel_id)
        if minimum is not None:
            newest = state["newest_14d"]
            if not allowed(state, minimum):
                raise HTTPException(409, "Stored versions are not refreshed yet.")
            if not newest or numbers(minimum) > numbers(newest):
                raise HTTPException(
                    409, f"Above {newest or 'every version'}, the newest version seen in 14 days."
                )
        actor = request.state.actor
        await conn.execute(
            "INSERT INTO app_min_versions (channel, min_version, updated_by)"
            " VALUES ($1, $2, $3) ON CONFLICT (channel) DO UPDATE"
            " SET min_version = $2, updated_at = now(), updated_by = $3",
            channel_id,
            minimum,
            actor,
        )
        await conn.execute(
            "INSERT INTO min_version_history (channel, min_version, reason, by)"
            " VALUES ($1, $2, $3, $4)",
            channel_id,
            minimum,
            body.reason,
            actor,
        )
        await audit(
            conn, request, "app_version.minimum", channel=channel_id, minimum=minimum,
            reason=body.reason,
        )
        saved = await conn.fetchrow(_SET_SQL + " WHERE channel = $1", channel_id)
        channel = next(c for c in CHANNELS if c.id == channel_id)
        devices = await conn.fetch(_DEVICES_SQL, now - ACTIVE)
    return _state(channel, devices, saved, now)
