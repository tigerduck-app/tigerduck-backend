"""The review inbox (docs/portal/MOCK-SPEC.md 2.6): the announcements with an
undecided course change item, approving an announcement's items together,
and the choice an item waits on when a re-extraction meets a change an
operator edited or deleted. Approving and rejecting one item stay in
course_announcements.py, whose write path these share.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse

from ..audit import audit
from ..db import get_pool
from .course_announcements import (
    _TERM,
    APPROVING,
    HARD_CHECKS,
    LOCK_ITEMS,
    WAITS_ON_CHOICE_SQL,
    approve_one,
    choice_of,
    reject_one,
)
from .course_changes import _bad, is_id, lock_courses, pending_item

router = APIRouter(prefix="/api/course-announcements")

# An item fails a hard check when one of HARD_CHECKS says so.
_HELD = " OR ".join(f"(i.checks #>> '{{{code},ok}}') = 'false'" for code in HARD_CHECKS)

_INBOX = f"""
SELECT a.id, a.subject, a.posted_at, a.course_codes,
       count(*) AS pending,
       count(*) FILTER (WHERE i.action = 'remove') AS removals,
       count(*) FILTER (WHERE {_HELD}) AS held,
       count(*) FILTER (WHERE {WAITS_ON_CHOICE_SQL}) AS choices
FROM course_announcement_items AS i
JOIN course_announcement_extractions AS e ON e.id = i.extraction_id
JOIN course_announcements AS a ON a.id = e.announcement_id
WHERE a.term_code = $1 AND i.state = 'pending' AND i.action IS NOT NULL
GROUP BY a.id
ORDER BY a.posted_at DESC, a.id
"""

_POLLED = "SELECT max(updated_at) FROM course_announcement_courses WHERE term_code = $1"

# The courses an approval of the items may write: an add's, and the change's
# that a replace or a remove names.
_COURSES = """
SELECT a.term_code, i.course_no
FROM course_announcement_items AS i
JOIN course_announcement_extractions AS e ON e.id = i.extraction_id
JOIN course_announcements AS a ON a.id = e.announcement_id
WHERE i.id = ANY($1::bigint[]) AND i.course_no IS NOT NULL
UNION
SELECT c.term_code, c.course_no
FROM course_announcement_items AS i
JOIN course_changes AS c ON c.id = i.course_change_id
WHERE i.id = ANY($1::bigint[])
"""

CHOICES = ("keep_edited", "take_reextracted", "recreate", "keep_deleted")
_BATCH_MAX = 100


@router.get("/terms/{term}/inbox")
async def inbox(term: str, request: Request, pool=Depends(get_pool)) -> JSONResponse:
    """The term's announcements with an undecided course change item, newest
    first, with how many wait, are removals, are held by a hard check, or
    wait on a choice."""
    async with pool.acquire() as conn:
        if not await conn.fetchval(_TERM, term):
            return _bad("term not found", 404)
        rows = await conn.fetch(_INBOX, term)
        polled = await conn.fetchval(_POLLED, term)
        await audit(conn, request, "user.list", count=len(rows))
    return JSONResponse(
        content={
            "term": term,
            "auto_apply": request.app.state.settings.course_announcements_auto_apply,
            "polled_at": polled and polled.isoformat(),
            "announcements": [
                {
                    "id": r["id"],
                    "subject": r["subject"],
                    "posted_at": r["posted_at"].isoformat(),
                    "course_codes": list(r["course_codes"]),
                    "pending": r["pending"],
                    "removals": r["removals"],
                    "held": r["held"],
                    "choices": r["choices"],
                }
                for r in rows
            ],
        }
    )


class _Refused(Exception):
    """Ends a batch's transaction, so nothing of it is approved."""

    def __init__(self, item_id: int, response: JSONResponse) -> None:
        super().__init__(item_id)
        self.item_id = item_id
        self.response = response


