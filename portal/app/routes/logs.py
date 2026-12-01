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
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, StringConstraints

from ..audit import audit
from ..db import get_pool
from ..logs import (
    Subject,
    counts,
    facets,
    level_of,
    lines,
    loki,
    pipeline,
    to_ns,
    with_levels,
)
from ..operator_text import operator_text
from ..student_ids import student_id_key

router = APIRouter(prefix="/api/logs")

LIMIT = 1000
# retention_period, and max_query_length past it, in monitoring/loki/loki.yml.
RETENTION = timedelta(days=365, hours=1)
# Alloy ships each container's lines in batches, so a live poll looks back
# this far for a line that reached Loki after a newer one; the page drops the
# lines it shows already.
LIVE_OVERLAP = timedelta(seconds=30)

_STUDENT_SQL = """
SELECT id::text FROM users WHERE student_id = $1
UNION ALL
SELECT id::text FROM users
WHERE display_name = $2 AND NOT EXISTS (SELECT 1 FROM users WHERE student_id = $1)
"""
# Internal ids only: a phone that changes accounts keeps its client id, and
# its earlier owner's lines carry it.
_DEVICES_OF_SQL = "SELECT id::text FROM user_devices WHERE user_id = ANY($1::uuid[])"
# Either id of a signed-in device, or an anonymous one's (device_registrations).
_DEVICE_SQL = """
SELECT id::text, client_device_id FROM user_devices WHERE id = $1 OR client_device_id = $2
UNION ALL
SELECT device_id, NULL FROM device_registrations WHERE device_id = $2
"""

TEXT_MAX = 200


def _text(value: str) -> str:
    return operator_text(value, name="search text", max_len=TEXT_MAX, one_line=True)


Text = Annotated[str, AfterValidator(_text)]


class SubjectText(BaseModel):
    kind: Literal["student", "device"]
    text: Text


class LogQuery(BaseModel):
    from_: AwareDatetime = Field(alias="from")
    to: AwareDatetime
    levels: list[Literal["error", "warning", "info", "debug"]] = Field([], max_length=4)
    # Compose service names (monitoring/alloy/config.alloy).
    services: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]] = Field(
        [], max_length=20
    )
    contains: Text = ""
    subject: SubjectText | None = None
    limit: int = Field(LIMIT, ge=1, le=LIMIT)
    # Live mode: the newest line shown; the answer starts LIVE_OVERLAP before it.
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
    devices = dict.fromkeys(i for r in rows for i in r.values() if i)
    return Subject(tuple(users), tuple(devices))


@router.post("/query")
async def query_logs(
    body: LogQuery, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    now = datetime.now(UTC)
    to = min(body.to, now)
    if body.from_ >= to:
        raise HTTPException(422, "from must be before to")
    if now - body.from_ > RETENTION:
        raise HTTPException(422, "Loki keeps one year of logs")
    asked = body.subject if body.subject and body.subject.text else None
    found = None
    if asked:
        async with pool.acquire() as conn:
            found = await _resolve(conn, asked)
            # Finding the student is the read: audited whatever Loki answers.
            if asked.kind == "student" and found:
                for user_id in found.user_ids:
                    await audit(conn, request, "logs.search_by_student", user_id=user_id)
    shown = asked and {"kind": asked.kind, "found": found is not None}
    start = (
        max(body.from_ + LIVE_OVERLAP, body.after) - LIVE_OVERLAP if body.after else body.from_
    )
    if (asked and found is None) or start >= to:
        return {"lines": [], "truncated": False, "subject": shown, "facets": {"level": [], "service": []}}

    query = pipeline(body.services, body.contains, found)
    window = {"start": to_ns(start), "end": to_ns(to)}
    streams = loki("query_range", {
        "query": with_levels(query, body.levels),
        **window,
        "limit": body.limit + 1,
        "direction": "backward",
    })
    if body.after:
        # A live poll keeps the counts the search showed.
        series: Any = asyncio.sleep(0, [])
    else:
        # Every service, so the menu shows the ones not chosen too.
        everywhere = pipeline([], body.contains, found)
        seconds = math.ceil((to - start).total_seconds())
        series = loki("query", {"query": counts(everywhere, seconds), "time": to_ns(to)})
    streams, series = await asyncio.gather(streams, series, return_exceptions=True)
    if isinstance(streams, BaseException):
        raise streams
    if isinstance(series, BaseException):
        if not isinstance(series, HTTPException):
            raise series
        # A count over a long range can outrun the timeout; the lines still show.
        series = None

    shown_lines, truncated = lines(streams, body.limit)
    counted = (
        [(line["service"], line["level"], 1) for line in shown_lines]
        if series is None
        else [
            (s["metric"].get("service", ""), level_of(s["metric"].get("detected_level")),
             int(float(s["value"][1])))
            for s in series
        ]
    )
    return {
        "lines": shown_lines,
        "truncated": truncated,
        "subject": shown,
        "facets": facets(counted, body.levels, body.services),
    }
