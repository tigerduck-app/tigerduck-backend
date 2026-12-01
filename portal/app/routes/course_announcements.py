"""Course announcements: the first post of each discussion in a Moodle
course's news forum, as the backend stores, classifies and extracts them
(models: server/course_announcements/models.py), and the review items an
operator approves or rejects.

Announcement text may name students, so every read is audited as a list of
students.
Approving an item writes through the course-changes write path
(course_changes.py), which checks it as an operator's own change.
"""
from __future__ import annotations

import json
import re
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse

from ..audit import audit
from ..db import get_pool
from ..operator_text import UNHELD, operator_text
from .course_changes import (
    _CHANGES,
    BIGINT_MAX,
    _bad,
    _change_to_dict,
    add_change,
    choice_of,
    is_id,
    item_body,
    item_payload,
    pending_item,
    remove_change,
    replace_change,
)
from .moodle.push import forward_to_backend

router = APIRouter(prefix="/api/course-announcements")

PER_PAGE = 10
EXTRACTION_FILTERS = ("all", "extracted", "failed", "differs")
_REASON_MAX = 500
# The reasons a rejection takes (_handoff/copy-review/portal-reject-reasons.md);
# `other` needs a note.
REJECT_REASONS = frozenset({
    "partial", "duplicate", "no_change", "wrong_kind", "not_class_day", "wrong_date",
    "superseded", "unclear", "other",
})
# The checks an approval with the announcement requires; an item failing one
# is approved on its own.
HARD_CHECKS = ("term", "class_day", "rules", "contradiction")
# strpos runs over every listed row, so a search stays short.
_SEARCH_MAX = 200
_ITEM_COUNTS = ("pending", "applied", "rejected", "removed", "past", "exams")
_TERM = "SELECT 1 FROM semester_terms WHERE code = $1"
# "{discussion id}-{first post id}"; anything else could rewrite the forwarded path.
_ANNOUNCEMENT_ID = re.compile(r"[0-9]{1,20}-[0-9]{1,20}")
# The rules of the course's class times an approval refuses an item for as
# it stands. A clash can be removed first; an item that breaks the format was
# checked with every period, so its other rules may not hold.
_REFUSED_RULES = frozenset({"missing_periods", "several_meetings", "not_one_meeting"})

# Each announcement of the term with its newest extraction, its newest
# finished one and what became of that one's items. `differs`: that finished
# extraction and the one before it of the same version come from different
# models and hold different facts.
_LISTED = """
WITH named AS (
    -- Once per request: inside `listed` the view would run for every announcement.
    SELECT array_agg(t.course_no::text) AS course_nos FROM term_courses AS t
    WHERE $2::text IS NOT NULL AND t.semester = $1
      AND (strpos(lower(t.course_name), lower($2)) > 0
           OR strpos(lower(coalesce(t.course_name_en, '')), lower($2)) > 0)
), listed AS (
    SELECT a.id, a.course_codes, a.subject, a.text, a.posted_at, a.labels, a.scores,
           a.route, latest.status AS extraction, done.id AS done_id, done.certain,
           prev.id IS NOT NULL AND prev.model IS DISTINCT FROM done.model
               AND prev.raw_output IS DISTINCT FROM done.raw_output AS differs,
           coalesce(n.pending, 0) AS pending, coalesce(n.applied, 0) AS applied,
           coalesce(n.rejected, 0) AS rejected, coalesce(n.removed, 0) AS removed,
           coalesce(n.past, 0) AS past, coalesce(n.exams, 0) AS exams
    FROM course_announcements AS a
    LEFT JOIN LATERAL (
        SELECT e.status FROM course_announcement_extractions AS e
        WHERE e.announcement_id = a.id ORDER BY e.id DESC LIMIT 1
    ) AS latest ON true
    LEFT JOIN LATERAL (
        SELECT e.id, e.version, e.model, e.raw_output, e.certain
        FROM course_announcement_extractions AS e
        WHERE e.announcement_id = a.id AND e.status = 'done' ORDER BY e.id DESC LIMIT 1
    ) AS done ON true
    LEFT JOIN LATERAL (
        SELECT e.id, e.model, e.raw_output FROM course_announcement_extractions AS e
        WHERE e.announcement_id = a.id AND e.status = 'done'
          AND e.version = done.version AND e.id < done.id
        ORDER BY e.id DESC LIMIT 1
    ) AS prev ON true
    LEFT JOIN LATERAL (
        SELECT count(*) FILTER (WHERE i.state = 'pending') AS pending,
               count(*) FILTER (WHERE i.state IN ('applied', 'approved', 'edited')) AS applied,
               count(*) FILTER (WHERE i.state = 'rejected') AS rejected,
               count(*) FILTER (WHERE i.state = 'removed') AS removed,
               count(*) FILTER (WHERE i.state = 'past') AS past,
               count(*) FILTER (WHERE i.kind = 'exam') AS exams
        FROM course_announcement_items AS i WHERE i.extraction_id = done.id
    ) AS n ON true
    WHERE a.term_code = $1 AND a.route <> 'cleared'
      AND ($2::text IS NULL
           OR strpos(lower(a.subject), lower($2)) > 0
           OR EXISTS (
               SELECT 1 FROM unnest(a.course_codes) AS code
               WHERE strpos(lower(code), lower($2)) > 0
           )
           OR a.course_codes && (SELECT course_nos FROM named))
)
"""

