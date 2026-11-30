"""The sync-job queue: listing it, and retrying the jobs an operator
confirmed from a preview."""

from __future__ import annotations
import uuid
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from ...audit import audit, audit_each
from ...db import get_pool
from ...operator_text import Reason
from ..course_changes import BIGINT_MAX

router = APIRouter(prefix="/api/moodle")

_MOODLE_JOBS = "sj.job_type IN ('moodle_assignments', 'ntust_courses')"
# What each scope of the retry takes; neither takes a running job. A job
# whose last run failed on the school's side stays pending until its policy
# interval (server/syncjobs/executor.py), so "failed" takes those too.
SCOPES = {
    "failed": "(sj.status IN ('disabled', 'failed') "
              "OR (sj.status = 'pending' AND sj.last_error IS NOT NULL))",
    "all": "sj.status IN ('pending', 'disabled', 'failed')",
}
# The executor refuses any other credential before calling Moodle, disables
# the job again and asks the student to sign in (syncjobs/credentials.py).
_CREDENTIAL_USABLE = """EXISTS (
    SELECT 1 FROM external_accounts ea
    JOIN external_account_credentials c ON c.external_account_id = ea.id
    WHERE ea.id = sj.external_account_id AND ea.credential_status = 'active'
)"""
# The sync worker sends Moodle 10 requests a minute (sync_job_requests_per_minute
# in server/config.py), several per job; jobs due later run between these.
RETRY_SPACING_SECONDS = 15
# Bounds the rows one retry locks and audits.
_RETRY_MAX_JOBS = 20_000


class RetryRequest(BaseModel):
    scope: Literal["failed", "all"]
    job_ids: list[Annotated[int, Field(ge=1, le=BIGINT_MAX)]] = Field(
        min_length=1, max_length=_RETRY_MAX_JOBS
    )
    reason: Reason
    notify: bool = False


# The jobs of users waiting for a sign-in (a disabled job): only they get the
# expire notification (tigerduck-backend#54), and only with an iPhone or iPad
# syncing, the devices `mark_credentials_invalid` sends it to.
WAITING_TO_SIGN_IN = """
    FROM sync_jobs sj
    WHERE job_type IN ('moodle_assignments', 'ntust_courses')
      AND status = 'disabled'
      AND EXISTS (
          SELECT 1 FROM user_devices d
          WHERE d.user_id = sj.user_id AND d.deleted_at IS NULL
            AND d.cloud_sync_enabled AND d.platform IN ('ios', 'ipados')
      )
"""


async def _waiting_to_sign_in(conn) -> list:
    """Those users, locked until the notification is queued."""
    rows = await conn.fetch(
        f"SELECT user_id {WAITING_TO_SIGN_IN} ORDER BY sj.id FOR UPDATE OF sj"
    )
    return list({r["user_id"] for r in rows})


async def _notify_expired(conn, user_ids: list) -> list:
    """The users a notification was queued for."""
    if not user_ids:
        return []
    # Keyed by when the failing credential was stored, as the server keys its
    # own prompt: a sent one keeps its key for days, and the next must go.
    rows = await conn.fetch("""
        INSERT INTO push_jobs (user_id, dedupe_key, channel, scenario, fire_at, payload)
        SELECT u,
               'system:moodle_expired:' || u::text || coalesce(
                   ':' || (extract(epoch FROM ea.last_auth_success_at) * 1000000)::bigint,
                   ''
               ),
               'system',
               'reauth_required',
               now(),
               '{"reason": "operator_retry", "provider": "ntust_sso"}'::jsonb
        FROM unnest($1::uuid[]) AS u
        LEFT JOIN external_accounts ea ON ea.user_id = u AND ea.provider = 'ntust_sso'
        ON CONFLICT DO NOTHING
        RETURNING user_id
    """, user_ids)
    return [r["user_id"] for r in rows]


