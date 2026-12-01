"""Recent crashes (docs/portal/MOCK-SPEC.md 2.8): the reports the apps upload,
server-paged with their facets, the tiles of the last 7 days, and one
report's frames. A report names a student only when its device signed into
that account; otherwise it links to the device."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ValidationError

from ..audit import audit
from ..db import get_pool, jsonb
from ..lists import DEFAULT_PER_PAGE, ListQuery, ListSpec, list_page, version_order

router = APIRouter(prefix="/api/crashes")

_ROWS_SQL = """
SELECT c.id::text AS id, c.id AS seq, c.occurred_at AS at, c.received_at, c.platform,
       c.app_version, c.app_build, c.os_version, c.model, c.exception_type, c.top_frame,
       c.source, c.signature, c.frames, c.symbolicated,
       -- The Device page's id: the account's device, or the app's own.
       COALESCE(c.device_id::text, c.client_device_id) AS device_id, c.client_device_id,
       c.user_id::text AS user_id, u.student_id, u.display_name
FROM crash_reports c
LEFT JOIN users u ON u.id = c.user_id
"""

CRASHES = ListSpec(
    base_sql=f"SELECT *, {version_order('app_version')} AS app_version_order FROM ({_ROWS_SQL}) c",
    # The page has no search.
    match_sql="FALSE",
    filters={
        "platform": "platform",
        "app_version": "app_version",
        "exception_type": "exception_type",
        "source": "source",
    },
    sorts={"at": "at", "app_version": "app_version_order", "platform": "platform"},
    default_sort="-at",
    unique="seq",
)

_ROW = (
    "id", "at", "received_at", "platform", "app_version", "app_build", "os_version", "model",
    "exception_type", "top_frame", "source", "device_id", "client_device_id", "user_id",
    "student_id", "display_name",
)

_SUMMARY_SQL = """
SELECT count(*) FILTER (WHERE occurred_at >= now() - interval '7 days') AS last_7d,
       count(DISTINCT client_device_id) FILTER (WHERE occurred_at >= now() - interval '7 days')
           AS devices_7d,
       count(*) FILTER (WHERE occurred_at >= now() - interval '14 days'
                          AND occurred_at < now() - interval '7 days') AS previous_7d,
       COALESCE(min(received_at), now()) AS starts_at
FROM crash_reports
"""

_TOP_SQL = """
SELECT exception_type, top_frame, count(*) AS count
FROM crash_reports
WHERE occurred_at >= now() - interval '7 days'
GROUP BY signature, exception_type, top_frame
ORDER BY count DESC, exception_type, top_frame
LIMIT 5
"""

_SAME_SIGNATURE_SQL = """
SELECT count(*) FROM crash_reports
WHERE signature = $1 AND occurred_at >= now() - interval '30 days'
"""


@router.get("")
async def crashes(
    request: Request,
    pool: Annotated[Any, Depends(get_pool)],
    page: int = 1,
    per_page: int = DEFAULT_PER_PAGE,
    sort: Annotated[str, Query(max_length=32)] = "",
    platform: Annotated[str, Query(max_length=2000)] = "",
    app_version: Annotated[str, Query(max_length=2000)] = "",
    exception_type: Annotated[str, Query(max_length=2000)] = "",
    source: Annotated[str, Query(max_length=2000)] = "",
) -> dict:
    """The filters arrive comma-joined, as the page puts them in its URL."""
    picked = {"platform": platform, "app_version": app_version,
              "exception_type": exception_type, "source": source}
    try:
        query = ListQuery(
            page=page, per_page=per_page, sort=sort,
            filters={key: value.split(",") for key, value in picked.items() if value},
        )
    except ValidationError as error:
        raise HTTPException(422, "Invalid filter") from error
    async with pool.acquire() as conn:
        listed = await list_page(conn, CRASHES, query)
        await audit(conn, request, "user.list", count=len(listed["items"]))
    listed["items"] = [{k: r[k] for k in _ROW} for r in listed["items"]]
    return listed


@router.get("/summary")
async def summary(pool: Annotated[Any, Depends(get_pool)]) -> dict:
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        counts = await conn.fetchrow(_SUMMARY_SQL)
        top = await conn.fetch(_TOP_SQL)
    return {**dict(counts), "top": [dict(r) for r in top]}


@router.get("/{crash_id}")
async def crash(
    crash_id: int, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(f"SELECT * FROM ({_ROWS_SQL}) c WHERE seq = $1", crash_id)
        if row is None:
            raise HTTPException(404, "crash not found")
        same = await conn.fetchval(_SAME_SIGNATURE_SQL, row["signature"])
        await audit(conn, request, "user.list", count=1)
    frames = jsonb(row["frames"])
    return {
        **{k: row[k] for k in _ROW},
        "frames": [
            {"index": i, "image": f["image"], "symbol": _symbol(f), "location": f.get("location")}
            for i, f in enumerate(frames)
        ],
        "symbolicated": row["symbolicated"],
        "same_signature": same,
    }


def _symbol(frame: dict) -> str:
    if frame.get("symbol"):
        return frame["symbol"]
    return f"+ 0x{frame['offset']:x}" if frame.get("offset") is not None else "?"
