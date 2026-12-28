"""ORM models for the academic calendar.

Tables
------
* `semester_terms` — one row per term the school has published, keyed by the
  same 4-character code the rest of the system already files courses under
  (`user_courses.semester`, e.g. "1151", "115H"). Carries the first and last
  day of classes, which the apps previously hardcoded.
* `academic_holidays` — named date ranges on which classes do not meet.
  Deliberately not scoped to a term: a holiday may sit inside one term,
  straddle two, or fall in the gap between them (寒假, 暑假), and forcing a
  term foreign key would make the last of those inexpressible.
* `user_holiday_overrides` — per-user "notify me anyway" exceptions, one row
  per (user, holiday). Rides the normal cloud-sync changelog so a user's
  devices agree when sync is on; devices with sync off keep the choice
  locally and never create a row here.
* `course_changes` — the school's exceptions to one course's classes in a
  term (`course_no` as in `user_courses`), recorded in the portal: a
  cancelled class, a new room, start or end time, an assessment, an online
  class, or a note.
* `school_calendars` — the events of the calendar file the school publishes
  for an academic year (`school_events.py`), which the apps list and which
  decide nothing about classes.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    DDL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from server.db import Base


class SemesterTerm(Base):
    """One published term and the dates classes run between."""

    __tablename__ = "semester_terms"

    # The school's own code, not a surrogate key: every other table that
    # mentions a term (`user_courses.semester`, the Moodle id prefix, the
    # client's cache filenames) already uses it, so a synthetic id would just
    # be a second name for the same thing.
    code: Mapped[str] = mapped_column(String(8), primary_key=True)

    start_date: Mapped[date] = mapped_column(Date)
    # Inclusive: the last day classes meet. Stored inclusive because that is
    # how an operator reads a school calendar; the clients apply their own
    # exclusive-bound arithmetic.
    end_date: Mapped[date] = mapped_column(Date)

    # Optional display override. Empty means the client formats the code
    # itself ("1151" -> "115-1"), which is what it already does everywhere
    # else, so most rows never need these filled in.
    name_zh: Mapped[str] = mapped_column(String(64), default="", server_default="")
    name_en: Mapped[str] = mapped_column(String(64), default="", server_default="")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="chk_semester_term_range"),
    )


class AcademicHoliday(Base):
    """A named range on which classes do not meet."""

    __tablename__ = "academic_holidays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # Both languages are required rather than one-plus-fallback: a holiday
    # name is the whole content of the calendar row and of any notification
    # suppression the user goes looking for, and "中秋節" shown to an English
    # UI reads as a bug. The app picks by locale, Chinese for zh-*.
    name_zh: Mapped[str] = mapped_column(String(128))
    name_en: Mapped[str] = mapped_column(String(128))

    start_date: Mapped[date] = mapped_column(Date)
    #: Inclusive last day — a single-day holiday has start == end.
    end_date: Mapped[date] = mapped_column(Date)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="chk_holiday_range"),
        Index("ix_academic_holidays_start", "start_date"),
    )


class SchoolCalendar(Base):
    """An academic year's published events. A refresh writes the row only when
    they changed. Keep in step with `d4b8e6f2a1c9_school_calendars.py`."""

    __tablename__ = "school_calendars"

    # ROC, as in a term's code: 115 runs from August 2026.
    academic_year: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    # `SchoolEventOut` rows in the file's order.
    events: Mapped[list] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class UserHolidayOverride(Base):
    """A user's decision to keep receiving class Live Activities on one
    holiday."""

    __tablename__ = "user_holiday_overrides"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    holiday_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("academic_holidays.id", ondelete="CASCADE")
    )

    # Only ever true in practice — the default is "do not notify", so an
    # override row exists precisely to say otherwise. Stored as a column
    # rather than implied by row presence so the client can turn it back off
    # without a delete, which keeps the sync changelog a plain upsert.
    notify: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "holiday_id", name="ux_user_holiday_override"),
        # Named explicitly rather than via `index=True`, which would derive
        # `ix_user_holiday_overrides_user_id` and not match the database.
        Index("ix_user_holiday_overrides_user", "user_id"),
    )


class CourseChange(Base):
    """One exception to a course's classes: on one day, or on every class
    day of a range but the weekdays left out. Keep in step with
    `ea77513de257_course_changes.py`, `22370b5daa3b_course_announcements.py`,
    `fefd80be557b_course_change_kinds.py` and
    `03d951d0be92_cancelled_change_note.py`."""

    __tablename__ = "course_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # No cascade: deleting a term must not drop the changes recorded for it.
    term_code: Mapped[str] = mapped_column(
        String(8), ForeignKey("semester_terms.code")
    )
    course_no: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(8))
    # Both inclusive; a day change has start == end.
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    # ISO weekdays, 1 (Monday) to 7, a range leaves out.
    excluded_weekdays: Mapped[list[int]] = mapped_column(
        ARRAY(SmallInteger), default=list, server_default="{}"
    )
    # NTUST periods ("3", "A"); None is every period of the day.
    periods: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    room: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # "HH:mm", Asia/Taipei.
    start_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    end_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    # A note's text, an assessment's name, or an online or cancelled class's
    # optional description.
    note_zh: Mapped[str | None] = mapped_column(Text, nullable=True)
    # None falls back to note_zh; an assessment always has one.
    note_en: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # The operator's Cloudflare Access email.
    created_by: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str] = mapped_column(Text)
    # The course announcement the change was taken from, if any.
    source_announcement_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("course_announcements.id", ondelete="SET NULL"),
        nullable=True,
    )

    # A check passes on NULL, so each blank or format test binds only a value
    # that is there.
    __table_args__ = (
        CheckConstraint(
            "kind IN ('cancelled', 'room', 'start', 'end', 'assessment', 'online', 'note')",
            name="chk_course_change_kind",
        ),
        CheckConstraint(
            "(mode = 'day' AND end_date = start_date AND excluded_weekdays = '{}')"
            " OR (mode = 'range' AND end_date >= start_date)",
            name="chk_course_change_mode",
        ),
        CheckConstraint(
            "excluded_weekdays <@ '{1,2,3,4,5,6,7}'::smallint[]",
            name="chk_course_change_weekdays",
        ),
        CheckConstraint(
            "periods IS NULL OR cardinality(periods) > 0",
            name="chk_course_change_periods",
        ),
        CheckConstraint(
            "(kind = 'room') = (room IS NOT NULL) AND btrim(room) <> ''",
            name="chk_course_change_room",
        ),
        CheckConstraint(
            "(kind = 'start') = (start_time IS NOT NULL)"
            " AND start_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'",
            name="chk_course_change_start",
        ),
        CheckConstraint(
            "(kind = 'end') = (end_time IS NOT NULL)"
            " AND end_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'",
            name="chk_course_change_end",
        ),
        CheckConstraint(
            "(kind IN ('cancelled', 'assessment', 'online', 'note') OR note_zh IS NULL)"
            " AND (kind NOT IN ('assessment', 'note') OR note_zh IS NOT NULL)"
            " AND (kind <> 'assessment' OR note_en IS NOT NULL)"
            " AND (note_en IS NULL OR note_zh IS NOT NULL)"
            " AND btrim(note_zh) <> '' AND btrim(note_en) <> ''",
            name="chk_course_change_note",
        ),
        Index("ix_course_changes_term_course", "term_code", "course_no"),
    )


# The weekdays a `user_courses.schedule_json` meets on, ISO 1-7, each with its
# NTUST periods as text. The apps upload `{"<weekday>": [periods]}`; the list of
# older `{"day", "periods"}` entries is accepted too.
COURSE_MEETINGS_SQL = """
CREATE OR REPLACE FUNCTION course_meetings(schedule jsonb)
RETURNS TABLE (weekday integer, periods text[])
LANGUAGE sql IMMUTABLE
AS $$
    SELECT day::integer, array_agg(DISTINCT period)
    FROM (
        SELECT key, value
        FROM jsonb_each(CASE jsonb_typeof(schedule) WHEN 'object' THEN schedule ELSE '{}' END)
        UNION ALL
        SELECT entry->>'day', entry->'periods'
        FROM jsonb_array_elements(
            CASE jsonb_typeof(schedule) WHEN 'array' THEN schedule ELSE '[]' END
        ) AS e(entry)
        WHERE jsonb_typeof(entry->'day') = 'number'
    ) AS m(day, list)
    CROSS JOIN LATERAL jsonb_array_elements_text(
        CASE jsonb_typeof(list) WHEN 'array' THEN list ELSE '[]' END
    ) AS p(period)
    WHERE day IN ('1', '2', '3', '4', '5', '6', '7')
      AND period IS NOT NULL
    GROUP BY 1
