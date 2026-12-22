"""Students: the server-paged list of accounts (docs/portal/MOCK-SPEC.md 2.4),
searched by part of a student id or name, or either id of one of their devices.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..audit import audit
from ..db import get_pool
from ..lists import NAME_ORDER, ListQuery, ListSpec, list_page
from .users import STUDENT_ROWS_SQL

router = APIRouter(prefix="/api/students")

STUDENTS = ListSpec(
    base_sql=STUDENT_ROWS_SQL,
    match_sql=(
        "(strpos(lower(student_id), lower($1)) > 0"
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
        "display_name": NAME_ORDER,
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
