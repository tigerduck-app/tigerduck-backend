"""Reports of pen pals (server/pen_pals/requests.py) and the suspensions an
operator answers one with: the student makes no new pen pals until it is
lifted. Rows name students by student ID, as they outlive the account."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..audit import audit
from ..db import get_pool
from ..operator_text import Reason

router = APIRouter(prefix="/api/pen-pal-reports")

_HANDLED_SHOWN = 50

_REPORTS = """
SELECT r.id, r.reason, r.details, r.created_at, r.handled_at, r.handled_by, r.outcome,
       r.reporter, r.reporter_name, r.reported, r.reported_name,
       reporter.id AS reporter_user_id, reported.id AS reported_user_id,
       (SELECT count(*) FROM pen_pal_reports other WHERE other.reported = r.reported) AS reports,
       EXISTS (SELECT 1 FROM pen_pal_suspensions s
               WHERE s.student_id = r.reported AND s.lifted_at IS NULL) AS suspended
FROM pen_pal_reports r
LEFT JOIN users reporter ON reporter.student_id = r.reporter AND reporter.deleted_at IS NULL
LEFT JOIN users reported ON reported.student_id = r.reported AND reported.deleted_at IS NULL
"""
_WAITING = f"{_REPORTS} WHERE r.handled_at IS NULL ORDER BY r.created_at, r.id"
_HANDLED = f"{_REPORTS} WHERE r.handled_at IS NOT NULL ORDER BY r.handled_at DESC, r.id DESC LIMIT {_HANDLED_SHOWN}"
_SUSPENDED = """
SELECT s.id, s.student_id, s.since, s.by, s.reason, u.id AS user_id, u.display_name AS name
FROM pen_pal_suspensions s
LEFT JOIN users u ON u.student_id = s.student_id AND u.deleted_at IS NULL
WHERE s.lifted_at IS NULL ORDER BY s.since DESC, s.id DESC
"""


def _student(row, side: str) -> dict:
    return {"student_id": row[side], "name": row[f"{side}_name"], "user_id": row[f"{side}_user_id"]}


def _report(row) -> dict:
    shown = ("id", "reason", "details", "created_at", "handled_at", "handled_by", "outcome", "reports", "suspended")
    return {key: row[key] for key in shown} | {
        "reporter": _student(row, "reporter"),
        "reported": _student(row, "reported"),
    }


@router.get("")
async def reports(request: Request, pool: Annotated[Any, Depends(get_pool)]) -> dict:
    """The waiting reports, oldest first, the last handled ones, and who is suspended."""
    async with pool.acquire() as conn:
        waiting, handled = await conn.fetch(_WAITING), await conn.fetch(_HANDLED)
        suspended = await conn.fetch(_SUSPENDED)
        await audit(conn, request, "user.list", count=len(waiting) + len(handled) + len(suspended))
    return {
        "waiting": [_report(r) for r in waiting],
        "handled": [_report(r) for r in handled],
        "suspended": [dict(r) for r in suspended],
    }


class Answer(BaseModel):
    outcome: Literal["dismissed", "suspended"]
    reason: Reason


async def _account(conn, student_id: str):
    return await conn.fetchval("SELECT id FROM users WHERE student_id = $1 AND deleted_at IS NULL", student_id)


@router.post("/{report_id}")
async def answer_report(
    report_id: int, body: Answer, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        reported = await conn.fetchval("SELECT reported FROM pen_pal_reports WHERE id = $1", report_id)
        if reported is None:
            raise HTTPException(404, "report not found")
        # The lock a request, an accept and a pairing of the student take.
        await conn.execute("SELECT pen_pal_lock($1)", reported)
        handled = await conn.fetchval(
            "UPDATE pen_pal_reports SET handled_at = now(), handled_by = $2, outcome = $3"
            " WHERE id = $1 AND handled_at IS NULL RETURNING id",
            report_id, request.state.actor, body.outcome,
        )
        if handled is None:
            raise HTTPException(409, "This report was already handled.")
        if body.outcome == "suspended":
            await conn.execute(
                # An account deleted before the answer left no row for its trigger to stamp.
                "INSERT INTO pen_pal_suspensions (student_id, by, reason, account_deleted_at)"
                " VALUES ($1::text, $2, $3, CASE WHEN EXISTS (SELECT 1 FROM users WHERE student_id = $1::text"
                " AND deleted_at IS NULL) THEN NULL ELSE now() END)"
                " ON CONFLICT (student_id) WHERE lifted_at IS NULL DO NOTHING",
                reported, request.state.actor, body.reason,
            )
        await audit(
            conn, request, f"pen_pal_report.{body.outcome}", user_id=await _account(conn, reported),
            report_id=report_id, reason=body.reason,
        )
    return {"id": report_id, "outcome": body.outcome}


class Lift(BaseModel):
    reason: Reason


@router.post("/suspensions/{suspension_id}/lift")
async def lift_suspension(
    suspension_id: int, body: Lift, request: Request, pool: Annotated[Any, Depends(get_pool)]
) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        student = await conn.fetchval("SELECT student_id FROM pen_pal_suspensions WHERE id = $1", suspension_id)
        if student is None:
            raise HTTPException(404, "suspension not found")
        await conn.execute("SELECT pen_pal_lock($1)", student)
        lifted = await conn.fetchval(
            "UPDATE pen_pal_suspensions SET lifted_at = now(), lifted_by = $2"
            " WHERE id = $1 AND lifted_at IS NULL RETURNING id",
            suspension_id, request.state.actor,
        )
        if lifted is None:
            raise HTTPException(409, "This suspension was already lifted.")
        await audit(
            conn, request, "pen_pal_suspension.lifted", user_id=await _account(conn, student),
            suspension_id=suspension_id, reason=body.reason,
        )
    return {"id": suspension_id}