$$
"""

# A change's class days by today's calendar: the days from first to last,
# inside the term, not a holiday or an excluded weekday, on which the course
# meets in every one of `wanted` (any period when NULL). One computation for
# the portal and the apps' feed.
COURSE_CLASS_DAYS_SQL = """
CREATE OR REPLACE FUNCTION course_class_days(
    term text, schedule jsonb, first_day date, last_day date,
    excluded smallint[], wanted text[]
)
RETURNS date[]
LANGUAGE sql STABLE
AS $$
    SELECT coalesce(array_agg(class_day ORDER BY class_day), '{}')
    FROM semester_terms
    CROSS JOIN LATERAL generate_series(
        greatest(first_day, start_date), least(last_day, end_date), interval '1 day'
    ) AS g(moment)
    CROSS JOIN LATERAL (SELECT moment::date AS class_day) AS d
    JOIN course_meetings(schedule) AS m
      ON m.weekday = extract(isodow FROM class_day)::integer
    WHERE code = term
      AND extract(isodow FROM class_day)::smallint <> ALL (excluded)
      AND (wanted IS NULL OR wanted <@ m.periods)
      AND NOT EXISTS (
          SELECT 1 FROM academic_holidays AS h
          WHERE class_day BETWEEN h.start_date AND h.end_date
      )
