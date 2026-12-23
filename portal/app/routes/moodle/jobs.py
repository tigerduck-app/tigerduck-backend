"""The sync-job queue: listing it, and retrying the jobs an operator
confirmed from a preview."""

from __future__ import annotations
import math
import uuid
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, model_validator
from ...audit import audit, audit_each
from ...db import get_pool, transaction_retrying_deadlocks
from ...operator_text import Reason
from ...switches import acting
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
# The credentials `load_credential` (server/syncjobs/credentials.py) refuses
# before any Moodle call, disabling the job again and asking the student to
# sign in; test_portal_sync_job_retry.py holds the two to one rule.
_CREDENTIAL_USABLE = """EXISTS (
    SELECT 1 FROM external_accounts ea
    JOIN external_account_credentials c ON c.external_account_id = ea.id
    WHERE ea.id = sj.external_account_id AND ea.credential_status = 'active'
)"""
# The jobs a retry of each scope takes.
_TAKES = {
    scope: f"{_MOODLE_JOBS} AND {taken} AND {_CREDENTIAL_USABLE}" for scope, taken in SCOPES.items()
}
# Every job asks Moodle for at least the student's site info and courses
# (`fetch_courses` in server/syncjobs/moodle_client.py).
_MOODLE_REQUESTS_PER_JOB = 2
# Bounds the rows one retry locks and audits.
_RETRY_MAX_JOBS = 20_000


def retry_spacing_seconds(settings) -> int:
    """Seconds between two retried jobs: the least the sync worker's Moodle
    budget lets one job take."""
    return math.ceil(60 * _MOODLE_REQUESTS_PER_JOB / settings.sync_job_requests_per_minute)


class RetryRequest(BaseModel):
    scope: Literal["failed", "all"]
    job_ids: list[Annotated[int, Field(ge=1, le=BIGINT_MAX)]] = Field(
        default_factory=list, max_length=_RETRY_MAX_JOBS
    )
    reason: Reason
    # The preview's `notify_job_ids`: their students get the expire notice.
    notify_job_ids: list[Annotated[int, Field(ge=1, le=BIGINT_MAX)]] = Field(
        default_factory=list, max_length=_RETRY_MAX_JOBS
    )

    @model_validator(mode="after")
    def _asks_for_something(self) -> RetryRequest:
        if not self.job_ids and not self.notify_job_ids:
            raise ValueError("job_ids or notify_job_ids is required")
        return self


# The jobs of users waiting for a sign-in (a disabled job whose credential the
# worker refuses; one it accepts is retried instead): only they get the
# expire notification (tigerduck-backend#54), and only with an iPhone or iPad
# syncing, the devices `mark_credentials_invalid` sends it to.
WAITING_TO_SIGN_IN = f"""
    FROM sync_jobs sj
    WHERE job_type IN ('moodle_assignments', 'ntust_courses')
      AND status = 'disabled'
      AND NOT {_CREDENTIAL_USABLE}
      AND EXISTS (
          SELECT 1 FROM user_devices d
          WHERE d.user_id = sj.user_id AND d.deleted_at IS NULL
            AND {acting('cloud_sync', 'd')} AND d.platform IN ('ios', 'ipados')
      )
"""


def _notice_key(user: str) -> str:
    """The expire notice's dedupe key for the user in column `user`, with
    `ea` their NTUST account. Keyed by when the failing credential was
    stored, as the server keys its own prompt: a sent one keeps its key for
    days, and the next credential's must go."""
    return (
        f"'system:moodle_expired:' || {user}::text || coalesce("
        "':' || (extract(epoch FROM ea.last_auth_success_at) * 1000000)::bigint, '')"
    )


# Not yet sent the notice for their current credential: a student it reached
# would get nothing again, and would keep the next preview from the rest.
_NOT_NOTIFIED = f"""NOT EXISTS (
    SELECT 1 FROM push_jobs p
    LEFT JOIN external_accounts ea ON ea.user_id = sj.user_id AND ea.provider = 'ntust_sso'
    WHERE p.user_id = sj.user_id AND p.dedupe_key = {_notice_key("sj.user_id")}
      AND p.status IN ('pending', 'processing', 'sent', 'partial_failed')
)"""


async def _notify_expired(conn, user_ids: list) -> list:
    """The users a notification was queued for."""
    if not user_ids:
        return []
    # In one order, so two notices for the same students cannot each hold a
    # key the other waits for.
    rows = await conn.fetch(f"""
        INSERT INTO push_jobs (user_id, dedupe_key, channel, scenario, fire_at, payload)
        SELECT u, {_notice_key("u")}, 'system', 'reauth_required', now(),
               '{{"reason": "operator_retry", "provider": "ntust_sso"}}'::jsonb
        FROM unnest($1::uuid[]) AS u
        LEFT JOIN external_accounts ea ON ea.user_id = u AND ea.provider = 'ntust_sso'
        ORDER BY u
        ON CONFLICT DO NOTHING
        RETURNING user_id
    """, user_ids)
    return [r["user_id"] for r in rows]


# Jobs still failed or disabled first, newest failure first, then pending
# ones due latest first, which a retry moves furthest forward. A job a retry
# took is pending and due soon, so the next preview lists it after the rest.
_MOST_NEEDED_FIRST = """
    CASE WHEN sj.status <> 'pending' THEN 0 WHEN sj.last_error IS NOT NULL THEN 1 ELSE 2 END,
    CASE WHEN sj.status <> 'pending' THEN sj.last_failure_at END DESC NULLS LAST,
    sj.run_after DESC, sj.id
"""