_PAGE = _LISTED + """
SELECT * FROM listed
WHERE $3 = 'all'
   OR ($3 = 'extracted' AND done_id IS NOT NULL)
   OR ($3 = 'failed' AND extraction = 'failed')
   OR ($3 = 'differs' AND differs)
ORDER BY posted_at DESC, id DESC
LIMIT $4 OFFSET $5
"""

_COUNTS = _LISTED + """
SELECT count(*) AS all, count(done_id) AS extracted,
       count(*) FILTER (WHERE extraction = 'failed') AS failed,
       count(*) FILTER (WHERE differs) AS differs
FROM listed
"""


def _iso(value) -> str | None:
    return value and value.isoformat()


def _labels(row) -> list[dict]:
    scores = json.loads(row["scores"]) if row["scores"] else {}
    return sorted(
        ({"label": label, "score": scores.get(label)} for label in row["labels"] or ()),
        key=lambda label: -(label["score"] or 0),
    )


def _approvable(checks: dict | None) -> bool:
    """Whether approving the item may pass the Course changes checks: its
    days are in the term and class days of the course, and it breaks no
    rule of the course's class times."""
    if not checks:
        return True
    if any(checks.get(code, {}).get("ok") is False for code in ("term", "class_day")):
        return False
    codes = set(checks.get("rules", {}).get("codes") or ())
    return "format" in codes or not codes & _REFUSED_RULES


def hard_ok(checks: dict | None) -> bool:
    return all((checks or {}).get(code, {}).get("ok") is not False for code in HARD_CHECKS)


# choice_of as SQL over items `i`.
WAITS_ON_CHOICE_SQL = (
    "(i.reextracted_payload IS NOT NULL OR (i.action = 'add' AND i.deleted_change_id IS NOT NULL))"
)


def _item_to_dict(row) -> dict:
    checks = json.loads(row["checks"]) if row["checks"] else None
    return {
        "id": row["id"],
        "course_no": row["course_no"],
        "kind": row["kind"],
        "action": row["action"],
        "payload": item_payload(row),
        "evidence": row["evidence"],
        "checks": checks,
        "passes_checks": row["passes_checks"],
        "approvable": _approvable(checks),
        # The change a replace or remove item acts on or an item wrote, or
        # for a pending add, the first it clashed with when extracted.
        "existing_change_id": (
            next(iter((checks or {}).get("rules", {}).get("change_ids") or ()), None)
            if (row["state"], row["action"]) == ("pending", "add")
            else row["course_change_id"]
        ),
    }


