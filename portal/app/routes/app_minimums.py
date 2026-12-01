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
from .users import ACCOUNT_DEVICES, ANDROID_PLATFORMS, APPLE_PLATFORMS

router = APIRouter(prefix="/api/app-versions/minimums")

FDROID_SUFFIX = "-fdroid"
# Sam's rule (docs/portal/PORTAL-REQUIREMENTS.md Q59): a minimum needs this
# share of the channel's devices active in 7 days to have registered their
# version in those 7 days, unless it is at or above `safe_from`.
THRESHOLD = 0.95
# Taipei days, as device_active_days keeps them.
ACTIVE_DAYS, NEWEST_DAYS, REFRESH_DAYS = 30, 14, 7
REFRESH = timedelta(days=REFRESH_DAYS)
_PLAIN = re.compile(r"\d{1,6}(\.\d{1,6}){0,3}", re.ASCII)


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    platforms: tuple[str, ...]
    # The first release that registers again after an update; None when
    # every release does.
    safe_from: str | None
    # Whether the app takes a 410 as final only for a request sent after its
    # own version registered (MOCK-SPEC.md 2.2); until it does, a minimum
    # would hold an updated app on the update screen.
    takes_minimum: bool


_APPLE = tuple(p.strip("'") for p in APPLE_PLATFORMS.strip("()").split(", "))
_ANDROID = tuple(p.strip("'") for p in ANDROID_PLATFORMS.strip("()").split(", "))
CHANNELS = (
    Channel("apple", "Apple", _APPLE, None, takes_minimum=False),
    Channel("play", "Android Play", _ANDROID, "4.2.0", takes_minimum=True),
    Channel("fdroid", "Android F-Droid", _ANDROID, "4.2.0", takes_minimum=True),
)


def plain(version: str | None) -> str | None:
    """The version as the gate reads it (`parse_app_version`,
    server/push/client_versions.py): its leading dotted numbers, "4.1.9" for
    "4.1.9+123"; None for one it cannot read, which it never refuses."""
    match = re.match(r"\d+(?:\.\d+)*", (version or "").strip())
    return ".".join(str(int(p)) for p in match.group(0).split(".")) if match else None


def numbers(version: str) -> tuple[int, ...]:
    """A plain version padded to four, as `version_below` compares."""
    parts = tuple(int(p) for p in version.split("."))
    return parts + (0,) * (4 - len(parts))


def channel_of(platform: str, version: str) -> str | None:
    """As `app_channel()` in server/auth/activity.py, by the gate's names."""
    if platform in _APPLE:
        return "apple"
    if platform in _ANDROID and version:
        return "fdroid" if version.endswith(FDROID_SUFFIX) else "play"
    return None


# Active as the App versions chart counts it: a sign-in, refresh or sync on
# a Taipei day (device_active_days). `days_ago` is the last such day's age.
_DEVICES_SQL = f"""
SELECT ud.platform, COALESCE(btrim(ud.app_version), '') AS version, ud.version_registered_at,
       (now() AT TIME ZONE 'Asia/Taipei')::date - max(d.day) AS days_ago
{ACCOUNT_DEVICES}
JOIN device_active_days d ON d.device_id = ud.id
WHERE ud.deleted_at IS NULL AND d.day > (now() AT TIME ZONE 'Asia/Taipei')::date - $1::int
GROUP BY ud.id
"""

_SET_SQL = "SELECT channel, min_version, updated_at, updated_by FROM app_min_versions"

_MISSING_SQL = """
SELECT endpoint, sum(missing + blank) AS missing FROM version_reporting_days
WHERE day > (now() AT TIME ZONE 'Asia/Taipei')::date - 7
GROUP BY endpoint
"""


def _state(channel: Channel, devices: list, saved: Any, now: datetime) -> dict:
    mine = [d for d in devices if channel_of(d["platform"], d["version"]) == channel.id]
    own = [(v, d) for d in mine if (v := plain(d["version"])) is not None]
    recent = [v for v, d in own if d["days_ago"] < NEWEST_DAYS]
    newest = max(recent, key=numbers) if recent else ""
    # A device whose stored version the gate cannot read is not refreshed.
    seen_7d = [d for d in mine if d["days_ago"] < REFRESH_DAYS]
    shown = sorted(
        {v for v, _ in own if newest and numbers(v) <= numbers(newest)}, key=numbers, reverse=True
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
                if d["version_registered_at"]
                and d["version_registered_at"] > now - REFRESH
                and plain(d["version"]) is not None
            ),
            "threshold": THRESHOLD,
            "safe_from": channel.safe_from,
        },
        "takes_minimum": channel.takes_minimum,
    }


async def _channels(conn, now: datetime) -> list[dict]:
    devices = await conn.fetch(_DEVICES_SQL, ACTIVE_DAYS)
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
    # The minimum the page showed, so a save from a stale page cannot undo
    # another operator's change.
    was: str | None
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
        if state["minimum"] != body.was:
            raise HTTPException(409, "The minimum changed since the page loaded.")
        channel = next(c for c in CHANNELS if c.id == channel_id)
        if minimum is not None and not channel.takes_minimum:
            raise HTTPException(409, f"The {channel.name} app does not take a minimum yet.")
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
        devices = await conn.fetch(_DEVICES_SQL, ACTIVE_DAYS)
    return _state(channel, devices, saved, now)
