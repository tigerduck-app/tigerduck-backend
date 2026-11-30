"""Read-only views of one student's synced data, for support work.

Course names are fetched one at a time from NTUST and memoised in a
process-local TTL cache — the admin UI asks for the same handful of
course numbers repeatedly while someone clicks around."""

from __future__ import annotations
import asyncio
import json
import re
import time
from datetime import UTC, datetime, timedelta
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from ...audit import audit
from ...db import get_pool
from ...student_ids import student_id_key
from ._push_queue import payload_of, recipients, summary
from ._shared import logger

router = APIRouter(prefix="/api/moodle")


@router.get("/students")
async def list_moodle_students(
    request: Request,
    credential_filter: str = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    pool=Depends(get_pool),
):
    async with pool.acquire() as conn:
        counts = await conn.fetchrow("""
            SELECT
                COUNT(*) FILTER (WHERE ea.credential_status = 'active')  AS valid,
                COUNT(*) FILTER (WHERE ea.credential_status != 'active') AS expired
            FROM external_accounts ea
            WHERE ea.provider = 'ntust_sso'
        """)

        where = "WHERE ea.provider = 'ntust_sso'"
        params: list = []
        if credential_filter == "valid":
            where += " AND ea.credential_status = 'active'"
        elif credential_filter == "expired":
            where += " AND ea.credential_status != 'active'"

        rows = await conn.fetch(f"""
            SELECT
                u.student_id,
                ea.credential_status,
                ea.last_auth_success_at,
                ea.last_auth_failure_at,
                ea.last_auth_error,
                ea.updated_at
            FROM external_accounts ea
            JOIN users u ON u.id = ea.user_id
            {where}
            ORDER BY ea.updated_at DESC
            LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
        """, *params, limit, offset)
        await audit(conn, request, "user.list", count=len(rows))

    return {
        "counts": dict(counts) if counts else {"valid": 0, "expired": 0},
        "students": [dict(r) for r in rows],
    }
# Any part of a student id or name, in any case; strpos takes a typed % or _
# as itself, where LIKE would read it as a wildcard.
_SEARCH_SQL = """
SELECT u.student_id, u.display_name,
       count(d.id) AS devices, max(d.last_seen_at) AS last_seen_at
FROM users u
LEFT JOIN user_devices d ON d.user_id = u.id AND d.deleted_at IS NULL
WHERE u.deleted_at IS NULL AND u.student_id IS NOT NULL
  AND (strpos(lower(u.student_id), lower($1)) > 0
       OR strpos(lower(coalesce(u.display_name, '')), lower($1)) > 0)
GROUP BY u.id
ORDER BY max(d.last_seen_at) DESC NULLS LAST, u.student_id
LIMIT 8
"""


@router.get("/student-search")
async def search_students(
    request: Request,
    q: str = Query(min_length=1, max_length=64),
    pool=Depends(get_pool),
):
    term = q.strip()
    if not term:
        return {"students": []}
    async with pool.acquire() as conn:
        rows = await conn.fetch(_SEARCH_SQL, term)
        await audit(conn, request, "user.list", count=len(rows))
    return {"students": [dict(r) for r in rows]}


_TODAY = "(now() AT TIME ZONE 'Asia/Taipei')::date"

# The term the apps take as current (server/academic_calendar/terms.py
# current_term_code): the one begun last, or the earliest before any begins.
_CURRENT_TERM_SQL = f"""
SELECT coalesce(
    (SELECT code FROM semester_terms WHERE start_date <= {_TODAY}
     ORDER BY start_date DESC, code DESC LIMIT 1),
    (SELECT code FROM semester_terms ORDER BY start_date, code DESC LIMIT 1)
)
"""

# Changes from today on; one already over has nothing left to show. The days
# each still reaches come from the shared rule, which skips holidays.
_CHANGES_SQL = f"""
SELECT ch.course_no, ch.kind, ch.mode, ch.start_date, ch.end_date,
       ch.excluded_weekdays, ch.periods, ch.room, ch.start_time, ch.end_time,
       ch.note_zh, ch.note_en,
       course_class_days(ch.term_code, uc.schedule_json, greatest(ch.start_date, {_TODAY}),
                         ch.end_date, ch.excluded_weekdays, ch.periods) AS class_days
FROM course_changes ch
CROSS JOIN LATERAL (
    SELECT schedule_json FROM user_courses
    WHERE user_id = $3 AND semester = ch.term_code AND course_no = ch.course_no
      AND enrollment_status = 'enrolled'
    ORDER BY id LIMIT 1
) AS uc
WHERE ch.term_code = $1 AND ch.course_no = ANY($2::text[]) AND ch.end_date >= {_TODAY}
ORDER BY ch.start_date, ch.id
"""


