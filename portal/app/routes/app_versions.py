"""App versions: signed-in devices by the app version stored for each, one
version's split, and the active devices per Taipei day by minor release
(docs/portal/MOCK-SPEC.md 2.2).
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path

from ..db import get_pool
from .users import (
    ACCOUNT_DEVICES,
    ANDROID_PLATFORMS,
    APPLE_PLATFORMS,
    CLASS_REMINDERS_ON,
    DEVICE_FEATURE_COUNTS,
    NOTIFICATION_DOC,
)

router = APIRouter(prefix="/api/analytics/app-versions")

Family = Literal["apple", "android"]
FAMILIES: tuple[Family, ...] = ("apple", "android")
DAILY_RANGES = (7, 30, 90)

# As APP_FAMILIES in server/auth/models/enums.py.
FAMILY_SQL = (
    f"CASE WHEN ud.platform IN {ANDROID_PLATFORMS} THEN 'android'"
    f" WHEN ud.platform IN {APPLE_PLATFORMS} THEN 'apple' END"
)
VERSION_SQL = "NULLIF(btrim(ud.app_version), '')"
_BUILD = "NULLIF(btrim(ud.app_build), '')"

_VERSIONS_SQL = f"""
SELECT {FAMILY_SQL} AS family, {VERSION_SQL} AS version, {_BUILD} AS build, ud.platform,
       count(*) AS devices
{ACCOUNT_DEVICES}
WHERE ud.deleted_at IS NULL AND {FAMILY_SQL} IS NOT NULL
GROUP BY 1, 2, 3, 4
"""

_DETAIL_ROWS_SQL = f"""
SELECT ud.platform, {_BUILD} AS build, NULLIF(btrim(ud.os_version), '') AS os_version,
       NULLIF(btrim(ud.device_model), '') AS model,
       COALESCE(ud.last_seen_at, ud.created_at) AS last_seen_at
{ACCOUNT_DEVICES}
WHERE ud.deleted_at IS NULL AND {FAMILY_SQL} = $1 AND {VERSION_SQL} = $2
"""

# The dialog shows every share out of the version's devices, so class
# reminders count the devices of users who have them on.
_DETAIL_FEATURES_SQL = f"""
SELECT count(*) FILTER (WHERE {CLASS_REMINDERS_ON}) AS class_reminders, {DEVICE_FEATURE_COUNTS}
{ACCOUNT_DEVICES}
{NOTIFICATION_DOC}
WHERE ud.deleted_at IS NULL AND {FAMILY_SQL} = $1 AND {VERSION_SQL} = $2
"""

_FAMILY_DEVICES_SQL = f"""
SELECT count(*) {ACCOUNT_DEVICES} WHERE ud.deleted_at IS NULL AND {FAMILY_SQL} = $1
"""

# device_active_days keeps each device's day with the version and channel it
# had (server/auth/activity.py); a day from before versions were kept has none.
_DAILY_FAMILY = "CASE WHEN d.channel = 'apple' THEN 'apple' WHEN d.channel LIKE 'android%' THEN 'android' END"
_DAILY_SQL = f"""
SELECT d.day, COALESCE(substring(d.app_version FROM '^[0-9]+(?:\\.[0-9]+)?'), d.app_version) AS minor,
       count(*) AS devices
