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


@router.get("/recent")
async def recent(pool=Depends(get_pool), limit: int = 30) -> JSONResponse:
    limit = max(1, min(limit, 100))
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT s.request_id, s.title, s.kind, s.target_classes, s.total,
                   s.created_at,
                   EXISTS (
                       SELECT 1 FROM push_jobs j
                       WHERE j.dedupe_key LIKE 'custom:' || s.request_id || ':%'
                         AND j.status = 'pending'
                   ) AS is_queueing
            FROM custom_push_sends s
            ORDER BY s.created_at DESC
            LIMIT $1
            """,
            limit,
        )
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
            }
            for r in rows
        ]
    )


@router.get("/{request_id}")
async def send_state(request: Request, request_id: uuid.UUID) -> JSONResponse:
    return await forward_to_backend(request, "GET", f"/admin/custom-push/{request_id.hex}")