@router.get("/timetable")
async def student_timetable(
    request: Request,
    student_id: str = Query(..., min_length=1),
    term: str | None = Query(default=None, max_length=8),
    pool=Depends(get_pool),
):
    """One student's classes in a term, and the school's changes to them
    when the term is the current one."""
    async with pool.acquire() as conn:
        uid = await conn.fetchval(
            "SELECT id FROM users WHERE student_id = $1", student_id_key(student_id)
        )
        if uid is None:
            return JSONResponse({"error": "user not found"}, 404)
        current = await conn.fetchval(_CURRENT_TERM_SQL)
        # Moodle mirror rows carry an empty semester and hand-added ones any
        # string; only a term code (server/academic_calendar/terms.py) is a term.
        held = await conn.fetch(
            "SELECT DISTINCT semester FROM user_courses "
            "WHERE user_id = $1 AND semester ~ '^[0-9]{3}[12H]$'",
            uid,
        )
        terms = sorted({r["semester"] for r in held} | ({current} if current else set()), reverse=True)
        chosen = term or current or (terms[0] if terms else None)
        rows = await conn.fetch(
            "SELECT c.course_no, c.course_name, c.classroom, "
            "(SELECT coalesce(jsonb_agg(jsonb_build_object('day', weekday, 'periods', periods) "
            "ORDER BY weekday), '[]') FROM course_meetings(c.schedule_json)) AS schedule_json, "
            "o.color_hex "
            "FROM user_courses c "
            "LEFT JOIN user_course_overrides o "
            "  ON o.user_id = c.user_id AND o.user_course_id = c.id "
            "WHERE c.user_id = $1 AND c.semester = $2 "
            "AND c.enrollment_status = 'enrolled' "
            "ORDER BY c.course_no, c.id",
            uid, chosen,
        )
        course_nos = [r["course_no"] for r in rows if r["course_no"]]
        changes = (
            await conn.fetch(_CHANGES_SQL, chosen, course_nos, uid)
            if chosen == current and course_nos else []
        )
        await audit(conn, request, "user.view", user_id=uid)

    return {
        "terms": terms,
        "term": chosen,
        "current_term": current,
        "courses": [
            {
                "course_no": r["course_no"],
                "name": _plain_course_name(r["course_name"]),
                "classroom": r["classroom"],
                "color": r["color_hex"]
                or COURSE_PALETTE_LIGHT[_course_hash_index(r["course_no"] or "")],
                "schedule": _schedule(r["schedule_json"]),
            }
            for r in rows
        ],
        "changes": [dict(c) for c in changes],
    }


def _schedule(raw) -> list:
    """asyncpg hands JSONB back as text; a malformed upload or entry shows no meetings."""
    value = json.loads(raw) if isinstance(raw, str) else raw
    return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []


@router.get("/sync-events")
async def sync_events(
    request: Request,
    student_id: str = Query(..., min_length=1),
    limit: int = Query(default=100, ge=1, le=500),
    pool=Depends(get_pool),
):
    async with pool.acquire() as conn:
        user = await conn.fetchrow(
            "SELECT id FROM users WHERE student_id = $1", student_id_key(student_id)
        )
        if not user:
            return {"student_id": student_id, "found": False, "events": []}

        uid = user["id"]
        await audit(conn, request, "user.view", user_id=uid)

        student = await conn.fetchrow(
            "SELECT u.display_name, ("
            "  SELECT credential_status FROM external_accounts "
            "  WHERE user_id = u.id AND provider = 'ntust_sso' "
            "  ORDER BY updated_at DESC LIMIT 1"
            ") AS credential_status "
            "FROM users u WHERE u.id = $1",
            uid,
        )

        jobs = await conn.fetch(
            "SELECT id, job_type, status AS job_status, attempts, "
            "last_success_at, last_failure_at, last_error, run_after "
            "FROM sync_jobs WHERE user_id = $1 "
            "ORDER BY job_type",
            uid,
        )

        runs = await conn.fetch(
            "SELECT sr.id, sj.job_type, sr.started_at, sr.finished_at, "
            "sr.status, sr.fetched_count, sr.changed_count, sr.error, "
            "sr.metadata AS meta "
            "FROM sync_runs sr "
            "JOIN sync_jobs sj ON sj.id = sr.sync_job_id "
            "WHERE sr.user_id = $1 "
            "ORDER BY sr.started_at DESC LIMIT $2",
            uid, limit,
        )

        overrides = await conn.fetch(
            "SELECT ua.moodle_assignment_id, ua.title, "
            "o.local_status, o.updated_at "
            "FROM user_assignment_overrides o "
            "JOIN user_assignments ua ON ua.id = o.user_assignment_id "
            "WHERE o.user_id = $1 "
            "ORDER BY o.updated_at DESC LIMIT 50",
            uid,
        )

        devices = await conn.fetch(
            "SELECT id, client_device_id, platform, device_class, device_name, device_model, "
            "app_version, os_version, locale, last_seen_at, last_login_at, created_at, "
            "cloud_sync_enabled, sync_courses, sync_course_colors, sync_course_names, "
            "sync_assignments, sync_assignment_reminders, sync_live_activity, "
            "server_push_enabled, bulletin_push_enabled, deleted_at, "
            "EXISTS (SELECT 1 FROM device_push_tokens t "
            "  WHERE t.device_id = user_devices.id AND t.token_kind = 'standard' "
            "  AND t.status = 'active' "
            "  AND (t.expires_at IS NULL OR t.expires_at > now())) AS has_push_token "
            "FROM user_devices WHERE user_id = $1 "
            "ORDER BY last_seen_at DESC NULLS LAST",
            uid,
        )

        # The pushes a device's own write caused, whatever became of them.
        push_jobs = await conn.fetch(
            "SELECT pj.id, pj.scenario, pj.status, pj.attempts, pj.max_attempts, "
            "pj.fire_at, pj.sent_at, pj.last_error, pj.dedupe_key, pj.created_at, "
            "pj.payload->>'source_device_id' AS source_device_id "
            "FROM push_jobs pj "
            "WHERE pj.user_id = $1 AND pj.payload->>'source_device_id' IS NOT NULL "
            "ORDER BY pj.created_at DESC LIMIT 20",
            uid,
        )

        # Recent deliveries to every device, and all of those jobs' deliveries.
        push_deliveries = await conn.fetch(
            "SELECT pd.id, pd.push_job_id, pd.device_id, pd.provider, "
            "pd.status, pd.attempts, pd.max_attempts, pd.failure_code, "
            "pd.failure_message, pd.sent_at, pd.created_at, "
            "pj.channel, pj.scenario, pj.payload->>'kind' AS kind "
            "FROM push_deliveries pd "
            "JOIN push_jobs pj ON pj.id = pd.push_job_id "
            "WHERE pd.id IN ("
            "  (SELECT id FROM push_deliveries WHERE user_id = $1 "
            "   ORDER BY created_at DESC LIMIT 200) "
            "  UNION SELECT id FROM push_deliveries WHERE push_job_id = ANY($2::bigint[])"
            ") "
            "ORDER BY pd.created_at DESC",
            uid, [pj["id"] for pj in push_jobs],
        )

        # Everything still due to go out, soonest first, plus every usable
        # token on the account, so each device panel can say what the server
        # has planned for it. _push_queue holds the recipient rules.
        queued_rows = await conn.fetch(
            "SELECT pj.id, pj.channel, pj.scenario, pj.status, pj.device_id, "
            "pj.fire_at, pj.attempts, pj.max_attempts, pj.last_error, pj.payload "
            "FROM push_jobs pj "
            "WHERE pj.user_id = $1 AND pj.status IN ('pending', 'processing') "
            "ORDER BY pj.fire_at, pj.id LIMIT 300",
            uid,
        )
        # The 300 listed may fall short of the queue, which Clear queue says.
        queued_total = await conn.fetchval(
            "SELECT count(*) FROM push_jobs "
            "WHERE user_id = $1 AND status IN ('pending', 'processing')",
            uid,
        )
        tokens = await conn.fetch(
            "SELECT t.device_id, t.token_kind, t.scope_key "
            "FROM device_push_tokens t "
            "JOIN user_devices d ON d.id = t.device_id "
            "WHERE d.user_id = $1 AND t.status = 'active' "
            "AND (t.expires_at IS NULL OR t.expires_at > now())",
            uid,
        )

        topology = await conn.fetchrow(
            "SELECT "
            "  (SELECT current_revision FROM user_sync_state WHERE user_id = $1) AS revision, "
            "  (SELECT count(*) FROM user_courses WHERE user_id = $1) AS course_count, "
            "  (SELECT count(*) FROM user_course_tombstones WHERE user_id = $1) AS tombstone_count, "
            "  (SELECT courses_reset_at FROM users WHERE id = $1) AS courses_reset_at",
            uid,
        )

    device_rows = [dict(d) for d in devices]
    token_rows = [dict(t) for t in tokens]
    queued_jobs = []
    for row in queued_rows:
        job = dict(row)
        job["payload"] = payload_of(job["payload"])
        queued_jobs.append({
            "id": job["id"],
            "channel": job["channel"],
            "scenario": job["scenario"],
            "kind": job["payload"].get("kind"),
            "status": job["status"],
            "fire_at": job["fire_at"],
            "attempts": job["attempts"],
            "max_attempts": job["max_attempts"],
            "last_error": job["last_error"],
            **summary(job),
            "recipients": recipients(job, device_rows, token_rows),
        })

    return {
        "student_id": student_id,
        "found": True,
        "student": dict(student),
        "topology": {
            "revision": topology["revision"] or 0 if topology else 0,
            "course_count": topology["course_count"] or 0 if topology else 0,
            "tombstone_count": topology["tombstone_count"] or 0 if topology else 0,
            "courses_reset_at": str(topology["courses_reset_at"]) if topology and topology["courses_reset_at"] else None,
        },
        "jobs": [dict(j) for j in jobs],
        "runs": [dict(r) for r in runs],
        "overrides": [dict(o) for o in overrides],
        "devices": device_rows,
        "push_jobs": [dict(p) for p in push_jobs],
        "push_deliveries": [dict(d) for d in push_deliveries],
        "queued_jobs": queued_jobs,
        "queued_total": queued_total,
    }
