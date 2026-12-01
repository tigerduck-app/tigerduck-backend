"""Logs over Loki (docs/portal/MOCK-SPEC.md 2.9): a range within Loki's
year, level and service filters, a text filter and a student or device,
matched on the ids lines already carry. The student or device text comes in
the POST body and is never stored; a student search is audited by account."""
from __future__ import annotations

import asyncio
import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from ..audit import audit
from ..db import get_pool
from ..logs import Subject, counts, facets, lines, loki, pipeline, to_ns, with_levels
from ..student_ids import student_id_key

router = APIRouter(prefix="/api/logs")

LIMIT = 1000
# retention_period, and max_query_length past it, in monitoring/loki/loki.yml.
RETENTION = timedelta(days=365, hours=1)
LIVE_STEP = timedelta(milliseconds=1)

_STUDENT_SQL = """
SELECT id::text FROM users WHERE student_id = $1
UNION ALL
SELECT id::text FROM users
WHERE display_name = $2 AND NOT EXISTS (SELECT 1 FROM users WHERE student_id = $1)
"""
_DEVICES_OF_SQL = "SELECT id::text, client_device_id FROM user_devices WHERE user_id = ANY($1::uuid[])"
_DEVICE_SQL = (
    "SELECT id::text, client_device_id FROM user_devices WHERE id = $1 OR client_device_id = $2"
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


class SubjectText(BaseModel):
    kind: Literal["student", "device"]
    text: Text


class LogQuery(BaseModel):
    from_: AwareDatetime = Field(alias="from")
    to: AwareDatetime
    levels: list[Literal["error", "warning", "info", "debug"]] = []
    # Compose service names (monitoring/alloy/config.alloy).
    services: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]] = []
    contains: Text = ""
    subject: SubjectText | None = None
    limit: int = Field(LIMIT, ge=1, le=LIMIT)
    # Live mode: only lines after this one, the newest shown.
    after: AwareDatetime | None = None


async def _resolve(conn, subject: SubjectText) -> Subject | None:
    if subject.kind == "device":
        try:
            internal = uuid.UUID(subject.text)
        except ValueError:
            internal = None
        rows = await conn.fetch(_DEVICE_SQL, internal, subject.text)
        users: list[str] = []
    else:
        users = [
            r["id"]
            for r in await conn.fetch(_STUDENT_SQL, student_id_key(subject.text), subject.text)
        ]
        rows = await conn.fetch(_DEVICES_OF_SQL, users) if users else []
    if not users and not rows:
        return None
    devices = dict.fromkeys(i for r in rows for i in (r["id"], r["client_device_id"]) if i)
    return Subject(tuple(users), tuple(devices))


@router.post("/query")
async def query_logs(
    body: LogQuery, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    if body.from_ >= body.to:
        raise HTTPException(422, "from must be before to")
    if datetime.now(UTC) - body.from_ > RETENTION:
        raise HTTPException(422, "Loki keeps one year of logs")
    asked = body.subject if body.subject and body.subject.text else None
    found = None
    if asked:
        async with pool.acquire() as conn:
            found = await _resolve(conn, asked)
    shown = asked and {"kind": asked.kind, "found": found is not None}
    start = max(body.from_, body.after + LIVE_STEP) if body.after else body.from_
    if (asked and found is None) or start >= body.to:
        return {"lines": [], "truncated": False, "subject": shown, "facets": {"level": [], "service": []}}

    query = pipeline(body.services, body.contains, found)
    window = {"start": to_ns(start), "end": to_ns(body.to)}
    streams = loki("query_range", {
        "query": with_levels(query, body.levels),
        **window,
        "limit": body.limit + 1,
        "direction": "backward",
    })
    if body.after:
        # Live polls show only the new lines.
        series: Any = asyncio.sleep(0, [])
    else:
        # Every service, so the menu shows the ones not chosen too.
        everywhere = pipeline([], body.contains, found)
        seconds = math.ceil((body.to - start).total_seconds())
        series = loki("query", {"query": counts(everywhere, seconds), "time": to_ns(body.to)})
    streams, series = await asyncio.gather(streams, series)

    if asked and asked.kind == "student" and found:
        async with pool.acquire() as conn:
            for user_id in found.user_ids:
                await audit(conn, request, "logs.search_by_student", user_id=user_id)
    shown_lines, truncated = lines(streams, body.limit)
    return {
        "lines": shown_lines,
        "truncated": truncated,
        "subject": shown,
        "facets": facets(series, body.levels, body.services),
    }
