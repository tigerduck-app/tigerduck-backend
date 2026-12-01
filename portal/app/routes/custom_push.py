"""Custom push composer — operator one-off notifications.

Counting the audience, holding it and sending to it go to the backend's admin
listener (`server/routes/custom_push.py`), which counts by the push
pipeline's own rule, writes the push jobs and records the send in
admin_audit_log; the portal names the operator in `X-Admin-Actor`. A send
runs only on an audience held a few minutes before, and sending the same
request id again answers the first send, as asking for its state does.
"""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ..db import get_pool
from ..operator_text import Reason
from .moodle.push import forward_to_backend

router = APIRouter(prefix="/api/custom-push")

JsonBody = Annotated[dict, Body()]


class SendRequest(BaseModel):
    """The backend checks the rest; it keeps the reason in admin_audit_log."""

    model_config = ConfigDict(extra="allow")
    reason: Reason


@router.post("/preview")
async def preview(request: Request, body: JsonBody) -> JSONResponse:
    return await forward_to_backend(request, "POST", "/admin/custom-push/preview", body)


@router.post("/audiences")
async def hold_audience(request: Request, body: JsonBody) -> JSONResponse:
    return await forward_to_backend(request, "POST", "/admin/custom-push/audiences", body)


@router.post("")
async def send(request: Request, body: SendRequest) -> JSONResponse:
    return await forward_to_backend(request, "POST", "/admin/custom-push", body.model_dump())


# A send's jobs, one per signed-in device: accepted by Apple or Google when
# sent to at least one token, failed when every token was refused or the job
# gave up; one whose deliveries were all skipped offered nothing
# (server/push/pipeline.py). A record push reaches apps with no account as a
# bulletin, one dispatch each (server/routes/custom_push.py). Counted once
# none is left to run, and only while any is kept.
_RECENT_SQL = """
SELECT s.request_id, s.title, s.kind, s.target_classes, s.total, s.created_at,
       j.queueing + a.running > 0 AS is_queueing,
       CASE WHEN j.running + a.running = 0 AND j.jobs + a.dispatches > 0
            THEN j.accepted + a.accepted END AS accepted,
       CASE WHEN j.running + a.running = 0 AND j.jobs + a.dispatches > 0
            THEN j.failed + a.failed END AS failed
FROM custom_push_sends s
CROSS JOIN LATERAL (
    SELECT count(*) AS jobs,
           count(*) FILTER (WHERE status = 'pending') AS queueing,
           count(*) FILTER (WHERE status IN ('pending', 'processing')) AS running,
           count(*) FILTER (WHERE status IN ('sent', 'partial_failed')) AS accepted,
           count(*) FILTER (
               WHERE status = 'failed' AND last_error IS DISTINCT FROM 'all_tokens_skipped'
           ) AS failed
    FROM push_jobs
    WHERE channel = 'custom' AND split_part(dedupe_key, ':', 2) = s.request_id
) AS j
CROSS JOIN LATERAL (
    SELECT count(*) AS dispatches,
           count(*) FILTER (WHERE d.status = 'pending') AS running,
           count(*) FILTER (WHERE d.status = 'sent') AS accepted,
           count(*) FILTER (WHERE d.status = 'failed') AS failed
    FROM bulletins b
    JOIN bulletin_dispatches d ON d.bulletin_id = b.id
    WHERE b.source = 'custom_push' AND b.external_id = 'custom-' || s.request_id
) AS a
ORDER BY s.created_at DESC
LIMIT $1
"""


@router.get("/recent")
async def recent(pool=Depends(get_pool), limit: int = 30) -> JSONResponse:
    limit = max(1, min(limit, 100))
    async with pool.acquire() as conn:
        rows = await conn.fetch(_RECENT_SQL, limit)
    return JSONResponse(
        content=[
            {
                "id": r["request_id"],
                "kind": r["kind"],
                "title": r["title"],
                "target_classes": r["target_classes"].split(",")
                if r["target_classes"]
                else [],
                "total": int(r["total"] or 0),
                "sent_at": r["created_at"].isoformat() if r["created_at"] else None,
                "is_queueing": r["is_queueing"],
                "accepted": r["accepted"],
                "failed": r["failed"],
            }
            for r in rows
        ]
    )


@router.get("/{request_id}")
async def send_state(request: Request, request_id: uuid.UUID) -> JSONResponse:
    return await forward_to_backend(request, "GET", f"/admin/custom-push/{request_id.hex}")
