"""The daily trends on the Push and Sync pages (`GET /api/analytics/trends/
{metric}?days=`, docs/portal/MOCK-SPEC.md 2.3): what the backend counts each
night into `daily_trends` (server/trends.py), the last `days` finished
Taipei days. Counts only, so no audit row."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from ..db import get_pool

router = APIRouter(prefix="/api/analytics/trends")

TAIPEI = ZoneInfo("Asia/Taipei")
SERIES = {
    "push": [("accepted", "Accepted"), ("failed", "Failed"), ("skipped", "Skipped by a rule"), ("cancelled", "Cancelled")],
    "sync": [("ok", "Succeeded"), ("failed", "Failed"), ("sign_in", "Needed sign-in")],
    "school": [("moodle", "Moodle"), ("courses", "Course system"), ("bulletins", "Bulletins")],
}
# Percentages: a day without requests has no value rather than 0.
PERCENT = {"school"}
DAYS = (7, 30, 90, 365)


@router.get("/{metric}")
async def trend(
    metric: Literal["push", "sync", "school"],
    days: int = 30,
    pool=Depends(get_pool),
) -> dict:
    # A query string's number is text, which a Literal of ints refuses.
    if days not in DAYS:
        raise HTTPException(422, f"days is one of {', '.join(map(str, DAYS))}")
    yesterday = datetime.now(UTC).astimezone(TAIPEI).date() - timedelta(days=1)
    series = [{"key": key, "label": label} for key, label in SERIES[metric]]
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT to_regclass('daily_trends') IS NOT NULL"):
            return {"since": None, "series": series, "days": []}
        # The day the nightly count reached, so a day not yet counted is not shown as 0.
        counted = await conn.fetchval(
            "SELECT max(day) FROM daily_trends WHERE metric = 'counted' AND key = $1", metric
        )
        if counted is None:
            return {"since": None, "series": series, "days": []}
        last = min(yesterday, counted)
        since = await conn.fetchval("SELECT min(day) FROM daily_trends WHERE metric = $1", metric)
        first = max(since, last - timedelta(days=days - 1)) if since else last
        rows = await conn.fetch(
            "SELECT day, key, value FROM daily_trends WHERE metric = $1 AND day BETWEEN $2 AND $3",
            metric, first, last,
        )
    keys = [key for key, _ in SERIES[metric]]
    values: dict = {}
    for r in rows:
        values.setdefault(r["day"], {})[r["key"]] = r["value"]
    shown = [first + timedelta(days=i) for i in range((last - first).days + 1)] if since else []
    return {
        "since": since,
        "series": series,
        "days": [
            {
                "day": day,
                "values": {k: v for k, v in values.get(day, {}).items() if k in keys}
                if metric in PERCENT
                else {k: int(values.get(day, {}).get(k, 0)) for k in keys},
            }
            for day in shown
        ],
    }