@router.get("/retry-preview")
async def retry_preview(request: Request, pool=Depends(get_pool)):
    """Every job a retry may take, with the narrowest scope that takes it,
    and per scope the jobs left out for their credential."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT sj.id, u.student_id, sj.job_type, sj.status, sj.attempts,
                   sj.last_error, {SCOPES['failed']} AS failed,
                   {_CREDENTIAL_USABLE} AS usable
            FROM sync_jobs sj
            JOIN users u ON u.id = sj.user_id
            WHERE {_MOODLE_JOBS} AND {SCOPES['all']}
            ORDER BY sj.id
        """)
        await audit(conn, request, "user.list", count=len(rows))
    left_out = [r for r in rows if not r["usable"]]
    return {
        "jobs": [
            {
                "id": r["id"],
                "student_id": r["student_id"],
                "job_type": r["job_type"],
                "status": r["status"],
                "attempts": r["attempts"],
                "last_error": r["last_error"],
                "scope": "failed" if r["failed"] else "all",
            }
            for r in rows
            if r["usable"]
        ],
        "invalid_credentials": {
            "failed": sum(1 for r in left_out if r["failed"]),
            "all": len(left_out),
        },
        "spacing_seconds": RETRY_SPACING_SECONDS,
    }


@router.post("/retry")
async def retry_jobs(request: Request, req: RetryRequest, pool=Depends(get_pool)):
    """Runs again the listed jobs still in the scope, one every
    RETRY_SPACING_SECONDS, and a pending one no later than it was due. Each
    keeps its last error until a run succeeds; a failed one starts its
    attempts over, as run-now revives it."""
    operation_id = str(uuid.uuid4())
    async with pool.acquire() as conn, conn.transaction():
        waiting = await _waiting_to_sign_in(conn) if req.notify else []
        retried = await conn.fetch(f"""
            WITH locked AS (
                SELECT sj.id, sj.user_id, sj.job_type, sj.status, sj.attempts, sj.last_error
                FROM sync_jobs sj
                WHERE sj.id = ANY($1::bigint[]) AND {_MOODLE_JOBS}
                  AND {SCOPES[req.scope]} AND {_CREDENTIAL_USABLE}
                ORDER BY sj.id
                FOR UPDATE OF sj
            ), picked AS (
                SELECT *, row_number() OVER (ORDER BY id) - 1 AS position FROM locked
            )
            UPDATE sync_jobs s
            SET status = 'pending',
                run_after = LEAST(
                    CASE WHEN p.status = 'pending' THEN s.run_after END,
                    now() + make_interval(secs => p.position * $2::float8)
                ),
                attempts = CASE WHEN p.status = 'failed' THEN 0 ELSE p.attempts END,
                locked_by = NULL,
                locked_at = NULL
            FROM picked p
            WHERE s.id = p.id
            RETURNING p.id, p.user_id, p.job_type, p.status, p.attempts, p.last_error
        """, req.job_ids, RETRY_SPACING_SECONDS)
        notified = await _notify_expired(conn, waiting)
        common = {"operation_id": operation_id, "reason": req.reason}
        await audit_each(conn, request, "sync.retry", [
            (job["user_id"], {
                **common, "scope": req.scope, "job_id": job["id"],
                "job_type": job["job_type"],
                "previous": {
                    "status": job["status"],
                    "attempts": job["attempts"],
                    "last_error": job["last_error"],
                },
            })
            for job in sorted(retried, key=lambda r: r["id"])
        ])
        await audit_each(
            conn, request, "sync.expire_notice", [(u, common) for u in notified]
        )

    return {
        "operation_id": operation_id,
        "retried": len(retried),
        "skipped": len(set(req.job_ids)) - len(retried),
        "notified": len(notified),
    }


@router.get("/jobs")
async def list_moodle_jobs(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
    pool=Depends(get_pool),
):
    where = "WHERE sj.job_type IN ('moodle_assignments', 'ntust_courses')"
    params: list = []
    if status:
        params.append(status)
        where += f" AND sj.status = ${len(params)}"

    async with pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT
                sj.id,
                u.student_id,
                sj.job_type,
                sj.status,
                sj.attempts,
                sj.last_success_at,
                sj.last_failure_at,
                sj.last_error,
                sj.run_after,
                sj.created_at
            FROM sync_jobs sj
            JOIN users u ON u.id = sj.user_id
            {where}
            ORDER BY sj.updated_at DESC
            LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
        """, *params, limit, offset)
        await audit(conn, request, "user.list", count=len(rows))

    return {"jobs": [dict(r) for r in rows]}