@router.get("/pending")
async def pending_count(pool=Depends(get_pool)) -> JSONResponse:
    """How many items wait for review, for the navigation."""
    async with pool.acquire() as conn:
        count = await conn.fetchval(
            "SELECT count(*) FROM course_announcement_items WHERE state = 'pending'"
        )
    return JSONResponse(content={"pending": count})


@router.get("/terms/{term}/announcements")
async def list_announcements(
    term: str,
    request: Request,
    pool=Depends(get_pool),
    q: str | None = None,
    extraction: str = "all",
    page: int = 1,
) -> JSONResponse:
    """A page of the term's announcements, newest first, with the count each
    extraction filter would list."""
    if extraction not in EXTRACTION_FILTERS:
        return _bad(f"extraction must be one of {', '.join(EXTRACTION_FILTERS)}")
    if not 1 <= page <= BIGINT_MAX // PER_PAGE:
        return _bad("page out of range")
    if q and (len(q) > _SEARCH_MAX or UNHELD.search(q)):
        return _bad(f"q must be at most {_SEARCH_MAX} characters of text")
    search = q.strip() if q and q.strip() else None
    async with pool.acquire() as conn:
        if not await conn.fetchval(_TERM, term):
            return _bad("term not found", 404)
        counts = await conn.fetchrow(_COUNTS, term, search)
        rows = await conn.fetch(
            _PAGE, term, search, extraction, PER_PAGE, (page - 1) * PER_PAGE
        )
        await audit(conn, request, "user.list", count=len(rows))
    return JSONResponse(
        content={
            "term": term,
            "page": page,
            "per_page": PER_PAGE,
            "counts": dict(counts),
            "announcements": [
                {
                    "id": r["id"],
                    "course_codes": list(r["course_codes"]),
                    "subject": r["subject"],
                    # The text is the title, a blank line and the body.
                    "excerpt": r["text"] and r["text"].partition("\n\n")[2][:200],
                    "posted_at": r["posted_at"].isoformat(),
                    "labels": _labels(r),
                    "route": r["route"],
                    "extraction": r["extraction"],
                    "extracted": r["done_id"] is not None,
                    "certain": r["certain"],
                    "differs": r["differs"],
                    "items": {k: r[k] for k in _ITEM_COUNTS},
                }
                for r in rows
            ],
        }
    )


# The decisions on an item and on the other items of its announcement that
# wrote, or wrote and lost, the same change, oldest first.
_HISTORY = """
SELECT own.id AS item_id, d.decided_at, d.decided_by, d.action, d.payload,
       d.reason_code, d.note, d.handled_manually
FROM course_announcement_items AS own
JOIN course_announcement_items AS related
  ON related.id = own.id
  OR ARRAY[related.course_change_id, related.deleted_change_id]
     && ARRAY[own.course_change_id, own.deleted_change_id]
JOIN course_announcement_item_decisions AS d ON d.item_id = related.id
WHERE own.id = ANY($2::bigint[])
  AND related.extraction_id IN (
      SELECT id FROM course_announcement_extractions WHERE announcement_id = $1)
ORDER BY own.id, d.decided_at, d.id
"""


async def _history(conn, announcement_id: str, item_ids: list[int]) -> dict[int, list[dict]]:
    by_item: dict[int, list[dict]] = {}
    for r in await conn.fetch(_HISTORY, announcement_id, item_ids):
        by_item.setdefault(r["item_id"], []).append(
            {
                "at": r["decided_at"].isoformat(),
                "by": r["decided_by"],
                "action": r["action"],
                "values": json.loads(r["payload"]) if r["payload"] else None,
                "reason_code": r["reason_code"],
                "note": r["note"],
                "handled_manually": r["handled_manually"],
            }
        )
    return by_item