COURSE_PALETTE_LIGHT = [
    "#FF6B6B", "#4ECDC4", "#45B7D1", "#F39C12", "#DDA0DD",
    "#2ECC71", "#E74C3C", "#3498DB", "#F7DC6F", "#9B59B6",
    "#1ABC9C", "#E67E22", "#85C1E9", "#D35400", "#27AE60",
    "#C0392B", "#8E44AD", "#16A085", "#F1C40F", "#2980B9",
]
COURSE_PALETTE_DARK = [
    "#994747", "#3A7A73", "#366D7D", "#916111", "#846284",
    "#267A4C", "#8A3329", "#265F83", "#948448", "#5E3E6E",
    "#13715E", "#8A5118", "#54748C", "#7E3700", "#1E693D",
    "#73281D", "#562D68", "#126150", "#91750F", "#1E4F6F",
]
def _course_hash_index(course_no: str) -> int:
    h = 0
    for c in course_no:
        h = (h * 31 + ord(c)) & 0x7FFFFFFF
    return h % len(COURSE_PALETTE_LIGHT)
_cn_cache: dict[str, str] = {}
_cn_cache_ts: dict[str, float] = {}
_CN_CACHE_TTL = 3600
def _fetch_single_course_name_sync(
    semester: str, lang: str, course_no: str,
) -> str | None:
    """Blocking fetch of one course name — meant to run in a thread."""
    import ssl
    import urllib.request
    import json as _json

    try:
        payload = _json.dumps({
            "Semester": semester,
            "CourseNo": course_no, "CourseName": "", "CourseTeacher": "",
            "Dimension": "", "CourseNotes": "", "CampusNotes": "",
            "ForeignLanguage": 0, "OnlyIntensive": 0, "OnlyGeneral": 0,
            "OnleyNTUST": 0, "OnlyMaster": 0, "OnlyUnderGraduate": 0,
            "OnlyNode": 0, "Language": lang,
        }).encode()
        req = urllib.request.Request(
            "https://querycourse.ntust.edu.tw/QueryCourse/api/courses",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            courses = _json.loads(resp.read())
        for c in courses:
            if c.get("CourseNo") == course_no:
                return c.get("CourseName")
    except Exception as e:
        logger.warning("course-name lookup failed %s/%s/%s: %s", semester, lang, course_no, e)
    return None
async def _course_names_for_nos(
    semester: str, lang: str, course_nos: list[str],
) -> dict[str, str]:
    """Fetch course names for specific course numbers, with per-entry cache."""
    now = time.monotonic()
    result: dict[str, str] = {}
    to_fetch: list[str] = []

    for no in course_nos:
        key = f"{semester}:{lang}:{no}"
        if key in _cn_cache and (now - _cn_cache_ts.get(key, 0)) < _CN_CACHE_TTL:
            result[no] = _cn_cache[key]
        else:
            to_fetch.append(no)

    if to_fetch:
        loop = asyncio.get_event_loop()
        names = await asyncio.gather(*(
            loop.run_in_executor(None, _fetch_single_course_name_sync, semester, lang, no)
            for no in to_fetch
        ))
        for no, name in zip(to_fetch, names):
            key = f"{semester}:{lang}:{no}"
            if name:
                _cn_cache[key] = name
                _cn_cache_ts[key] = now
                result[no] = name

    return result
# NTUST Moodle names a course "113.1【資工系】CS1011301 數位電子導論 Introduction
# to Digital Electronics" — term, owning unit, course number, then the name in
# both languages.
_MOODLE_NAME_SEMESTER = re.compile(r"^\s*(\d{3})\.(\d|H)")
_MOODLE_NAME_COURSE_NO = re.compile(r"】\s*(\S+)")


def _assignment_semester(course_name: str | None) -> str | None:
    """The term an assignment belongs to, read off its Moodle course name.

    Assignments have no term of their own to read: `user_assignments` has no
    semester column, its `user_course_id` FK is never populated by any client,
    and `course_no` arrives blank. The fullname prefix is the only term
    information that reaches the server, so it is what the portal groups on.
    Returns None rather than guessing when the name is not in that shape —
    those rows collect under an "Unknown" heading instead of being filed
    under someone else's term.
    """
    m = _MOODLE_NAME_SEMESTER.match(course_name or "")
    return f"{m.group(1)}{m.group(2)}" if m else None


def _assignment_course_no(course_name: str | None) -> str | None:
    """Course number out of the same name, for the blank `course_no` column."""
    m = _MOODLE_NAME_COURSE_NO.search(course_name or "")
    return m.group(1) if m else None


def _current_semester_prefix() -> str:
    """NTUST semester prefix: e.g. '1132' for 2024 spring semester.

    Only a presentation default — which term the portal opens on when the
    user has uploaded several. It must never filter the query: clients
    reconcile every semester against the backend (app-side
    `reconcileCourses`), so a term this guess does not name is still real
    data, and hiding it made the portal look like rows had been lost. The
    guess is also a third copy of the month heuristic the apps replaced
    with the server-driven `SemesterCatalog`, so it can disagree with the
    term rows were actually filed under.
    """
    now = datetime.now(UTC)
    roc_year = now.year - 1911
    if now.month >= 8:
        return f"{roc_year}1"
    elif now.month >= 2:
        return f"{roc_year - 1}2"
    else:
        return f"{roc_year - 1}1"


def _plain_course_name(name: str | None) -> str:
    """A Moodle course name without its term, unit and course number."""
    name = name or ""
    bracket_end = name.find("】")
    if bracket_end < 0:
        return name
    rest = name[bracket_end + 1:].strip()
    return rest.split(" ", 1)[-1] if " " in rest else rest


def _custom_names(raw: str | dict | None) -> dict | None:
    """The names an override renames its course to, from `custom_names`
    (text, as the pool has no JSONB codec). The backend keeps a cleared one
    as "" so the apps hear of the clear, and it is no name to show."""
    names = json.loads(raw) if isinstance(raw, str) else raw
    return {locale: name for locale, name in names.items() if name} if names else names


@router.get("/sync-courses")
async def sync_courses(
    request: Request,
    student_id: str = Query(..., min_length=1),
    pool=Depends(get_pool),
):
    async with pool.acquire() as conn:
        user = await conn.fetchrow(
            "SELECT id FROM users WHERE student_id = $1", student_id_key(student_id)
        )
        if not user:
            return {
                "courses": [], "semesters": [], "holiday_overrides": [],
                "settings_documents": [], "bulletin_subscriptions": [],
                "bulletin_state_counts": {"total": 0, "read": 0, "starred": 0, "hidden": 0},
                "bulletin_states": [], "course_skipped_dates": [],
            }

        uid = user["id"]
        await audit(conn, request, "user.view", user_id=uid)

        rows = await conn.fetch(
            "SELECT c.id, c.moodle_id, c.course_no, c.course_name, "
            "c.course_name_en, c.source, c.semester, "
            "c.updated_by_device_id, c.updated_at, "
            "o.color_hex, o.custom_names, "
            "o.color_hex_device_id "
            "FROM user_courses c "
            "LEFT JOIN user_course_overrides o "
            "  ON o.user_id = c.user_id AND o.user_course_id = c.id "
            "WHERE c.user_id = $1 "
            "ORDER BY c.semester DESC, c.course_name",
            uid,
        )

        tombstones = await conn.fetch(
            "SELECT course_key, course_no, semester, deleted_at, "
            "deleted_by_device_id "
            "FROM user_course_tombstones WHERE user_id = $1 "
            "ORDER BY deleted_at DESC",
            uid,
        )

        # Joined to the holiday so the operator reads a name and a date
        # range rather than an opaque id. Rows only exist for users with
        # cloud sync on — a sync-off device keeps the choice locally and
        # never writes here, which is why this tab can legitimately be
        # empty for a device that has the toggle set.
        holiday_rows = await conn.fetch(
            "SELECT o.holiday_id, o.notify, o.updated_at, "
            "h.name_zh, h.name_en, h.start_date, h.end_date "
            "FROM user_holiday_overrides o "
            "JOIN academic_holidays h ON h.id = o.holiday_id "
            "WHERE o.user_id = $1 "
            "ORDER BY h.start_date DESC",
            uid,
        )

        assignments = await conn.fetch(
            "SELECT a.id, a.moodle_assignment_id, a.course_no, "
            "a.course_name, a.title, a.due_at, a.moodle_url, "
            "a.provider_is_submitted, a.provider_grade "
            "FROM user_assignments a "
            "WHERE a.user_id = $1 AND a.deleted_at IS NULL "
            "ORDER BY a.due_at DESC NULLS LAST LIMIT 500",
            uid,
        )

        # The rest of what `/v3/sync/full` hands a client, so the panel can
        # show every section a device syncs, not only courses and
        # assignments -- plus bulletin subscriptions, which are per device
        # and outside TigerSync; the panel files each under its device.
        settings_rows = await conn.fetch(
            "SELECT namespace, schema_version, revision, document, "
            "updated_by_device_id, updated_at "
            "FROM user_settings_documents "
            "WHERE user_id = $1 AND deleted_at IS NULL "
            "ORDER BY namespace",
            uid,
        )

        subscriptions = await conn.fetch(
            "SELECT id, device_id, name, orgs, tags, mode, enabled, revision, "
            "updated_by_device_id, updated_at "
            "FROM user_bulletin_subscriptions "
            "WHERE user_id = $1 AND deleted_at IS NULL "
            "ORDER BY id",
            uid,
        )

        # A read-state row exists for nearly every bulletin the user has
        # opened, so read state is counted rather than listed; starred and
        # hidden are the deliberate choices worth reading row by row.
        state_counts = await conn.fetchrow(
            "SELECT count(*) AS total, "
            "count(*) FILTER (WHERE is_read) AS read, "
            "count(*) FILTER (WHERE is_starred) AS starred, "
            "count(*) FILTER (WHERE is_hidden) AS hidden "
            "FROM user_bulletin_states WHERE user_id = $1",
            uid,
        )
        marked_states = await conn.fetch(
            "SELECT s.bulletin_id, b.title, s.is_read, s.is_starred, "
            "s.is_hidden, s.updated_at "
            "FROM user_bulletin_states s "
            "JOIN bulletins b ON b.id = s.bulletin_id "
            "WHERE s.user_id = $1 AND (s.is_starred OR s.is_hidden) "
            "ORDER BY s.updated_at DESC LIMIT 200",
            uid,
        )

        skipped_dates = await conn.fetch(
            "SELECT d.id, d.skipped_on, d.reason, d.created_by_device_id, "
            "d.created_at, c.course_no, c.course_name, c.semester "
            "FROM user_course_skipped_dates d "
            "JOIN user_courses c ON c.id = d.user_course_id "
            "WHERE d.user_id = $1 AND d.deleted_at IS NULL "
            "ORDER BY d.skipped_on DESC",
            uid,
        )

    # Names resolve against the term the row is filed under — the
    # querycourse catalogue is keyed by semester, so looking 1131 course
    # numbers up under 1151 silently returns nothing and every older term
    # would fall back to the stored name.
    nos_by_semester: dict[str, set[str]] = {}
    for r in rows:
        if r["course_no"]:
            nos_by_semester.setdefault(r["semester"], set()).add(r["course_no"])

    semesters_present = sorted(nos_by_semester, reverse=True)
    lookups = await asyncio.gather(*(
        _course_names_for_nos(sem, lang, sorted(nos_by_semester[sem]))
        for sem in semesters_present
        for lang in ("zh", "en")
    ))
    zh_by_semester: dict[str, dict[str, str]] = {}
    en_by_semester: dict[str, dict[str, str]] = {}
    for i, sem in enumerate(semesters_present):
        zh_by_semester[sem] = lookups[i * 2]
        en_by_semester[sem] = lookups[i * 2 + 1]

    courses = []
    for r in rows:
        d = dict(r)
        course_no = d.get("course_no") or ""
        semester = d.get("semester") or ""
        zh_names = zh_by_semester.get(semester, {})
        en_names = en_by_semester.get(semester, {})
        zh_name = zh_names.get(course_no)
        d["course_name"] = zh_name or _plain_course_name(d.get("course_name"))
        en_name = en_names.get(course_no)
        if en_name:
            d["course_name_en"] = en_name
        d["custom_names"] = _custom_names(d.get("custom_names"))
        d["client_course_no"] = course_no
        idx = _course_hash_index(course_no)
        d["default_palette_index"] = idx
        d["default_color_light"] = COURSE_PALETTE_LIGHT[idx]
        d["default_color_dark"] = COURSE_PALETTE_DARK[idx]
        courses.append(d)

    # `semester` stays the term the UI opens on, for the existing client
    # field; `semesters` is the real list now that every term is uploaded.
    # The heuristic only wins if the user actually has rows for it.
    prefix = _current_semester_prefix()
    focus = prefix if prefix in nos_by_semester else (
        semesters_present[0] if semesters_present else prefix
    )
    all_semesters = sorted(
        {r["semester"] for r in rows} | {t["semester"] for t in tombstones},
        reverse=True,
    )

    holiday_overrides = [
        {
            "holiday_id": h["holiday_id"],
            "name_zh": h["name_zh"],
            "name_en": h["name_en"],
            "start_date": h["start_date"].isoformat(),
            "end_date": h["end_date"].isoformat(),
            "notify": h["notify"],
            "updated_at": h["updated_at"].isoformat() if h["updated_at"] else None,
        }
        for h in holiday_rows
    ]

    return {
        "semester": focus,
        "semesters": all_semesters,
        "holiday_overrides": holiday_overrides,
        "palette_light": COURSE_PALETTE_LIGHT,
        "palette_dark": COURSE_PALETTE_DARK,
        "courses": courses,
        "tombstones": [dict(t) for t in tombstones],
        "settings_documents": [
            {
                **dict(d),
                # No JSONB codec is registered on this pool, so asyncpg
                # hands the document back as text.
                "document": (
                    json.loads(d["document"])
                    if isinstance(d["document"], str)
                    else d["document"]
                ),
            }
            for d in settings_rows
        ],
        "bulletin_subscriptions": [dict(s) for s in subscriptions],
        "bulletin_state_counts": dict(state_counts),
        "bulletin_states": [dict(s) for s in marked_states],
        "course_skipped_dates": [dict(d) for d in skipped_dates],
        "assignments": [
            {
                **dict(a),
                "semester": _assignment_semester(a["course_name"]),
                "client_course_no": (
                    a["course_no"] or _assignment_course_no(a["course_name"])
                ),
            }
            for a in assignments
        ],
    }
