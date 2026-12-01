"""Students: the server-paged list of accounts (docs/portal/MOCK-SPEC.md 2.4),
searched by a student id prefix, a name or either id of one of their devices.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..audit import audit
from ..db import get_pool
from ..lists import ListQuery, ListSpec, list_page
from .users import ACCOUNT_STATE

router = APIRouter(prefix="/api/students")

# The apps' platforms by family; a watch counts with its phone's.
_ANDROID = "('android', 'wearos')"

_BASE_SQL = f"""
SELECT u.id::text AS id, u.student_id, u.display_name, u.created_at,
       COALESCE(d.platforms, '{{}}') AS platforms, d.last_active_at, d.cloud_sync,
       COALESCE(d.devices, 0) AS devices, COALESCE(d.device_ids, '{{}}') AS device_ids,
       CASE WHEN d.devices IS NULL THEN NULL
            ELSE COALESCE({ACCOUNT_STATE}, 'needs_sign_in') END AS account,
       CASE WHEN d.devices IS NULL THEN 'no_device'
            ELSE COALESCE({ACCOUNT_STATE}, 'needs_sign_in') END AS account_filter,
       CASE WHEN d.last_active_at IS NULL THEN 'never'
            WHEN d.last_active_at >= (now() AT TIME ZONE 'Asia/Taipei')::date::timestamp
                                     AT TIME ZONE 'Asia/Taipei' THEN 'today'
            WHEN d.last_active_at >= now() - interval '7 days' THEN 'week'
            ELSE 'older' END AS active_filter,
       CASE WHEN d.devices IS NULL THEN 'none'
            WHEN d.android AND d.apple THEN 'both'
            WHEN d.android THEN 'android'
            ELSE 'apple' END AS family_filter,
       CASE WHEN d.devices IS NULL THEN 'none'
            WHEN d.cloud_sync THEN 'on' ELSE 'off' END AS cloud_sync_filter
FROM users u
LEFT JOIN LATERAL (
    SELECT array_agg(platform ORDER BY created_at, id) AS platforms,
           max(last_seen_at) AS last_active_at,
           bool_or(cloud_sync_enabled) AS cloud_sync,
           count(*) AS devices,
           array_agg(id::text) || array_agg(lower(client_device_id)) AS device_ids,
           bool_or(platform IN {_ANDROID}) AS android,
           bool_or(platform NOT IN {_ANDROID}) AS apple
    FROM user_devices WHERE user_id = u.id AND deleted_at IS NULL
    HAVING count(*) > 0
) d ON true
LEFT JOIN external_accounts ea ON ea.user_id = u.id AND ea.provider = 'ntust_sso'
WHERE u.deleted_at IS NULL
"""

STUDENTS = ListSpec(
    base_sql=_BASE_SQL,
    match_sql=(
        "(starts_with(lower(student_id), lower($1))"
        " OR strpos(lower(COALESCE(display_name, '')), lower($1)) > 0"
        " OR lower($1) = ANY(device_ids))"
    ),
    filters={
        "account": "account_filter",
        "active": "active_filter",
        "family": "family_filter",
        "cloud_sync": "cloud_sync_filter",
    },
    sorts={
        "last_active_at": "last_active_at",
        "created_at": "created_at",
        "student_id": "student_id",
        "devices": "devices",
    },
    default_sort="-last_active_at",
    unique="id",
)

_ROW = ("id", "student_id", "display_name", "created_at", "platforms", "last_active_at", "account", "cloud_sync")


@router.post("/query")
async def query_students(request: Request, query: ListQuery, pool=Depends(get_pool)) -> dict:
    async with pool.acquire() as conn:
        page = await list_page(conn, STUDENTS, query)
        await audit(conn, request, "user.list", count=len(page["items"]))
    page["items"] = [{k: r[k] for k in _ROW} for r in page["items"]]
    return page