async def _deleted_by(conn, change_ids: list) -> dict[int, dict]:
    """Who deleted each of `change_ids` and when."""
    rows = await conn.fetch(
        "SELECT DISTINCT ON (change_id) change_id, changed_by, changed_at"
        " FROM course_change_history WHERE change_id = ANY($1::int[]) AND action = 'deleted'"
        " ORDER BY change_id, id DESC",
        [c for c in change_ids if c is not None],
    )
    return {r["change_id"]: {"by": r["changed_by"], "at": r["changed_at"].isoformat()} for r in rows}


def _review_item(row, history: list[dict], deleted: dict[int, dict]) -> dict:
    checks = json.loads(row["checks"]) if row["checks"] else None
    brought_back = row["state"] == "pending" and row["action"] == "add"
    return {
        **_item_to_dict(row),
        "state": row["state"],
        "decided_by": row["decided_by"],
        "decided_at": _iso(row["decided_at"]),
        "version": row["version"],
        "hard_ok": hard_ok(checks),
        "edited_by": row["edited_by"],
        "edited_at": _iso(row["edited_at"]),
        "reextracted": (
            json.loads(row["reextracted_payload"]) if row["reextracted_payload"] else None
        ),
        "deleted_before": (
            deleted.get(row["deleted_change_id"]) if brought_back else None
        ),
        "rejection": row["reason_code"] and {
            "reason_code": row["reason_code"],
            "note": row["note"],
            "handled_manually": bool(row["handled_manually"]),
        },
        "history": history,
    }


@router.get("/announcements/{announcement_id}")
async def get_announcement(
    announcement_id: str, request: Request, pool=Depends(get_pool)
) -> JSONResponse:
    """One announcement with its classification, its newest extraction and
    the items of its newest finished one."""
    async with pool.acquire() as conn:
        a = await conn.fetchrow("SELECT * FROM course_announcements WHERE id = $1", announcement_id)
        if a is None:
            return _bad("announcement not found", 404)
        latest = await conn.fetchrow(
            "SELECT status, model, certain, attempts, error_code, updated_at"
            " FROM course_announcement_extractions WHERE announcement_id = $1"
            " ORDER BY id DESC LIMIT 1",
            announcement_id,
        )
        done = await conn.fetchrow(
            "SELECT id, model, certain FROM course_announcement_extractions"
            " WHERE announcement_id = $1 AND status = 'done' ORDER BY id DESC LIMIT 1",
            announcement_id,
        )
        rows = done and await conn.fetch(
            "SELECT i.*, c.note_zh AS replaced_note_zh, c.note_en AS replaced_note_en"
            " FROM course_announcement_items AS i"
            " LEFT JOIN course_changes AS c ON c.id = i.course_change_id"
            " WHERE i.extraction_id = $1 ORDER BY i.id",
            done["id"],
        )
        shown = [r for r in rows or () if r["state"] != "skipped"]
        history = await _history(conn, announcement_id, [r["id"] for r in shown])
        deleted = await _deleted_by(conn, [r["deleted_change_id"] for r in shown])
        items = [_review_item(r, history.get(r["id"], []), deleted) for r in shown]
        # A change shown with a pending item of this announcement takes its
        # controls there; another announcement's pending item shows elsewhere,
        # and a rejected or superseded one shows no controls for it.
        listed = {r["course_change_id"] for r in shown if r["state"] == "pending"}
        added = [c for c in await conn.fetch(
            _CHANGES + " AND c.source_announcement_id = $2 AND NOT EXISTS ("
            " SELECT 1 FROM course_announcement_items AS i WHERE i.course_change_id = c.id"
            " AND i.state IN ('applied', 'approved', 'edited'))"
            " ORDER BY c.start_date, c.id",
            a["term_code"],
            announcement_id,
        ) if c["id"] not in listed]
        await audit(conn, request, "user.list", count=1)
    discussion = announcement_id.partition("-")[0]
    return JSONResponse(
        content={
            "id": a["id"],
            "term": a["term_code"],
            "course_codes": list(a["course_codes"]),
            "subject": a["subject"],
            "text": a["text"],
            "posted_at": a["posted_at"].isoformat(),
            "modified_at": a["modified_at"].isoformat(),
            "group_id": a["group_id"],
            "visible_from": _iso(a["visible_from"]),
            "has_attachment": a["has_attachment"],
            "classifier_release": a["classifier_release"],
            "scores": json.loads(a["scores"]) if a["scores"] else None,
            "labels": list(a["labels"] or ()),
            "route": a["route"],
            "extraction": latest and {
                "status": latest["status"],
                "model": latest["model"],
                "attempts": latest["attempts"],
                "error_code": latest["error_code"],
                "updated_at": latest["updated_at"].isoformat(),
            },
            "model": done and done["model"],
            "certain": done and done["certain"],
            "items": items,
            "added": [_change_to_dict(r) for r in added],
            # The codes no student had a schedule for, so no item was made.
            "skipped_codes": [r["course_no"] for r in rows or () if r["state"] == "skipped"],
            "moodle_url": (
                f"{request.app.state.settings.moodle_base_url}/mod/forum/discuss.php?d={discussion}"
            ),
        }
    )


