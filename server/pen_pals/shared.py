"""What a student's pen pal reads of them: the class table as course numbers
and colours, the clubs they subscribe to and their assignments.

All of it is what an app uploaded or Moodle returned, and it reaches another
student's screen and the school's course lookup. So each value is passed only
in a strict form, and each response is built from a fixed set of fields.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel, ConfigDict
from selectolax.lexbor import LexborHTMLParser
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server.academic_calendar.models import SemesterTerm
from server.auth.models import User, UserDevice
from server.auth.models.enums import UserStatus
from server.auth.switch_overrides import effective
from server.db import in_array
from server.pen_pals import pairings
from server.pen_pals.models import PenPalPairing
from server.push.reminders import ignored_courses, in_ignored_course
from server.sync.membership import REMOVE, tombstone_kind
from server.sync.models import (
    UserAssignment,
    UserAssignmentOverride,
    UserCourse,
    UserCourseOverride,
    UserCourseTombstone,
    UserSettingsDocument,
)
from server.sync.models.enums import AssignmentLocalStatus, CourseSource, EnrollmentStatus
from server.sync.withdrawn_courses import is_withdrawn

CLASS_TABLE, CLUBS, ASSIGNMENTS = "class_table", "clubs", "assignments"
KINDS = (CLASS_TABLE, CLUBS, ASSIGNMENTS)
#: The version of a read its caller would be refused.
UNREADABLE = "0"

#: The school's are 6 to 11 characters; longer is not a course number.
_COURSE_NO = re.compile(r"[A-Z0-9]{1,12}")
_COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")
_CLUB_ID = re.compile(r"0|[1-9][0-9]{0,8}")
_LEFT_OUT = (AssignmentLocalStatus.ignored.value, AssignmentLocalStatus.archived.value)


class SharedAssignment(BaseModel):
    """All of an assignment a pen pal reads. The grade, the grading status,
    the student's note, the Moodle link and the student's extension have no
    field here, so none can be added to a response by accident."""

    model_config = ConfigDict(extra="forbid")

    id: int
    semester: str
    course_no: str
    title: str
    due_at: datetime | None
    cutoff_at: datetime | None
    description: str
    done: bool


@dataclass
class ClassTable:
    body: dict
    #: The course rows the body lists, each as its term and course number.
    courses: dict[int, tuple[str, str]] = field(default_factory=dict)
    #: The term and course number of each course whose assignments the owner ignores.
    ignored: set[tuple[str, str]] = field(default_factory=set)


def version(body: dict | list) -> str:
    """A version of a response: it changes exactly when the response does."""
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32]


def _colour(value: object) -> str | None:
    return value if isinstance(value, str) and _COLOUR.fullmatch(value) else None


def _stamped(entry: dict, name: str) -> bool:
    """Whether the document's value has the time it was set beside it. The
    apps read one without as absent (tigerduck-app
    docs/decisions/0030-club-subscriptions-sync.md)."""
    try:
        datetime.fromisoformat(entry.get(f"{name}_at"))
    except (TypeError, ValueError):
        return False
    return True


def description_text(html: str | None) -> str:
    """An assignment's description as text: no image, no address of a link."""
    if not html:
        return ""
    tree = LexborHTMLParser(html)
    for node in tree.css("script, style, img"):
        node.decompose()
    return tree.body.text(separator="\n", strip=True) if tree.body is not None else ""


async def one_view(session: AsyncSession) -> None:
    """Starts a transaction that reads one state of the database throughout,
    so an ending or a switch turned off cannot fall between a read's checks
    and its data. Ends the request's transaction so far, which only read."""
    await session.commit()
    await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})