def _batch(body: dict) -> tuple[list[int], dict[int, int]] | JSONResponse:
    item_ids, versions = body.get("item_ids"), body.get("versions")
    if not isinstance(item_ids, list) or not item_ids or not all(is_id(i) for i in item_ids):
        return _bad("item_ids must be a list of item ids", 422)
    if len(item_ids) > _BATCH_MAX:
        return _bad(f"item_ids takes at most {_BATCH_MAX} items", 422)
    if len(set(item_ids)) != len(item_ids):
        return _bad("item_ids must not repeat", 422)
    if not isinstance(versions, dict):
        return _bad("versions must map each item id to the version shown", 422)
    shown = {}
    for item_id in item_ids:
        version = versions.get(str(item_id))
        if not isinstance(version, int) or isinstance(version, bool):
            return _bad(f"versions has no version for item {item_id}", 422)
        shown[item_id] = version
    return item_ids, shown


@router.post("/announcements/{announcement_id}/approve")
async def approve_announcement(
    announcement_id: str, request: Request, pool=Depends(get_pool), body: dict = Body(...)
) -> JSONResponse:
    """Approves the items the page showed, at the versions it showed, in one
    transaction: any refusal approves nothing and names its item."""
    batch = _batch(body)
    if isinstance(batch, JSONResponse):
        return batch
    item_ids, shown = batch
    try:
        async with pool.acquire() as conn, conn.transaction():
            # All of them, then their courses in order, before the first write.
            await conn.execute(LOCK_ITEMS, item_ids)
            await lock_courses(conn, [tuple(row) for row in await conn.fetch(_COURSES, item_ids)])
            for item_id in item_ids:
                refused = await approve_one(
                    conn, request, item_id, "approved_batch",
                    shown=(announcement_id, shown[item_id]),
                )
                if refused:
                    raise _Refused(item_id, refused)
    except _Refused as refusal:
        return JSONResponse(
            status_code=404 if refusal.response.status_code == 404 else 409,
            content={**json.loads(refusal.response.body), "item_id": refusal.item_id},
        )
    return JSONResponse(content={"approved": len(item_ids)})


@router.post("/items/{item_id}/resolve")
async def resolve(
    item_id: int, request: Request, pool=Depends(get_pool), body: dict = Body(...)
) -> JSONResponse:
    """Makes the choice an item waits on: keep the operator's edit or the
    deletion, which rejects the item as superseded, or take the re-extracted
    change or create the deleted one again, which approves it."""
    choice = body.get("choice")
    if choice not in CHOICES:
        return _bad("choice must be one of " + ", ".join(CHOICES), 422)
    if not is_id(item_id):
        return _bad("item not found", 404)
    async with pool.acquire() as conn:
        try:
            async with conn.transaction():
                refused = await _resolve(conn, request, item_id, choice)
                if refused:
                    raise _Refused(item_id, refused)
        except _Refused as refusal:
            return refusal.response
    return JSONResponse(content={"id": item_id, "choice": choice})


async def _resolve(conn, request: Request, item_id: int, choice: str) -> JSONResponse | None:
    await conn.execute(LOCK_ITEMS, [item_id])
    waiting = await conn.fetchrow(APPROVING, item_id)
    if waiting is None:
        return _bad("item not found", 404)
    on_edit = choice in ("keep_edited", "take_reextracted")
    if choice_of(waiting) != ("edited" if on_edit else "deleted"):
        return _bad("the item waits on no such choice", 409)
    if choice in ("take_reextracted", "recreate"):
        decision = "took_reextracted" if choice == "take_reextracted" else "recreated"
        return await approve_one(conn, request, item_id, decision, choosing=True)
    item = await pending_item(conn, item_id)
    if isinstance(item, JSONResponse):
        return item
    if choice == "keep_edited":
        note = f"Kept {waiting['edited_by']}'s edit" if waiting["edited_by"] else "Kept the edit"
        reason = {"reason_code": "superseded", "note": note, "handled_manually": False}
        await reject_one(conn, request, item_id, reason, "kept_edited")
        return None
    reason = {"reason_code": "superseded", "note": "Kept deleted", "handled_manually": False}
    await reject_one(conn, request, item_id, reason, "kept_deleted")
    return None