FROM device_active_days d
WHERE d.app_version IS NOT NULL AND {_DAILY_FAMILY} = $1 AND d.day > $2
GROUP BY 1, 2
ORDER BY 1
"""
_SINCE_SQL = f"""
SELECT min(d.day) FROM device_active_days d
WHERE d.app_version IS NOT NULL AND {_DAILY_FAMILY} = $1
"""

_TAIPEI_TODAY = "SELECT (now() AT TIME ZONE 'Asia/Taipei')::date"


def version_key(version: str) -> tuple:
    """Orders as `compareVersions` in portal/web/src/lib/version.ts: by each
    number, a missing or non-numeric part as 0, then by the text, so
    "4.1.0-fdroid" follows "4.1.0"."""
    parts = re.split(r"[.-]", version)
    # Only ASCII digits: a stored version is whatever the app sent.
    return tuple(int(p) if p.isascii() and p.isdigit() else 0 for p in parts), version


def minor_of(version: str) -> str:
    """ "4.1.0-fdroid" -> "4.1", as `minorOf` in portal/web/src/lib/version.ts."""
    match = re.match(r"\d+(\.\d+)?", version, re.ASCII)
    return match.group(0) if match else version


def _counted(counter: Counter, name: str) -> list[dict]:
    return [{name: key, "devices": n} for key, n in counter.most_common()]


def _family_tree(rows: list) -> dict[str, dict]:
    """families -> minors -> versions -> builds and platforms, newest first."""
    out = {}
    for family in FAMILIES:
        own = [r for r in rows if r["family"] == family]
        reported = [r for r in own if r["version"]]
        minors = {}
        for r in reported:
            minors.setdefault(minor_of(r["version"]), []).append(r)
        out[family] = {
            "family": family,
            "devices": sum(r["devices"] for r in own),
            "minors": [
                {
                    "minor": minor,
                    "devices": sum(r["devices"] for r in minor_rows),
                    "versions": _versions(minor_rows),
                }
                for minor, minor_rows in sorted(
                    minors.items(), key=lambda kv: version_key(kv[0]), reverse=True
                )
            ],
            "not_reported": sum(r["devices"] for r in own if not r["version"]),
        }
    return out


def _versions(rows: list) -> list[dict]:
    by_version: dict[str, list] = {}
    for r in rows:
        by_version.setdefault(r["version"], []).append(r)
    out = []
    for version in sorted(by_version, key=version_key, reverse=True):
        builds, platforms = Counter(), Counter()
        for r in by_version[version]:
            builds[r["build"]] += r["devices"]
            platforms[r["platform"]] += r["devices"]
        out.append(
            {
                "version": version,
                "devices": sum(builds.values()),
                "builds": _counted(builds, "build"),
                "platforms": _counted(platforms, "platform"),
            }
        )
    return out


@router.get("")
async def app_versions(pool: Annotated[Any, Depends(get_pool)]) -> dict:
    async with pool.acquire() as conn:
        rows = await conn.fetch(_VERSIONS_SQL)
    tree = _family_tree(rows)
    return {"as_of": datetime.now(UTC), "families": [tree[f] for f in FAMILIES]}


@router.get("/daily")
async def daily(
    pool: Annotated[Any, Depends(get_pool)], family: Family, days: int = 30
) -> dict:
    if days not in DAILY_RANGES:
        raise HTTPException(422, "days must be 7, 30 or 90")
    async with pool.acquire() as conn:
        today = await conn.fetchval(_TAIPEI_TODAY)
        rows = await conn.fetch(_DAILY_SQL, family, today - timedelta(days=days))
        since = await conn.fetchval(_SINCE_SQL, family)
    by_day: dict = {}
    for r in rows:
        by_day.setdefault(r["day"], {})[r["minor"]] = r["devices"]
    # Every day of the range since the record began names every minor of the
    # range, as the chart takes its series from the first day and draws each
    # day it is given.
    minors = sorted({r["minor"] for r in rows}, key=version_key, reverse=True)
    first = max(today - timedelta(days=days - 1), since or today)
    return {
        "family": family,
        "since": since or today,
        "days": [
            {"day": day, "minors": {m: by_day.get(day, {}).get(m, 0) for m in minors}}
            for day in (first + timedelta(days=n) for n in range((today - first).days + 1))
        ]
        if since
        else [],
    }


@router.get("/{family}/{version}")
async def version_detail(
    pool: Annotated[Any, Depends(get_pool)],
    family: Family,
    version: Annotated[str, Path(max_length=32)],
) -> dict:
    async with pool.acquire() as conn:
        rows = await conn.fetch(_DETAIL_ROWS_SQL, family, version)
        if not rows:
            raise HTTPException(404, "No signed-in device has this version")
        features = await conn.fetchrow(_DETAIL_FEATURES_SQL, family, version)
        family_devices = await conn.fetchval(_FAMILY_DEVICES_SQL, family)
    now = datetime.now(UTC)
    ages = [now - r["last_seen_at"] for r in rows]
    return {
        "family": family,
        "version": version,
        "devices": len(rows),
        "family_devices": family_devices,
        "platforms": _counted(Counter(r["platform"] for r in rows), "platform"),
        "builds": _counted(Counter(r["build"] for r in rows), "build"),
        "os_versions": [
            {"platform": platform, "os_version": os_version, "devices": n}
            for (platform, os_version), n in Counter(
                (r["platform"], r["os_version"]) for r in rows
            ).most_common()
        ],
        "models": _counted(Counter(r["model"] for r in rows), "model"),
        "features": dict(features),
        "last_seen": {
            "day": sum(age < timedelta(days=1) for age in ages),
            "week": sum(timedelta(days=1) <= age < timedelta(days=7) for age in ages),
            "month": sum(timedelta(days=7) <= age < timedelta(days=30) for age in ages),
            "older": sum(age >= timedelta(days=30) for age in ages),
        },
    }