$$
"""

# Each course of each term as its students took it: of its enrolled rows, a school row before
# others, then the class times and rooms a third student reported last, or while no three agree,
# the ones the most have. A student's upload is their own word, so one alone must neither move a
# course for everybody nor bring its old times back, and a real change must not wait for the
# students who no longer open the app. A query about a course as a whole, rather than one
# student's row of it, reads the course here.
TERM_COURSES_SQL = """
CREATE OR REPLACE VIEW term_courses AS
SELECT DISTINCT ON (semester, course_no)
       semester, course_no, course_name, course_name_en, instructors, credits,
       classroom, classroom_map, schedule_json
FROM (
    SELECT semester, course_no, course_name, course_name_en, instructors, credits,
           classroom, classroom_map, schedule_json, source, updated_at,
           count(*) OVER version AS agreeing,
           nth_value(updated_at, 3) OVER (
               version ORDER BY updated_at DESC
               ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
           ) AS third_at
    FROM user_courses
    WHERE course_no IS NOT NULL AND enrollment_status = 'enrolled'
    WINDOW version AS (
        PARTITION BY semester, course_no, source = 'ntust_portal',
                     (SELECT jsonb_object_agg(weekday, periods) FROM course_meetings(schedule_json)),
                     nullif(classroom, ''), classroom_map
    )
) AS taken
ORDER BY semester, course_no, (source = 'ntust_portal') DESC,
         third_at DESC NULLS LAST, agreeing DESC, updated_at DESC
