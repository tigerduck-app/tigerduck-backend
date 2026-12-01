"""The audit log (`app/audit.py` writes it, docs/portal/MOCK-SPEC.md 2.10),
server-paged with facets, newest first. A row names its target by kind and
internal id and whether it still exists, never by student id, and leaves
`detail` out: free text and before and after values stay in
`student_interventions`, on the student's timeline (Q57)."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response

from ..audit import audit
from ..db import get_pool
from ..lists import DEFAULT_PER_PAGE, ListSpec, list_page, list_query

router = APIRouter(prefix="/api/audit")

# A row's target: an account or a device by its column, else what its detail
# names (an anonymous registration, an announcement or its item, a course
# change), else the system.
_TARGETS_SQL = """
SELECT a.id, a.ts AS at, a.actor, a.action,
       COALESCE(a.reason_code, a.detail->>'reason_code') AS reason_code,
       CASE WHEN a.target_user_id IS NOT NULL THEN 'student'
            WHEN a.target_device_id IS NOT NULL OR a.detail ? 'registration_id' THEN 'device'
            WHEN a.action LIKE 'course_announcement.%' THEN 'announcement'
            WHEN a.detail ? 'change_id' THEN 'course_change'
            ELSE 'system' END AS target_kind,
       a.target_user_id, a.target_device_id, a.detail
FROM admin_audit_log a
"""

_ROWS_SQL = f"""
SELECT t.id, t.at, t.actor, t.action, t.target_kind,
       COALESCE(t.reason_code, 'none') AS reason_filter,
       t.reason_code,
       CASE t.target_kind
           WHEN 'student' THEN t.target_user_id::text
           WHEN 'device' THEN COALESCE(t.target_device_id::text, t.detail->>'registration_id')
           WHEN 'announcement' THEN COALESCE(t.detail->>'announcement_id', (
               SELECT e.announcement_id
               FROM course_announcement_items i
               JOIN course_announcement_extractions e ON e.id = i.extraction_id
               WHERE i.id = CASE WHEN t.detail->>'item_id' ~ '^[0-9]{{1,18}}$'
                                 THEN (t.detail->>'item_id')::bigint END))
           WHEN 'course_change' THEN t.detail->>'change_id'
       END AS target_id
FROM ({_TARGETS_SQL}) t
"""

# Whether the target's page still opens: the Student and Device pages leave
# out a soft-deleted account or device.
_EXISTS_SQL = """
SELECT r.id, CASE r.target_kind
    WHEN 'student' THEN EXISTS (SELECT 1 FROM users WHERE id = r.uid AND deleted_at IS NULL)
    WHEN 'device' THEN EXISTS (
            SELECT 1 FROM user_devices d JOIN users u ON u.id = d.user_id
            WHERE d.id = r.uid AND d.deleted_at IS NULL AND u.deleted_at IS NULL)
        OR EXISTS (SELECT 1 FROM device_registrations WHERE device_id = r.target_id)
    WHEN 'announcement' THEN EXISTS (SELECT 1 FROM course_announcements WHERE id = r.target_id)
    WHEN 'course_change' THEN EXISTS (SELECT 1 FROM course_changes WHERE id = r.num)
    ELSE true
END AS target_exists
FROM (
    SELECT *,
           CASE WHEN target_id ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                THEN target_id::uuid END AS uid,
           CASE WHEN target_id ~ '^[0-9]{1,9}$' THEN target_id::int END AS num
    FROM unnest($1::text[], $2::text[], $3::bigint[]) AS u(target_kind, target_id, id)
) r
"""

AUDIT = ListSpec(
    base_sql=_ROWS_SQL,
    # The page has no search.
    match_sql="FALSE",
    filters={
        "actor": "actor",
        "action": "action",
        "target_kind": "target_kind",
        "reason_code": "reason_filter",
    },
    sorts={"at": "at"},
    default_sort="-at",
    unique="id",
)

_ROW = ("id", "at", "actor", "action", "target_kind", "target_id", "reason_code")


@router.get("")
async def list_audit(
    request: Request,
    response: Response,
    pool: Annotated[Any, Depends(get_pool)],
    page: int = 1,
    per_page: int = DEFAULT_PER_PAGE,
    sort: Annotated[str, Query(max_length=32)] = "",
    actor: Annotated[str, Query(max_length=2000)] = "",
    action: Annotated[str, Query(max_length=2000)] = "",
    target_kind: Annotated[str, Query(max_length=2000)] = "",
    reason_code: Annotated[str, Query(max_length=2000)] = "",
) -> dict:
    query = list_query(page, per_page, sort, {
        "actor": actor, "action": action, "target_kind": target_kind, "reason_code": reason_code,
    })
    async with pool.acquire() as conn:
        listed = await list_page(conn, AUDIT, query)
        exists = await conn.fetch(
            _EXISTS_SQL,
            [r["target_kind"] for r in listed["items"]],
            [r["target_id"] for r in listed["items"]],
            [r["id"] for r in listed["items"]],
        )
        await audit(conn, request, "audit.list", count=len(listed["items"]))
    found = {r["id"]: r["target_exists"] for r in exists}
    listed["items"] = [
        {**{k: r[k] for k in _ROW}, "target_exists": found[r["id"]]} for r in listed["items"]
    ]
    response.headers["Cache-Control"] = "private, no-store"
    return listed