# The items an approval locks before any change or course lock, in id order:
# its items and every item of the changes they name, as _lock_items in
# course_changes.py locks those. What it reads of them after is current.
LOCK_ITEMS = """
SELECT 1 FROM course_announcement_items
WHERE id = ANY($1::bigint[])
   OR course_change_id IN (
       SELECT course_change_id FROM course_announcement_items WHERE id = ANY($1::bigint[]))
ORDER BY id
FOR UPDATE
"""

APPROVING = """
SELECT i.id, i.course_no, i.kind, i.action, i.payload, i.course_change_id, i.version,
       i.checks, i.reextracted_payload, i.deleted_change_id, i.edited_by, e.announcement_id
FROM course_announcement_items AS i
JOIN course_announcement_extractions AS e ON e.id = i.extraction_id
WHERE i.id = $1
"""


async def approve_one(
    conn,
    request: Request,
    item_id: int,
    decision: str = "approved",
    *,
    shown: tuple[str, int] | None = None,
    version: int | None = None,
    choosing: bool = False,
) -> JSONResponse | None:
    """Adds, replaces or removes the item's change as the Course changes page
    would, with its announcement as the source, and appends `decision`.
    `shown`, for an approval with the announcement: its id and the item's
    version the page showed; the item must also pass every hard check.
    `version`, for an approval on its own: the version the page showed.
    `choosing`: the item's choice was made, so it may go. Returns the refusal,
    if any."""
    actor = request.state.actor
    await conn.execute(LOCK_ITEMS, [item_id])
    item = await conn.fetchrow(APPROVING, item_id)
    if item is None or (shown and item["announcement_id"] != shown[0]):
        return _bad("item not found", 404)
    expected = shown[1] if shown else version
    if expected is not None and item["version"] != expected:
        return _bad("the item changed since it was shown", 409)
    if shown and not hard_ok(json.loads(item["checks"]) if item["checks"] else None):
        return _bad("the item fails a hard check", 409)
    if not choosing and choice_of(item):
        return _bad("the item waits on a choice", 409)
    change_id = item["course_change_id"]
    if item["action"] == "add":
        locked = await pending_item(conn, item_id)
        if isinstance(locked, JSONResponse):
            return locked
        written = await add_change(
            conn, actor, locked["term_code"], item["course_no"], item_body(item), locked,
            decision=decision,
        )
        action = "course_change.create"
    elif item["action"] == "replace" and change_id is not None:
        written = await replace_change(
            conn, actor, change_id, item_body(item), item_id,
            keep_note_en=True, decision=decision, choosing=choosing,
        )
        action = "course_change.update"
    elif item["action"] == "remove" and change_id is not None:
        written = await remove_change(conn, actor, change_id, item_id, decision=decision)
        action = "course_change.delete"
    else:
        return _bad("the item has no change to approve", 409)
    if isinstance(written, JSONResponse):
        return written
    await audit(
        conn, request, action,
        change_id=change_id or written["id"], term=written["term_code"],
        course_no=item["course_no"], kind=written["kind"], item_id=item_id,
    )
    return None