async def sharing(session: AsyncSession, user_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """Those of `user_ids` whose account is active and whose course sync is
    on. A pairing is paused unless both its students are among them."""
    rows = await session.scalars(
        select(User.id).where(
            in_array(User.id, user_ids),
            User.status == UserStatus.active.value,
            pairings.course_sync_on(User.id),
        )
    )
    return set(rows.all())


def refusal(pairing: PenPalPairing, viewer: uuid.UUID, shares: set[uuid.UUID], kind: str) -> str | None:
    """Why `viewer` may not read `kind` of their pen pal, in the order the
    routes answer: `paused`, `class_table_frozen`, `not_allowed`."""
    owner = pairing.other(viewer)
    if owner not in shares or viewer not in shares:
        return "paused"
    allowed = pairing.allowed_by(owner)
    # Assignments name courses, so they follow the class table.
    if kind != CLUBS and not allowed["live_class_table"]:
        return "class_table_frozen"
    if kind != CLASS_TABLE and not allowed[kind]:
        return "not_allowed"
    return None


async def class_tables(session: AsyncSession, owners: set[uuid.UUID]) -> dict[uuid.UUID, ClassTable]:
    """Each owner's class table as they see it: the courses they are enrolled
    in or added by hand, in a term the academic calendar lists, with a course
    number, and not hidden. A term with a course they withdrew from in the
    second round lists those apart, under `withdrawn`: a released app shows
    every course of `courses` as one they attend."""
    tables = {owner: ClassTable(body={"terms": []}) for owner in owners}
    if not owners:
        return tables
    terms = set((await session.scalars(select(SemesterTerm.code))).all())
    # A hidden course can be stored again beside the record of hiding it,
    # under its key or another: an offline device's upload, a first upload's
    # retry. So a record hides by key and by term and number. A removal takes
    # back a hand-add; the school's row beside it shows, as in the owner's
    # own snapshot (`routes/sync/snapshot.py`).
    hidden: set[tuple] = set()
    removed: set[tuple] = set()
    for t in await session.scalars(
        select(UserCourseTombstone).where(in_array(UserCourseTombstone.user_id, owners))
    ):
        names = removed if tombstone_kind(t) == REMOVE else hidden
        names.add((t.user_id, t.course_key))
        if t.course_no:
            names.add((t.user_id, t.semester, t.course_no))
    rows = await session.execute(
        select(UserCourse, UserCourseOverride.color_hex, UserCourseOverride.ignore_assignments)
        .outerjoin(UserCourseOverride, UserCourseOverride.user_course_id == UserCourse.id)
        .where(in_array(UserCourse.user_id, owners))
        .order_by(UserCourse.id)
    )
    colours: dict[uuid.UUID, dict[tuple[str, str], str | None]] = defaultdict(dict)
    left: dict[uuid.UUID, dict[tuple[str, str], str | None]] = defaultdict(dict)
    for course, colour, ignores in rows:
        number = course.course_no
        if not number:
            continue
        if ignores:
            # Whichever of a course's rows holds the setting.
            tables[course.user_id].ignored.add((course.semester, number))
        names = {(course.user_id, course.course_key), (course.user_id, course.semester, number)}
        withdrawn = is_withdrawn(course)
        if (
            (course.enrollment_status != EnrollmentStatus.enrolled.value and not withdrawn)
            or course.semester not in terms
            or not _COURSE_NO.fullmatch(number)
            or names & hidden
            or (course.source == CourseSource.user_added.value and names & removed)
        ):
            continue
        listed = (left if withdrawn else colours)[course.user_id]
        listed[(course.semester, number)] = listed.get((course.semester, number)) or _colour(colour)
        if not withdrawn:
            tables[course.user_id].courses[course.id] = (course.semester, number)
    for owner in colours.keys() | left.keys():
        by_term: dict[str, dict] = {}
        for (semester, number), colour in sorted(colours[owner].items()):
            term = by_term.setdefault(semester, {"semester": semester, "courses": []})
            term["courses"].append({"course_no": number, "color": colour})
        for (semester, number), colour in sorted(left[owner].items()):
            # Another row of the same course may be one they take.
            if (semester, number) not in colours[owner]:
                term = by_term.setdefault(semester, {"semester": semester, "courses": []})
                term.setdefault("withdrawn", []).append({"course_no": number, "color": colour})
        tables[owner].body = {"terms": [by_term[semester] for semester in sorted(by_term)]}
    return tables


def _clubs(document: object) -> dict:
    listed = document.get("clubs") if isinstance(document, dict) else None
    found: dict[int, str | None] = {}
    for key, entry in listed.items() if isinstance(listed, dict) else ():
        if (
            _CLUB_ID.fullmatch(key)
            and isinstance(entry, dict)
            and entry.get("subscribed") is True
            and _stamped(entry, "subscribed")
        ):
            found[int(key)] = _colour(entry.get("color")) if _stamped(entry, "color") else None
    return {"clubs": [{"id": club, "color": colour} for club, colour in sorted(found.items())]}


async def clubs(session: AsyncSession, owners: set[uuid.UUID]) -> dict[uuid.UUID, dict]:
    """The clubs each owner subscribes to, from their `club_subscriptions`
    settings document, which an app writes."""
    found = {owner: _clubs(None) for owner in owners}
    if owners:
        rows = await session.execute(
            select(UserSettingsDocument.user_id, UserSettingsDocument.document).where(
                in_array(UserSettingsDocument.user_id, owners),
                UserSettingsDocument.namespace == "club_subscriptions",
                UserSettingsDocument.deleted_at.is_(None),
            )
        )
        for owner, document in rows:
            found[owner] = _clubs(document)
    return found


async def assignments(
    session: AsyncSession, tables: dict[uuid.UUID, ClassTable], now: datetime
) -> dict[uuid.UUID, dict]:
    """Each owner's assignments of the courses on their class table, with the
    text and the times of the backend's own Moodle read. Empty unless one of
    the owner's devices syncs assignments: the backend keeps the rows for
    reminders after that sync is turned off."""
    listed: dict[uuid.UUID, list[dict]] = {owner: [] for owner in tables}
    if not tables:
        return {}
    syncing = set(
        (
            await session.scalars(
                select(UserDevice.user_id).where(
                    in_array(UserDevice.user_id, set(tables)),
                    UserDevice.deleted_at.is_(None),
                    effective("cloud_sync"),
                    UserDevice.sync_assignments.is_(True),
                )
            )
        ).all()
    )
    if syncing:
        ignored = await ignored_courses(session, syncing, now)
        rows = await session.execute(
            select(UserAssignment, UserAssignmentOverride.local_status)
            .outerjoin(UserAssignmentOverride, UserAssignmentOverride.user_assignment_id == UserAssignment.id)
            .where(
                in_array(UserAssignment.user_id, syncing),
                UserAssignment.deleted_at.is_(None),
                UserAssignment.moodle_read_at.is_not(None),
            )
            .order_by(UserAssignment.moodle_assignment_id, UserAssignment.id)
        )
        for row, mark in rows:
            table = tables[row.user_id]
            course = table.courses.get(row.user_course_id)
            if (
                course is None
                or mark in _LEFT_OUT
                # Ignored too, in the apps that no longer have this mark, until it is handed in.
                or (mark == AssignmentLocalStatus.locally_completed.value and not row.provider_is_submitted)
                # The setting as the reminders read it, and the course's own.
                or in_ignored_course(row, ignored)
                or course in table.ignored
            ):
                continue
            listed[row.user_id].append(
                SharedAssignment(
                    id=row.moodle_assignment_id,
                    semester=course[0],
                    course_no=course[1],
                    title=row.title,
                    due_at=row.moodle_due_at,
                    cutoff_at=row.moodle_cutoff_at,
                    description=description_text(row.intro_html),
                    done=bool(row.provider_is_submitted),
                ).model_dump(mode="json")
            )
    return {owner: {"assignments": found} for owner, found in listed.items()}


async def bodies(
    session: AsyncSession, wanted: dict[str, set[uuid.UUID]], now: datetime
) -> dict[str, dict[uuid.UUID, dict]]:
    """The response of each kind for the owners `wanted` names under it."""
    with_assignments = wanted.get(ASSIGNMENTS, set())
    tables = await class_tables(session, wanted.get(CLASS_TABLE, set()) | with_assignments)
    return {
        CLASS_TABLE: {owner: table.body for owner, table in tables.items()},
        CLUBS: await clubs(session, wanted.get(CLUBS, set())),
        ASSIGNMENTS: await assignments(session, {o: tables[o] for o in with_assignments}, now),
    }


async def pairing_of(session: AsyncSession, viewer: uuid.UUID, pairing_id: uuid.UUID) -> PenPalPairing | None:
    """The viewer's pairing under this id."""
    return await session.scalar(
        select(PenPalPairing).where(PenPalPairing.id == pairing_id, pairings.of(viewer))
    )


async def listed(session: AsyncSession, viewer: uuid.UUID, now: datetime) -> list[dict]:
    """The viewer's pen pals, oldest pairing first, each with whether the
    pairing is paused and by whom, and the version of each read as the
    viewer would get it now."""
    rows = (
        await session.execute(
            pairings.with_other(viewer).order_by(PenPalPairing.paired_at, PenPalPairing.id)
        )
    ).all()
    shares = await sharing(session, {viewer} | {other.id for _, other in rows})
    wanted: dict[str, set[uuid.UUID]] = {kind: set() for kind in KINDS}
    for pairing, other in rows:
        for kind in KINDS:
            if refusal(pairing, viewer, shares, kind) is None:
                wanted[kind].add(other.id)
    read = await bodies(session, wanted, now)
    found = []
    for pairing, other in rows:
        causes = [who for who, user in (("me", viewer), ("them", other.id)) if user not in shares]
        found.append(
            {
                **pairings.pen_pal(pairing, viewer, other),
                "paused": bool(causes),
                "paused_by": "both" if len(causes) == 2 else causes[0] if causes else None,
                "versions": {
                    kind: version(read[kind][other.id]) if other.id in wanted[kind] else UNREADABLE
                    for kind in KINDS
                },
            }
        )
    return found
