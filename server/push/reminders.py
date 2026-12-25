"""Phase 4a: generate assignment due-date reminder push_jobs.

Scan-based (default every 300s): eligible = not deleted, not submitted,
listed by the iPhone app in the current term (`_listed_in`),
local_status not in (locally_completed/ignored/archived), not in a course
whose assignments the user ignores (`ignored_courses`), due within the
scan window, the user's `notification` settings document has
assignments enabled (no document → enabled with the server default
offsets), and the user has a device the pipeline would deliver the
reminder to (`_users_with_a_recipient`). One push_job per (assignment,
offset) with the due-date epoch embedded in the dedupe key —
`ux_push_jobs_dedupe_active` also covers sent states (security fix 1.2),
so a due-date change must mint a NEW key; the scan cancels pending jobs
whose key is no longer valid (due changed, assignment completed/ignored/
deleted, its course's assignments ignored, reminders disabled, or no
device left to receive them).

A key stays valid even after its fire time has passed (the pipeline is
about to deliver it) — only keys that no longer correspond to an
eligible (assignment, offset, due) tuple are cancelled.

`wake_at_due_times` asks the app to run once a reminder's due time has
passed, so it removes the reminder from Notification Center.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import (
    ColumnElement,
    Float,
    and_,
    func,
    literal,
    literal_column,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.academic_calendar.terms import current_term_code
from server.auth.models import (
    PUSH_JOB_FINISHED_WHERE,
    PUSH_JOB_PENDING_WHERE,
    REMINDER_DUE_EPOCH,
    SENT_REMINDER_WHERE,
    DevicePushToken,
    PushJob,
    PushJobStatus,
    PushTokenKind,
    UserDevice,
)
from server.config import Settings
from server.db import INSERT_CHUNK_ROWS, in_array, session_scope
from server.push.client_versions import schedules_reminders_locally
from server.push.notification_copy import has_reminder_copy_inputs
from server.push.sync_trigger import enqueue_sync_trigger
from server.sync.models import (
    UserAssignment,
    UserAssignmentOverride,
    UserCourse,
    UserCourseOverride,
    UserSettingsDocument,
)
from server.sync.models.enums import EnrollmentStatus
from server.syncjobs.assignments import course_nos, moodle_semester
from server.syncjobs.models import UserMoodleCourse

logger = structlog.get_logger(__name__)

EXCLUDED_LOCAL_STATUSES = {"locally_completed", "ignored", "archived"}
CHANNEL = "assignment"

#: A due time passed longer ago than this gets no wake; the app also clears
#: expired reminders whenever it comes to the foreground.
DUE_WAKE_MISSED = timedelta(hours=1)

#: More reminders per assignment than the apps offer to choose from.
MAX_OFFSETS = 24

#: Reminders a scan keeps for one student, the soonest due first, in all and in one hour.
#: Each one's send can ask Moodle, through the one address every student's requests share.
#: The most any student has had is 90 in a week and 27 in an hour.
MAX_REMINDERS = 400
MAX_REMINDERS_AN_HOUR = 60

# Marks a sent reminder whose due time has had its wake.
_DUE_WAKE_MARK = "due_wake"

# "TD_WAKE"
_DUE_WAKE_LOCK_KEY = 0x54445F57414B45


async def file_jobs(session: AsyncSession, rows: list[dict]) -> int:
    """Insert `rows` into push_jobs, leaving out a dedupe key already
    filed, and return how many it inserted. Both reminder scans file
    through this, `INSERT_CHUNK_ROWS` at a time: a job row binds 11
    parameters."""
    created = 0
    for start in range(0, len(rows), INSERT_CHUNK_ROWS):
        result = await session.execute(
            pg_insert(PushJob)
            .values(rows[start : start + INSERT_CHUNK_ROWS])
            .on_conflict_do_nothing()
        )
        created += result.rowcount or 0
    return created


def _fmt_offset(hours: float) -> str:
    return f"{hours:g}"


def reminder_key_prefix(moodle_assignment_id: int) -> str:
    """What every reminder dedupe key for this assignment starts with,
    whatever its offset and due date.

    `push/submission_cancel.py` cancels an assignment's pending reminders
    by this prefix once it is submitted, and `_dedupe_key` is built on it,
    so the two cannot drift apart. It ends after `reminder_`, past the
    delimiter that closes the id, so assignment 12's prefix never matches
    a key of assignment 123.
    """
    return f"assignment:moodle:{moodle_assignment_id}:reminder_"


def _dedupe_key(moodle_assignment_id: int, offset: float, due_epoch: int) -> str:
    return (
        f"{reminder_key_prefix(moodle_assignment_id)}"
        f"{_fmt_offset(offset)}h:{due_epoch}"
    )


async def _notification_prefs(
    session: AsyncSession, user_ids: set[uuid.UUID], settings: Settings
) -> dict[uuid.UUID, tuple[bool, list[float]]]:
    """user_id → (enabled, offsets). Missing document → server defaults."""
    docs = (
        (
            await session.execute(
                select(UserSettingsDocument).where(
                    in_array(UserSettingsDocument.user_id, user_ids),
                    UserSettingsDocument.namespace == "notification",
                    UserSettingsDocument.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    default = (True, list(settings.assignment_reminder_default_offsets_hours))
    prefs: dict[uuid.UUID, tuple[bool, list[float]]] = dict.fromkeys(
        user_ids, default
    )
    for doc in docs:
        section = (doc.document or {}).get("assignments")
        if not isinstance(section, dict):
            section = {}
        # Absent means on; anything but a JSON boolean is malformed and counts
        # as off (#104).
        enabled = section.get("enabled", True) is True
        # The scan covers every user in one transaction, so no user's document may fail it or
        # multiply its rows. An offset past the window could never fire.
        window = settings.assignment_reminder_window_hours
        offsets = {h for h in _offsets_hours(section, default[1]) if h <= window}
        prefs[doc.user_id] = (enabled, sorted(offsets)[:MAX_OFFSETS])
    return prefs


def _offsets_hours(section: dict, default: list[float]) -> list[float]:
    """The section's reminder offsets, in hours.

    Spec §4.6: `reminder_offsets_minutes` is the complete, authoritative
    set -- sub-hour offsets included -- whenever the document carries it,
    and an empty list there means the user turned every offset off.
    `reminder_offsets_hours` (whole hours only) is read only when it does
    not, which is all a client older than 2.1.0 writes. A value that is not
    a list counts as not carrying the field; for `null` that is also what
    the iOS reader (`NotificationSettingsSync.resolveOffsets`) does. Both
    lists drop elements that are not numbers a clock can use.
    """
    minutes = section.get("reminder_offsets_minutes")
    if isinstance(minutes, list):
        return [value / 60 for value in _numbers(minutes)]
    hours = section.get("reminder_offsets_hours")
    if isinstance(hours, list):
        return _numbers(hours)
    return default


def _numbers(raw: list) -> list[float]:
    return [
        float(value)
        for value in raw
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        # Compared before `float()`, which raises on an integer past its range.
        and 0 <= value <= 1_000_000
    ]


async def ignored_courses(
    session: AsyncSession, user_ids: set[uuid.UUID], now: datetime
) -> dict[uuid.UUID, tuple[set[int], set[str]]]:
    """user_id → (numeric Moodle course ids, course numbers) of the courses
    whose assignments the user ignores (`ignore_assignments`).

    The server fetches assignments itself and keys them by the numeric
    course id, which the override holds once a client has sent it. A row a
    client uploaded is a placeholder with course id 0 that carries the
    course number instead, so only placeholders are matched by number.
    An id names one term's course, but a number recurs in every term the
    course is offered and a placeholder carries no term. So numbers come
    only from courses of the term both apps apply the setting in
    (`current_term_code`); with no term published, from every term.
    """
    ignored: dict[uuid.UUID, tuple[set[int], set[str]]] = {}
    if not user_ids:
        return ignored
    term = await current_term_code(session, now)
    rows = await session.execute(
        select(
            UserCourseOverride.user_id,
            UserCourseOverride.moodle_course_id,
            UserCourse.course_no,
            UserCourse.semester,
        )
        .join(UserCourse, UserCourse.id == UserCourseOverride.user_course_id)
        .where(
            in_array(UserCourseOverride.user_id, user_ids),
            UserCourseOverride.ignore_assignments.is_(True),
        )
    )
    for user_id, moodle_course_id, course_no, semester in rows:
        course_ids, course_nos = ignored.setdefault(user_id, (set(), set()))
        if moodle_course_id is not None:
            course_ids.add(moodle_course_id)
        if course_no and (term is None or semester == term):
            course_nos.add(course_no)
    await _add_dropped(session, user_ids, term, ignored)
    return ignored


async def _add_dropped(
    session: AsyncSession,
    user_ids: set[uuid.UUID],
    term: str | None,
    ignored: dict[uuid.UUID, tuple[set[int], set[str]]],
) -> None:
    """Adds the term's courses the users dropped, whose work they no longer
    hand in, or every term's with no term published.
    Moodle keeps a course withdrawn from in the second round, so its
    course is found by any number it is listed under (`course_nos`) and its
    term, or the term its assignments are linked to when the teacher goes
    on with an earlier term's. Not one the user takes as well, under a row
    added by hand or another of those numbers."""
    def courses_where(users: set[uuid.UUID], status: EnrollmentStatus):
        return select(UserCourse.user_id, UserCourse.semester, UserCourse.course_no).where(
            in_array(UserCourse.user_id, users),
            UserCourse.course_no.is_not(None),
            UserCourse.enrollment_status == status.value,
            *([] if term is None else [UserCourse.semester == term]),
        )

    dropped = {tuple(row) for row in await session.execute(courses_where(user_ids, EnrollmentStatus.dropped))}
    if not dropped:
        return
    taken = {
        tuple(row) for row in await session.execute(
            courses_where({user_id for user_id, _, _ in dropped}, EnrollmentStatus.enrolled)
        )
    }
    left: dict[uuid.UUID, set[tuple[str, str]]] = {}
    for user_id, semester, course_no in dropped - taken:
        left.setdefault(user_id, set()).add((semester, course_no))
    rows = await session.execute(
        select(
            UserMoodleCourse.user_id, UserMoodleCourse.moodle_course_id,
            UserMoodleCourse.idnumber, UserMoodleCourse.full_name,
        )
        .where(in_array(UserMoodleCourse.user_id, set(left)))
    )
    linked: dict[tuple[uuid.UUID, int], set[str]] = {}
    for user_id, moodle_course_id, semester in await session.execute(
        select(UserAssignment.user_id, UserAssignment.moodle_course_id, UserCourse.semester)
        .distinct()
        .join(UserCourse, UserCourse.id == UserAssignment.user_course_id)
        .where(
            in_array(UserAssignment.user_id, set(left)),
            UserCourse.enrollment_status == EnrollmentStatus.dropped.value,
        )
    ):
        linked.setdefault((user_id, moodle_course_id), set()).add(semester)
    moodle = [
        (user_id, moodle_course_id, {
            (semester, no)
            for semester in {moodle_semester(idnumber), *linked.get((user_id, moodle_course_id), ())}
            for no in course_nos(idnumber, full_name)
        })
        for user_id, moodle_course_id, idnumber, full_name in rows
    ]
    for user_id, _, listed in moodle:
        if any((user_id, *course) in taken for course in listed):
            left[user_id] -= listed
    for user_id, moodle_course_id, listed in moodle:
        if listed & left[user_id]:
            ignored.setdefault(user_id, (set(), set()))[0].add(moodle_course_id)
    for user_id, courses in left.items():
        if courses:
            ignored.setdefault(user_id, (set(), set()))[1].update(no for _, no in courses)


def in_ignored_course(
    assignment: UserAssignment,
    ignored: dict[uuid.UUID, tuple[set[int], set[str]]],
) -> bool:
    course_ids, course_nos = ignored.get(assignment.user_id, (set(), set()))
    if assignment.moodle_course_id in course_ids:
        return True
    return assignment.moodle_course_id == 0 and assignment.course_no in course_nos


def _listed_in(term: str | None) -> ColumnElement[bool]:
    """Whether the iPhone app lists an assignment in `term`, the current one.

    A row no fetch has classified (`moodle_semester` NULL), an app's upload
    or one from before the column, counts as listed until the user's next
    sync. A classified row counts when its Moodle course is of the term or
    the sync linked it to the term's class-table course
    (`syncjobs/assignments.listed_courses`); without a term, none does.
    """
    unclassified = UserAssignment.moodle_semester.is_(None)
    if term is None:
        return unclassified
    return or_(
        unclassified,
        UserAssignment.moodle_semester == term,
        UserCourse.semester == term,
    )


async def _users_with_a_recipient(
    session: AsyncSession,
    user_ids: set[uuid.UUID],
    now: datetime,
    *,
    token_required: bool = True,
) -> set[uuid.UUID]:
    """The users among `user_ids` with at least one device the pipeline
    would deliver an assignment reminder to. With `token_required=False`,
    a device that passes every condition but the token.

    The pipeline's `recipient_rules` for this channel: an iPhone or iPad with
    both sync switches on and an active standard token, and an app new enough
    not to schedule its own reminders. The pipeline
    checks them again at send time and stays the authority, since a device
    can change before the fire time; this only keeps the scan from filing
    jobs nothing could receive. Every Android-only account is one (Android
    arms these reminders itself), as is every iPhone still on a build that
    schedules its own. Filed anyway, each reminder would settle as
    `failed`/`no_active_tokens` once due, a failed row per reminder.
    """
    if not user_ids:
        return set()
    # The pipeline imports this module.
    from server.push.pipeline import recipient_conditions

    query = select(
        UserDevice.user_id, UserDevice.platform, UserDevice.app_version
    ).where(
        in_array(UserDevice.user_id, user_ids),
        *recipient_conditions(
            CHANNEL, None, PushTokenKind.standard.value, now, token=token_required
        ),
    )
    if token_required:
        query = query.join(DevicePushToken, DevicePushToken.device_id == UserDevice.id)
    rows = (await session.execute(query)).all()
    # The version gate stays in Python, as in the pipeline: app_version is
    # VARCHAR, and "2.10.0" sorts below "2.9.0" as a string.
    return {
        user_id
        for user_id, platform, app_version in rows
        if not schedules_reminders_locally(platform, app_version)
    }


async def scan_assignment_reminders(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> int:
    """One scan pass. Returns the number of push_jobs created."""
    now = datetime.now(UTC)
    window_end = now + timedelta(hours=settings.assignment_reminder_window_hours)
    created = 0
    cancelled = 0
    upgraded = 0

    async with session_scope(session_factory) as session:
        term = await current_term_code(session, now)
        rows = (
            await session.execute(
                select(UserAssignment, UserAssignmentOverride)
                .outerjoin(
                    UserAssignmentOverride,
                    UserAssignmentOverride.user_assignment_id == UserAssignment.id,
                )
                .outerjoin(UserCourse, UserCourse.id == UserAssignment.user_course_id)
                .where(
                    _listed_in(term),
                    UserAssignment.deleted_at.is_(None),
                    UserAssignment.provider_is_submitted.is_(False),
                    UserAssignment.due_at.is_not(None),
                    UserAssignment.due_at > now,
                    UserAssignment.due_at <= window_end,
                )
                .order_by(UserAssignment.due_at, UserAssignment.id)
            )
        ).all()

        not_marked = [
            assignment
            for assignment, override in rows
            if override is None
            or override.local_status not in EXCLUDED_LOCAL_STATUSES
        ]
        ignored = await ignored_courses(
            session, {a.user_id for a in not_marked}, now
        )
        eligible = [a for a in not_marked if not in_ignored_course(a, ignored)]
        user_ids = {a.user_id for a in eligible}

        # Pending reminder jobs of EVERY user — also covers users whose
        # last eligible assignment just got submitted/deleted. The set is
        # bounded by outstanding (not yet fired) reminders, which the
        # cancellation pass must examine anyway. SKIP LOCKED: a row the
        # pipeline is concurrently claiming must not be cancelled here —
        # the scan would overwrite its `processing` status after the
        # claim commits and silently drop the notification.
        pending_jobs = (
            (
                await session.execute(
                    select(PushJob)
                    .where(
                        PushJob.channel == CHANNEL,
                        PUSH_JOB_PENDING_WHERE,
                    )
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )
        user_ids |= {j.user_id for j in pending_jobs}
        if not user_ids:
            return 0

        prefs = await _notification_prefs(session, user_ids, settings)
        eligible_users = {a.user_id for a in eligible}
        reachable = await _users_with_a_recipient(session, eligible_users, now)
        # A device that would get the reminder but has no usable token
        # right now: APNs dropped it, or the app has not registered a new
        # one yet. Nothing new is filed for these users, but their filed
        # reminders stay. Cancelled, one due before the next scan was gone
        # for good even when the app registered a token in time, since a
        # scan only files future jobs. Still unreachable when due, it fails
        # as `no_active_tokens`.
        awaiting_token = await _users_with_a_recipient(
            session, eligible_users - reachable, now, token_required=False
        )

        # Scoped by user: dedupe_key alone is NOT globally unique (the
        # push_jobs index is (user_id, dedupe_key)) — two users sharing a
        # Moodle assignment produce the same key string, and user A's
        # still-eligible key must not keep user B's stale job alive.
        valid_keys: set[tuple[uuid.UUID, str]] = set()
        values: list[dict] = []
        this_hour = now.replace(minute=0, second=0, microsecond=0)
        came_due = PushJob.fire_at.between(this_hour, now)
        due = await session.execute(
            select(PushJob.user_id, func.count())
            .where(
                PushJob.channel == CHANNEL,
                # Cancelled after its time, it was tried and may have asked Moodle.
                or_(PushJob.cancelled_at.is_(None), PushJob.cancelled_at >= PushJob.fire_at),
                came_due,
                # Each arm names its status as an index of push_jobs does, to be read by it.
                or_(
                    and_(PUSH_JOB_PENDING_WHERE, came_due),
                    text("status = 'processing'"),
                    and_(PUSH_JOB_FINISHED_WHERE, PushJob.updated_at >= this_hour),
                ),
            )
            .group_by(PushJob.user_id)
        )
        # What came due earlier this hour counts toward the hour as well.
        kept = Counter[tuple[uuid.UUID, datetime | None]](
            {(user_id, this_hour): jobs for user_id, jobs in due}
        )
        for assignment in eligible:
            enabled, offsets = prefs[assignment.user_id]
            # No device could ever receive it (Android only, sync or
            # reminders switched off, an app that arms its own, signed
            # out). Its pending jobs drop out of valid_keys and are
            # cancelled below, as when reminders are switched off, and are
            # filed again once a device can.
            if not enabled or (
                assignment.user_id not in reachable
                and assignment.user_id not in awaiting_token
            ):
                continue
            due_epoch = int(assignment.due_at.timestamp())
            for offset in offsets:
                fire_at = assignment.due_at - timedelta(hours=offset)
                key = _dedupe_key(
                    assignment.moodle_assignment_id, offset, due_epoch
                )
                # Valid even when fire_at has passed — an already-due
                # pending job must not be cancelled mid-delivery.
                if fire_at <= now:
                    valid_keys.add((assignment.user_id, key))
                    continue
                in_all = (assignment.user_id, None)
                in_hour = (assignment.user_id, fire_at.replace(minute=0, second=0, microsecond=0))
                if kept[in_all] >= MAX_REMINDERS or kept[in_hour] >= MAX_REMINDERS_AN_HOUR:
                    continue
                kept.update((in_all, in_hour))
                valid_keys.add((assignment.user_id, key))
                values.append(
                    {
                        "user_id": assignment.user_id,
                        "dedupe_key": key,
                        "channel": CHANNEL,
                        "scenario": f"reminder_{_fmt_offset(offset)}h",
                        "fire_at": fire_at,
                        "payload": {
                            "kind": "assignment_reminder",
                            # Copy inputs, not copy: the title and body are
                            # written per recipient at send time, in each
                            # device's language (`push/notification_copy.py`).
                            "assignment_title": assignment.title,
                            "course_name": assignment.course_name,
                            "moodle_assignment_id": assignment.moodle_assignment_id,
                            "moodle_course_id": assignment.moodle_course_id,
                            "due_at": assignment.due_at.isoformat(),
                            "due_epoch": due_epoch,
                            # No moodle_url: client-uploaded URLs are
                            # untrusted (could embed session params); the
                            # client deep-links from the moodle ids.
                            "offset_hours": offset,
                        },
                    }
                )

        # Filed only where a device can receive it now. `values` still
        # holds the waiting users' reminders, for the payload upgrade below.
        to_file = [value for value in values if value["user_id"] in reachable]
        created = await file_jobs(session, to_file)

        # A job filed before copy moved to send time holds a finished
        # Chinese title and body instead of the copy inputs, and the insert
        # above leaves it alone (same key). Each one still waiting gets the
        # payload it would be filed with today, so it too goes out in its
        # recipient's language. One already due has no entry here and goes
        # out as filed.
        fresh_payloads = {
            (value["user_id"], value["dedupe_key"]): value["payload"]
            for value in values
        }
        for job in pending_jobs:
            key = (job.user_id, job.dedupe_key)
            if key not in valid_keys:
                job.status = PushJobStatus.cancelled.value
                job.cancelled_at = now
                cancelled += 1
            elif key in fresh_payloads and not has_reminder_copy_inputs(
                job.payload or {}
            ):
                job.payload = dict(fresh_payloads[key])
                upgraded += 1

    if created or cancelled or upgraded:
        logger.info(
            "push.reminders.scan",
            created=created,
            cancelled=cancelled,
            upgraded=upgraded,
        )
    return created


async def wake_at_due_times(
    session_factory: async_sessionmaker[AsyncSession],
) -> int:
    """Ask the devices of each user sent an assignment reminder to sync once
    the reminder's due time has passed, so the app runs and removes it: iOS
    cannot expire a delivered notification by itself. Returns how many
    users and due times got a sync trigger.

    One trigger per user and due time, however many assignments share it
    and reminders went out, and only when a delivery of one was sent: a
    reminder settled as `sent` or `partial_failed`. Each counted reminder is
    marked in the transaction that files or rides the trigger, and passes
    take turns on an advisory lock, so a rerun or an overlapping pass never
    files a second. The trigger goes through `enqueue_sync_trigger`, which
    keeps 20 minutes between a user's triggers; filed only after the due
    time, it never holds back the syncs before it. A due time missed by
    more than `DUE_WAKE_MISSED` is skipped.

    A user with no device left that takes the reminder
    (`_users_with_a_recipient`: TigerSync or reminders off since, signed
    out) gets none, since the trigger would only settle as failed; the due
    time stays unmarked, so a device back within the hour is still woken.
    """
    now = datetime.now(UTC)
    due_epoch = literal_column(REMINDER_DUE_EPOCH, Float)
    async with session_scope(session_factory) as session:
        await session.execute(select(func.pg_advisory_xact_lock(_DUE_WAKE_LOCK_KEY)))
        rows = await session.execute(
            select(
                PushJob.id,
                PushJob.user_id,
                due_epoch,
                PushJob.payload.has_key(_DUE_WAKE_MARK),
            ).where(
                SENT_REMINDER_WHERE,
                due_epoch > (now - DUE_WAKE_MISSED).timestamp(),
                due_epoch <= now.timestamp(),
            )
        )
        reminders: dict[tuple[uuid.UUID, float], list[int]] = {}
        woken: set[tuple[uuid.UUID, float]] = set()
        for job_id, user_id, due, marked in rows:
            reminders.setdefault((user_id, due), []).append(job_id)
            if marked:
                woken.add((user_id, due))
        to_wake = [key for key in reminders if key not in woken]
        reachable = await _users_with_a_recipient(
            session, {user_id for user_id, _ in to_wake}, now
        )
        to_wake = [key for key in to_wake if key[0] in reachable]
        if not to_wake:
            return 0
        for user_id, _ in to_wake:
            await enqueue_sync_trigger(session, user_id)
        counted = [job_id for key in to_wake for job_id in reminders[key]]
        await session.execute(
            update(PushJob)
            .where(in_array(PushJob.id, counted))
            .values(
                payload=PushJob.payload.op("||")(
                    literal({_DUE_WAKE_MARK: True}, JSONB)
                )
            )
        )
    logger.info("push.reminders.due_wake", woken=len(to_wake))
    return len(to_wake)