"""

# The rules a course change keeps against the course's class times and its
# other changes, for every writer of `course_changes`: a row per rule the
# change breaks and day it breaks it on, by `code`:
#   no_meetings       no student is enrolled in the course with class times in the term
#   no_class_day      the change covers no class day of the course
#   holiday           a day change falls on a holiday
#   missing_periods   the course has no class in `periods` on `day`
#   several_meetings  a start or end change names no periods on a `day` the course
#                     meets more than once
#   not_one_meeting   a start or end change's periods are not one meeting on `day`
#   clash             change `change_id` of the same kind, or a room change against
#                     an online one, covers `day` in a period the change covers too,
#                     or in any when either names none; notes never clash, since a
#                     make-up class and another note can share a day
# The days are the ones the course meets on, holidays too: the apps apply a
# change on a holiday the user put back. `editing` is the change being
# replaced, so it is no clash; with a NULL kind only no_meetings is checked.
# The rows come in no order, so a caller sorts them by day. `excluded` is '{}'
# for no weekday, never NULL, which would pass every rule; `wanted` is NULL for
# every period or a non-empty list, where a NULL is a period the course has no
# class in.
#
# A writer takes, in the transaction that writes the change and before it
# calls this, pg_advisory_xact_lock(hashtextextended('course_changes|' || term
# || '|' || course_no, 0)) and then the term's `semester_terms` row FOR KEY
# SHARE, so two writes cannot both pass the clash rule and a term delete waits
# for the write.
COURSE_CHANGE_VIOLATIONS_SQL = """
CREATE OR REPLACE FUNCTION course_change_violations(
    term text, course text, change_kind text, change_mode text,
    first_day date, last_day date, excluded smallint[], wanted text[],
    editing integer DEFAULT NULL
)
RETURNS TABLE (code text, day date, periods text[], change_id integer)
LANGUAGE sql STABLE
AS $$
    WITH schedule AS (
        SELECT (
            SELECT schedule_json FROM term_courses
            WHERE semester = term AND course_no = course
        ) AS schedule_json
    ), meets AS (
        SELECT m.weekday, m.periods
        FROM schedule CROSS JOIN LATERAL course_meetings(schedule.schedule_json) AS m
    ), days AS (
        SELECT g.moment::date AS day, meets.weekday, meets.periods
        FROM semester_terms AS t
        CROSS JOIN LATERAL generate_series(
            greatest(first_day, t.start_date), least(last_day, t.end_date), interval '1 day'
        ) AS g(moment)
        JOIN meets ON meets.weekday = extract(isodow FROM g.moment)::integer
        WHERE t.code = term
          AND extract(isodow FROM g.moment)::smallint <> ALL (excluded)
    ), ordered AS (
        -- A day's periods in NTUST's order, numbers by value and then letters;
        -- periods next to each other in 1-10, A-D make one meeting, as in the apps.
        SELECT meets.weekday, p.period, row_number() OVER w AS rank,
               coalesce(
                   array_position(o.slots, p.period)
                       <> lag(array_position(o.slots, p.period)) OVER w + 1,
                   true
               ) AS starts_meeting
        FROM meets
        CROSS JOIN LATERAL unnest(meets.periods) AS p(period)
        CROSS JOIN (SELECT '{1,2,3,4,5,6,7,8,9,10,A,B,C,D}'::text[] AS slots) AS o
        WINDOW w AS (
            PARTITION BY meets.weekday
            ORDER BY p.period !~ '^[0-9]+$',
                     CASE WHEN p.period ~ '^[0-9]+$' THEN p.period::numeric END,
                     p.period COLLATE "C"
        )
    ), meetings AS (
        SELECT weekday, array_agg(period) AS periods
        FROM (
            SELECT weekday, period,
                   count(*) FILTER (WHERE starts_meeting)
                       OVER (PARTITION BY weekday ORDER BY rank) AS meeting
            FROM ordered
        ) AS numbered
        GROUP BY weekday, meeting
    )
    SELECT v.code, v.day, v.periods, v.change_id
    FROM (
        SELECT 'no_meetings', NULL::date, NULL::text[], NULL::integer
        WHERE NOT EXISTS (SELECT 1 FROM meets)
        UNION ALL
        SELECT CASE WHEN change_mode = 'day' AND EXISTS (
                   SELECT 1 FROM academic_holidays AS h
                   WHERE first_day BETWEEN h.start_date AND h.end_date
               ) THEN 'holiday' ELSE 'no_class_day' END,
               first_day, NULL, NULL
        FROM schedule
        WHERE course_class_days(
            term, schedule.schedule_json, first_day, last_day, excluded, NULL
        ) = '{}'
        UNION ALL
        SELECT 'missing_periods', d.day,
               ARRAY(SELECT unnest(wanted) EXCEPT SELECT unnest(d.periods)), NULL
        FROM days AS d
        WHERE NOT wanted <@ d.periods
        UNION ALL
        SELECT CASE WHEN wanted IS NULL THEN 'several_meetings' ELSE 'not_one_meeting' END,
               d.day, NULL, NULL
        FROM days AS d
        WHERE change_kind IN ('start', 'end')
          AND CASE WHEN wanted IS NULL
                   THEN (SELECT count(*) FROM meetings AS m WHERE m.weekday = d.weekday) > 1
                   ELSE NOT EXISTS (
                       SELECT 1 FROM meetings AS m
                       WHERE m.weekday = d.weekday
                         AND m.periods @> wanted AND m.periods <@ wanted
                   )
              END
        UNION ALL
        SELECT 'clash', d.day, NULL, c.id
        FROM days AS d
        JOIN course_changes AS c
          ON c.term_code = term AND c.course_no = course
         AND (c.kind = change_kind
              OR (c.kind IN ('room', 'online') AND change_kind IN ('room', 'online')))
         AND c.id IS DISTINCT FROM editing
         AND d.day BETWEEN c.start_date AND c.end_date
         AND extract(isodow FROM d.day)::smallint <> ALL (c.excluded_weekdays)
         AND (c.periods IS NULL OR c.periods <@ d.periods)
         AND (wanted IS NULL OR c.periods IS NULL OR wanted && c.periods)
        WHERE change_kind <> 'note'
    ) AS v(code, day, periods, change_id)
    WHERE change_kind IS NOT NULL OR v.code = 'no_meetings'
$$
"""

# After every table: a sql function's body names tables that must exist.
event.listen(Base.metadata, "after_create", DDL(COURSE_MEETINGS_SQL))
event.listen(Base.metadata, "after_create", DDL(COURSE_CLASS_DAYS_SQL))
event.listen(Base.metadata, "after_create", DDL(TERM_COURSES_SQL))
event.listen(Base.metadata, "after_create", DDL(COURSE_CHANGE_VIOLATIONS_SQL))
# Postgres drops no table a view reads; `drop_all` drops tables only.
event.listen(Base.metadata, "before_drop", DDL("DROP VIEW IF EXISTS term_courses"))


class CourseChangeHistory(Base):
    """A course change's values before an operator edited or deleted it,
    appended and never changed. `change_id` outlives the change it names.
    Keep in step with `c7e5a1f3d9b2_review_inbox.py`."""

    __tablename__ = "course_change_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    change_id: Mapped[int] = mapped_column(Integer)
    term_code: Mapped[str] = mapped_column(String(8))
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    changed_by: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(String(8))
    before: Mapped[dict] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint(
            "action IN ('edited', 'deleted')", name="chk_course_change_history_action"
        ),
        Index("ix_course_change_history_change", "change_id", "id"),
        Index("ix_course_change_history_term", "term_code"),
    )