@router.get("/retry-preview")
async def retry_preview(
    request: Request, scope: Literal["failed", "all"] = "failed", pool=Depends(get_pool)
):
    """The first `_RETRY_MAX_JOBS` jobs a retry of `scope` may take, most
    needed first; per scope and status how many it may take, and how many
    it leaves out for their credential; and the jobs whose students the
    expire notice goes to, those it has not reached for their current
    credential."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT sj.id, u.student_id, sj.job_type, sj.status, sj.attempts, sj.last_error
            FROM sync_jobs sj
            JOIN users u ON u.id = sj.user_id
            WHERE {_TAKES[scope]}
            ORDER BY {_MOST_NEEDED_FIRST}
            LIMIT $1
        """, _RETRY_MAX_JOBS)
        n = await conn.fetchrow(f"""
            SELECT count(*) FILTER (WHERE usable AND status = 'failed') AS failed,
                   count(*) FILTER (WHERE usable AND status = 'disabled') AS disabled,
                   count(*) FILTER (WHERE usable AND status = 'pending' AND in_failed)
                       AS pending_failed,
                   count(*) FILTER (WHERE usable AND status = 'pending') AS pending_all,
                   count(*) FILTER (WHERE NOT usable AND in_failed) AS invalid_failed,
                   count(*) FILTER (WHERE NOT usable) AS invalid_all
            FROM (
                SELECT sj.status, {_CREDENTIAL_USABLE} AS usable,
                       {SCOPES['failed']} AS in_failed
                FROM sync_jobs sj
                WHERE {_MOODLE_JOBS} AND {SCOPES['all']}
            ) AS jobs
        """)
        waiting = await conn.fetch(
            f"SELECT sj.id, sj.user_id {WAITING_TO_SIGN_IN} AND {_NOT_NOTIFIED}"
            " ORDER BY sj.id LIMIT $1",
            _RETRY_MAX_JOBS,
        )
        await audit(conn, request, "user.list", count=len(rows))
    return {
        "jobs": [dict(r) for r in rows],
        "counts": {
            "failed": {"failed": n["failed"], "disabled": n["disabled"], "pending": n["pending_failed"]},
            "all": {"failed": n["failed"], "disabled": n["disabled"], "pending": n["pending_all"]},
        },
        "invalid_credentials": {"failed": n["invalid_failed"], "all": n["invalid_all"]},
        "spacing_seconds": retry_spacing_seconds(request.app.state.settings),
        "notify_job_ids": [r["id"] for r in waiting],
        "notify_students": len({r["user_id"] for r in waiting}),
    }


@router.post("/retry")
async def retry_jobs(request: Request, req: RetryRequest, pool=Depends(get_pool)):
    """Runs again the listed jobs still in the scope, one every
    `retry_spacing_seconds` in the preview's order, and a pending one no
    later than it was due. Each keeps its last error until a run succeeds;
    a failed one starts its attempts over, as `request_run` in the backend does. The
    expire notice goes to the students of `notify_job_ids` still waiting to
    sign in. A job another transaction holds is left alone, not waited
    for: the sync worker may be marking a student's jobs
    (`mark_credentials_invalid`) while holding one of them. Held jobs, jobs
    that left the scope since the preview, or a retry that changes nothing
    leave one row without a student that keeps the reason."""
    operation_id = str(uuid.uuid4())

    async def run() -> dict:
        waiting = await conn.fetch(
            f"SELECT sj.id, sj.user_id {WAITING_TO_SIGN_IN} AND sj.id = ANY($1::bigint[])"
            " FOR UPDATE OF sj SKIP LOCKED",
            req.notify_job_ids,
        )
        retried = await conn.fetch(f"""
            WITH locked AS (
                SELECT sj.id, sj.user_id, sj.job_type, sj.status, sj.attempts, sj.last_error,
                       sj.last_failure_at, sj.run_after
                FROM sync_jobs sj
                WHERE sj.id = ANY($1::bigint[]) AND {_TAKES[req.scope]}
                ORDER BY sj.id
                FOR UPDATE OF sj SKIP LOCKED
            ), picked AS (
                -- Started in the order the preview listed them.
                SELECT *, row_number() OVER (ORDER BY {_MOST_NEEDED_FIRST}) - 1 AS position
                FROM locked sj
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
        """, req.job_ids, retry_spacing_seconds(request.app.state.settings))
        # Still eligible in their last committed state, yet not taken: held.
        taken = {r["id"] for r in retried}
        held_jobs = {r["id"] for r in await conn.fetch(
            f"SELECT sj.id FROM sync_jobs sj WHERE sj.id = ANY($1::bigint[]) AND {_TAKES[req.scope]}",
            sorted(set(req.job_ids) - taken),
        )}
        held_notices = {r["id"] for r in await conn.fetch(
            f"SELECT sj.id {WAITING_TO_SIGN_IN} AND sj.id = ANY($1::bigint[])",
            sorted(set(req.notify_job_ids) - {r["id"] for r in waiting}),
        )}
        notified = await _notify_expired(conn, list({r["user_id"] for r in waiting}))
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
        await audit_each(conn, request, "sync.expire_notice", [(u, common) for u in notified])
        held = sorted(held_jobs | held_notices)
        skipped = sorted(set(req.job_ids) - taken - held_jobs)
        if held or skipped or not (retried or notified):
            await audit(
                conn, request, "sync.retry", **common, scope=req.scope, held=held, skipped=skipped
            )
        return {
            "operation_id": operation_id,
            "retried": len(retried),
            "held": len(held),
            "skipped": len(skipped),
            "notified": len(notified),
        }

    async with pool.acquire() as conn:
        # The notice's push_jobs row needs the student's users row, which a
        # deregister locks before the jobs this holds.
        return await transaction_retrying_deadlocks(conn, run, what="retry")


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