@router.post("/items/{item_id}/approve")
async def approve_item(
    item_id: int,
    request: Request,
    pool=Depends(get_pool),
    body: Annotated[dict | None, Body()] = None,
) -> JSONResponse:
    if not is_id(item_id):
        return _bad("item not found", 404)
    version = (body or {}).get("version")
    if version is not None and (type(version) is not int or version < 1):
        return _bad("version must be the version shown", 422)
    async with pool.acquire() as conn, conn.transaction():
        refused = await approve_one(conn, request, item_id, version=version)
        if refused:
            return refused
        change_id = await conn.fetchval(
            "SELECT course_change_id FROM course_announcement_items WHERE id = $1", item_id
        )
    return JSONResponse(content={"id": item_id, "state": "approved", "change_id": change_id})


def rejection(body: dict) -> dict | JSONResponse:
    """The reason code, note and hand handling a rejection keeps."""
    code = body.get("reason_code")
    if not isinstance(code, str) or code not in REJECT_REASONS:
        return _bad("reason_code must be one of " + ", ".join(sorted(REJECT_REASONS)), 422)
    note = body.get("note")
    if note is not None and not isinstance(note, str):
        return _bad("note must be text", 422)
    try:
        note = operator_text(note or "", name="note", max_len=_REASON_MAX) or None
    except ValueError as exc:
        return _bad(str(exc), 422)
    if code == "other" and note is None:
        return _bad("A note is required for Other.", 422)
    handled = body.get("handled_manually", False)
    if not isinstance(handled, bool):
        return _bad("handled_manually must be true or false", 422)
    return {"reason_code": code, "note": note, "handled_manually": handled}


async def reject_one(conn, request: Request, item_id: int, reason: dict, decision: str) -> None:
    """Rejects locked pending item `item_id` with `reason`, appending `decision`."""
    await conn.execute(
        "WITH rejected AS ("
        " UPDATE course_announcement_items SET state = 'rejected', reason_code = $2, note = $3,"
        " handled_manually = $4, decided_by = $5, decided_at = now(), updated_at = now()"
        " WHERE id = $1 RETURNING id)"
        " INSERT INTO course_announcement_item_decisions"
        " (item_id, decided_by, action, reason_code, note, handled_manually)"
        " SELECT id, $5, $6, $2, $3, $4 FROM rejected",
        item_id,
        reason["reason_code"],
        reason["note"],
        reason["handled_manually"],
        request.state.actor,
        decision,
    )
    await audit(
        conn, request, "course_announcement.reject",
        item_id=item_id, reason_code=reason["reason_code"],
    )


@router.post("/items/{item_id}/reject")
async def reject_item(
    item_id: int, request: Request, pool=Depends(get_pool), body: dict = Body(...)
) -> JSONResponse:
    """Rejects a pending item with a reason code, the operator's note, and
    whether they handled the announcement by hand."""
    if not is_id(item_id):
        return _bad("item not found", 404)
    reason = rejection(body)
    if isinstance(reason, JSONResponse):
        return reason
    async with pool.acquire() as conn, conn.transaction():
        item = await pending_item(conn, item_id)
        if isinstance(item, JSONResponse):
            return item
        await reject_one(conn, request, item_id, reason, "rejected")
    return JSONResponse(content={"id": item_id, "state": "rejected"})


@router.post("/announcements/{announcement_id}/reextract")
async def reextract(announcement_id: str, request: Request) -> JSONResponse:
    """Queues the stored version of a classified announcement for extraction
    again, whatever its term or route, through the backend's admin listener."""
    if not _ANNOUNCEMENT_ID.fullmatch(announcement_id):
        return _bad("announcement not found", 404)
    return await forward_to_backend(
        request, "POST", f"/admin/course-announcements/{announcement_id}/extract"
    )
