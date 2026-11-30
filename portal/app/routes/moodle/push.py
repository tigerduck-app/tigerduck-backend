"""Manual push-pipeline controls: force a tick, clear the queue, or
trigger a client sync."""

from __future__ import annotations
import time
from typing import Annotated
import httpx
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from ...audit import audit
from ...db import get_pool
from ...operator_text import Reason
from ...student_ids import student_id_key
from ..course_changes import BIGINT_MAX
from ._shared import logger

router = APIRouter(prefix="/api/moodle")

# The backend's admin listener, on the internal network only the portal
# shares with it (docker-compose.yml); the API port does not serve `/push-tick`.
BACKEND_ADMIN_URL = "http://tigerduck-internal-admin:9001"


def _internal_headers(request: Request | None) -> dict[str, str]:
    """Auth header for the backend's admin endpoints.

    `/push-tick` is also behind `require_shared_secret`, which reads
    `X-Push-Token`. Omitted when no secret is configured so a dev stack —
    where the dependency short-circuits on an empty secret — keeps working
    without one.
    """
    # `force_sync_trigger` declares `request: Request = None`; FastAPI always
    # injects it, but the annotation permits None so this stays total.
    if request is None:
        return {}
    settings = getattr(request.app.state, "settings", None)
    token = getattr(settings, "api_shared_secret", "") if settings else ""
    return {"X-Push-Token": token} if token else {}


async def forward_to_backend(
    request: Request, method: str, path: str, json=None, timeout: float = 30
) -> JSONResponse:
    """Sends an operator's action to the backend's admin listener, naming the
    operator, which the backend records in admin_audit_log, and answers what
    it answered."""
    headers = {**_internal_headers(request), "X-Admin-Actor": request.state.actor}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.request(
                method, f"{BACKEND_ADMIN_URL}{path}", headers=headers, json=json
            )
    except httpx.HTTPError as exc:
        logger.exception("admin call %s %s to the backend failed", method, path)
        return JSONResponse({"detail": f"backend unreachable: {type(exc).__name__}"}, 502)
    try:
        payload = resp.json()
    except ValueError:
        payload = {"detail": f"HTTP {resp.status_code}: {resp.text[:300]}"}
    # A validation error's detail is a list; the SPA shows a string.
    if isinstance(payload, dict) and isinstance(payload.get("detail"), list):
        payload["detail"] = "; ".join(str(e.get("msg", e)) for e in payload["detail"])
    return JSONResponse(payload, status_code=resp.status_code)


async def run_pipeline_now(request: Request | None, *, what: str) -> None:
    """Run a push tick now, for a job the caller has just written.

    Logged rather than swallowed: the job row is already written, so a
    refused tick means the push sits queued until the next scheduled run —
    which looks to an operator like the send silently did nothing. `what`
    names the send in that log line.
    """
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            tick = await client.post(
                f"{BACKEND_ADMIN_URL}/push-tick",
                headers=_internal_headers(request),
            )
        if tick.status_code >= 400:
            logger.warning(
                "%s follow-up tick refused: HTTP %s %s",
                what,
                tick.status_code,
                tick.text[:200],
            )
    except Exception:
        logger.exception("%s follow-up tick failed", what)


@router.post("/push-tick")
async def force_push_tick(request: Request) -> JSONResponse:
    """Run a push tick now. The backend records it under the operator in
    admin_audit_log before it starts, and its result when it ends."""
    return await forward_to_backend(request, "POST", "/push-tick")


class ClearRequest(BaseModel):
    # Data inspection lists at most 300 queued pushes (inspection.py).
    job_ids: list[Annotated[int, Field(ge=1, le=BIGINT_MAX)]] = Field(
        min_length=1, max_length=300
    )
    reason: Reason


@router.post("/push-clear")
async def clear_push_queue(
    request: Request,
    body: ClearRequest,
    student_id: str = Query(..., min_length=1),
    pool=Depends(get_pool),
) -> JSONResponse:
    """Cancel the listed pushes of a user still to go out. A push a tick holds
    is reported, not waited for: `_claim_due_jobs` in server/push/pipeline.py
    holds a pending one only while it marks it processing, `_process_job` a
    processing one until its send ends."""
    async with pool.acquire() as conn, conn.transaction():
        user = await conn.fetchrow(
            "SELECT id FROM users WHERE student_id = $1", student_id_key(student_id)
        )
        if not user:
            return JSONResponse({"ok": False, "error": "user not found"}, 404)
        cancelled = await conn.fetch(
            "WITH free AS ("
            "  SELECT id, status FROM push_jobs"
            "  WHERE user_id = $1 AND id = ANY($2::bigint[])"
            "    AND status IN ('pending', 'processing')"
            "  ORDER BY id FOR UPDATE SKIP LOCKED"
            ") "
            "UPDATE push_jobs p SET status = 'cancelled', cancelled_at = now() "
            "FROM free f WHERE p.id = f.id "
            "RETURNING p.id, f.status, p.channel, p.scenario, p.payload->>'kind' AS kind",
            user["id"], body.job_ids,
        )
        others = await conn.fetch(
            "SELECT id, status FROM push_jobs WHERE user_id = $1 AND id = ANY($2::bigint[]) "
            "AND id <> ALL($3::bigint[]) ORDER BY id",
            user["id"], body.job_ids, [r["id"] for r in cancelled],
        )
        left = {
            "in_flight": [r["id"] for r in others if r["status"] == "processing"],
            "busy": [r["id"] for r in others if r["status"] == "pending"],
            "settled": [r["id"] for r in others if r["status"] not in ("pending", "processing")],
            "not_found": sorted(
                set(body.job_ids) - {r["id"] for r in cancelled} - {r["id"] for r in others}
            ),
        }
        await audit(
            conn, request, "push.clear", user_id=user["id"], reason=body.reason,
            cancelled=[dict(r) for r in sorted(cancelled, key=lambda r: r["id"])],
            **left,
        )
    return JSONResponse({
        "ok": True,
        "cancelled": len(cancelled),
        **{key: len(ids) for key, ids in left.items()},
    })


@router.post("/push-sync-trigger")
async def force_sync_trigger(
    student_id: str = Query(..., min_length=1),
    pool=Depends(get_pool),
    request: Request = None,
) -> JSONResponse:
    """Create a fresh sync_trigger push job and execute immediately."""
    async with pool.acquire() as conn, conn.transaction():
        user = await conn.fetchrow(
            "SELECT id FROM users WHERE student_id = $1", student_id_key(student_id)
        )
        if not user:
            return JSONResponse({"ok": False, "error": "user not found"}, 404)
        uid = user["id"]
        ts = int(time.time())
        row = await conn.fetchrow(
            "INSERT INTO push_jobs (user_id, dedupe_key, channel, scenario, fire_at, payload) "
            "VALUES ($1, $2, 'system', 'sync_trigger', now(), $3::jsonb) "
            "ON CONFLICT DO NOTHING RETURNING id",
            uid,
            f"sync_trigger:{uid}:{ts}",
            '{"kind":"sync_trigger","source":"portal_force"}',
        )
        job_id = row["id"] if row else None
        await audit(
            conn, request, "push.sync_trigger",
            user_id=uid, deduplicated=job_id is None,
        )

    if job_id:
        await run_pipeline_now(request, what="sync-trigger")

    return JSONResponse({
        "ok": True,
        "push_job_id": job_id,
        "deduplicated": job_id is None,
    })
