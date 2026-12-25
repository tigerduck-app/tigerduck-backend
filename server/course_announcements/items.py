"""Review items: what one extraction asks of `course_changes`, per course
code, and the make-up classes and exams it shows.

An exam dated on a class day of a course is also an assessment of that day
for the course (`exam_payload`); every exam stays information, which keeps
its room, times and scope in view. A course change becomes an add item, or
a replace item when the announcement already has an applied change of that
kind on its day, and no item when the course already has the same change,
whoever recorded it. A change other than a cancellation for one day of a
weekday the course never meets on is a make-up class. An applied change of
the announcement, or one an earlier extraction of it stated, that the
extraction no longer states and no other announcement of the course does,
or whose day this or a later announcement of the course holds as usual in
words that end it (`checks.held_revokes`), becomes a remove item, one per
change while it waits. A code no student has class times for is listed as
skipped. An item whose days have all passed in Taipei is past, at
extraction or by the daily pass.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import Date, cast, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from server.academic_calendar.models import CourseChange, CourseChangeHistory
from server.academic_calendar.terms import SCHOOL_TZ, TermDates
from server.course_announcements.apply import ACTOR, apply_items
from server.course_announcements.checks import (
    EXAM_NAMES,
    VALUE_FIELDS,
    Announcement,
    Statement,
    change_payload,
    check_change,
    contradiction,
    course_statements,
    covers_day,
    days_of,
    exam_details,
    exam_payload,
    held_revokes,
    is_class_day,
    listed_rooms,
    lock_courses,
    meeting_weekdays,
    normalize_periods,
    normalize_room,
    normalize_rooms,
    passes,
    same_class_time,
    stated_changes,
    stated_weekdays,
    stored_payload,
    within_term,
)
from server.course_announcements.models import (
    CourseAnnouncement,
    CourseAnnouncementExtraction,
    CourseAnnouncementItem,
    CourseAnnouncementItemDecision,
    ExtractionStatus,
    ItemAction,
    ItemKind,
    ItemState,
)
from server.db import in_array, lift_timeouts, session_scope

# Fields a stored change keeps that an extraction does not state, or states
# only as a default an operator may have edited: the English text.
_UNSTATED = ("note_en",)


async def record_items(
    session: AsyncSession,
    extraction: CourseAnnouncementExtraction,
    announcement: CourseAnnouncement,
    output: Mapping[str, Any],
    now: datetime,
    *,
    auto_apply: bool,
    first_period_start: time,
) -> list[CourseAnnouncementItem]:
    """Store the items of `output`, the stored result of `extraction`, with
    their checks, and with `auto_apply` write its add items that may apply.
    Takes the lock of every course code the announcement lists, which the
    caller's transaction holds until it ends."""
    term = announcement.term_code
    codes = sorted(set(announcement.course_codes))
    term_days = await lock_courses(session, term, codes)
    listed = await listed_rooms(session, term)
    statements = await course_statements(session, term, codes, listed)
    earlier = await _earlier_changes(session, extraction, listed, term_days)
    edits, deletions, moved_from = await _hand_changes(session, announcement.id)
    output = normalize_rooms(output, listed)
    facts = _unique(
        (within_term(change_payload(fact), term_days), fact["evidence"])
        for fact in output["course_changes"]
    )
    dated = [exam for exam in output["exams"] if exam["date"]]
    held = [(date.fromisoformat(h["date"]), h["evidence"]) for h in output["held_as_usual"]]
    context = Announcement(
        text=announcement.text or "",
        labels=announcement.labels or [],
        group_id=announcement.group_id,
        posted_at=announcement.posted_at,
        visible_from=announcement.visible_from,
        llm_labels=output["labels"],
        certain=output["certain"],
    )
    removing = set(
        await session.scalars(
            select(CourseAnnouncementItem.course_change_id).where(
                in_array(CourseAnnouncementItem.course_no, codes),
                CourseAnnouncementItem.action == ItemAction.remove.value,
                CourseAnnouncementItem.state == ItemState.pending.value,
                CourseAnnouncementItem.course_change_id.is_not(None),
            )
        )
    )
    items: list[CourseAnnouncementItem] = []
    makeups = [_extracted_makeup(fact, codes) for fact in output["makeup_classes"]]
    # Whether the adds wait for an operator: the extraction asks to replace or
    # remove an applied change, counting a removal another announcement's
    # pending item already asks for, files a make-up class as a change, or
    # moves an exam the course has on another day.
    needs_review = False
    for code in codes:
        weekdays = await meeting_weekdays(session, term, code)
        if not weekdays:
            if facts:
                items.append(_item(extraction, code, state=ItemState.skipped))
            continue
        stored = await _course_changes(session, term, code)
        others = [(c, p) for c, p in stored if c.source_announcement_id != announcement.id]
        # An exam on a day without class stays information, unless it moves
        # from a day the course has it on from another source.
        exams = [
            exam
            for exam in dated
            if await is_class_day(session, term, code, date.fromisoformat(exam["date"]))
            or (exam["moved"] and _other_dates(exam_payload(exam), others))
        ]
        stated = facts + _unique((exam_payload(exam), exam["evidence"]) for exam in exams)
        sourced = [(change, posted_at) for change, posted_at in stored if posted_at is not None]
        own = [change for change, _ in sourced if change.source_announcement_id == announcement.id]
        replaced = _pair(own, [payload for payload, _ in stated], moved_from)
        for (payload, evidence), current in zip(stated, replaced, strict=True):
            if current is None and payload["kind"] == "cancelled" and payload["note_zh"]:
                # A recorded lecture another post or an operator has as a cancellation.
                current = next((c for c, _ in others if _states(stored_payload(c), payload)), None)
            if current is not None and payload["kind"] == "cancelled" and payload["note_zh"] is None:
                # A cancellation stated without a note keeps the one stored.
                payload = {**payload, "note_zh": current.note_zh, "note_en": current.note_en}
            if current is not None and _same(stored_payload(current), payload):
                continue
            # A post restating a change another post or an operator recorded.
            if current is None and any(_same(stored_payload(c), payload) for c, _ in stored):
                continue
            if current is None and output["certain"] and _off_day(payload, evidence, weekdays):
                makeups.append((code, _makeup(payload), evidence))
                needs_review = True
                continue
            needs_review = needs_review or current is not None
            checks = await check_change(
                session,
                term=term,
                term_days=term_days,
                course_no=code,
                payload=payload,
                evidence=evidence,
                announcement=context,
                first_period_start=first_period_start,
                editing=current and current.id,
            )
            checks["contradiction"] = contradiction(
                course_no=code,
                payload=payload,
                announcement_id=announcement.id,
                posted_at=announcement.posted_at,
                statements=statements,
            )
            if payload["kind"] == "assessment":
                sources = [exam for exam in exams if exam_payload(exam) == payload]
                checks["exam_details"] = exam_details(sources, (change for change, _ in facts))
                moved = any(exam["moved"] for exam in sources)
                other_dates = _other_dates(payload, stored) if moved else []
                checks["other_date"] = {"ok": not other_dates, "change_ids": other_dates}
                needs_review = needs_review or bool(other_dates)
            item = _item(
                extraction,
                code,
                action=ItemAction.replace if current else ItemAction.add,
                payload=payload,
                change=current,
                evidence=evidence,
                checks=checks,
            )
            if current is not None and current.id in edits:
                # Never over an operator's edit unless they choose so.
                item.edited_by, item.edited_at = edits[current.id]
                item.reextracted_payload = payload
            elif current is None:
                item.deleted_change_id = next(
                    (gone for no, stored, gone in deletions if no == code and _states(stored, payload)),
                    None,
                )
                needs_review = needs_review or item.deleted_change_id is not None
            items.append(item)
        for change, source_posted_at in sourced:
            payload = stored_payload(change)
            reason = _removal(
                change,
                source_posted_at,
                announcement=announcement,
                code=code,
                stated=change in replaced or any(_states(payload, p) for p, _ in stated),
                stated_before=any(_states(payload, p) for p in earlier),
                held=held,
                statements=statements,
            )
            if reason is None:
                continue
            needs_review = True
            if change.id in removing:
                continue
            removing.add(change.id)
            items.append(
                _item(
                    extraction,
                    code,
                    action=ItemAction.remove,
                    payload=stored_payload(change),
                    change=change,
                    evidence=reason or None,
                )
            )
    shown = (
        (ItemKind.makeup, _merged(makeups)),
        (ItemKind.exam, [(None, *info) for info in _info(output["exams"])]),
    )
    for kind, info in shown:
        for course_no, payload, evidence in info:
            items.append(
                _item(extraction, course_no, kind=kind, state=ItemState.info, payload=payload,
                      evidence=evidence)
            )
    today = now.astimezone(SCHOOL_TZ).date()
    for item in items:
        if item.state != ItemState.skipped.value and _last_day(item.payload) is not None:
            if _last_day(item.payload) < today:
                item.state = ItemState.past.value
    session.add_all(items)
    await session.flush()
    session.add_all(
        CourseAnnouncementItemDecision(
            item_id=item.id, decided_by=ACTOR, action="reextracted", payload=item.payload
        )
        for item in items
        if item.state == ItemState.pending.value
        and (item.reextracted_payload is not None or item.deleted_change_id is not None)
    )
    if auto_apply:
        await apply_items(
            session,
            announcement,
            context,
            items,
            needs_review=needs_review,
            term_days=term_days,
            first_period_start=first_period_start,
            now=now,
        )
    return items


async def refresh_contradictions(
    session: AsyncSession, term: str, course_nos: Iterable[str], *, held_item: int | None = None
) -> list[int]:
    """Mark again, against the announcements now stored and extracted, every
    pending add or replace item of the term's `course_nos`. An item another
    transaction holds is being superseded or decided there; waiting for it
    could deadlock with a store that locked items in another order, so it is
    left and its id returned. `held_item` names such an item, to wait for in a
    transaction that holds nothing else."""
    codes = sorted(set(course_nos))
    waiting = (
        select(CourseAnnouncementItem, CourseAnnouncement.id, CourseAnnouncement.posted_at)
        .join(
            CourseAnnouncementExtraction,
            CourseAnnouncementExtraction.id == CourseAnnouncementItem.extraction_id,
        )
        .join(
            CourseAnnouncement,
            CourseAnnouncement.id == CourseAnnouncementExtraction.announcement_id,
        )
        .where(
            CourseAnnouncement.term_code == term,
            in_array(CourseAnnouncementItem.course_no, codes),
            CourseAnnouncementItem.state == ItemState.pending.value,
            CourseAnnouncementItem.action.in_([ItemAction.add.value, ItemAction.replace.value]),
        )
        .order_by(CourseAnnouncementItem.id)
    )
    if held_item is not None:
        waiting = waiting.where(CourseAnnouncementItem.id == held_item)
    every = (await session.scalars(waiting.with_only_columns(CourseAnnouncementItem.id))).all()
    rows = (
        await session.execute(
            waiting.with_for_update(
                of=CourseAnnouncementItem, skip_locked=held_item is None
            ).execution_options(populate_existing=True)
        )
    ).all()
    held = sorted(set(every) - {item.id for item, _, _ in rows})
    if not rows:
        return held
    listed = await listed_rooms(session, term)
    statements = await course_statements(session, term, codes, listed)
    for item, announcement_id, posted_at in rows:
        # The room as statements read it; an item of an earlier extraction
        # holds it as extracted.
        payload = {**item.payload, "room": normalize_room(item.payload["room"], listed)}
        mark = contradiction(
            course_no=item.course_no,
            payload=payload,
            announcement_id=announcement_id,
            posted_at=posted_at,
            statements=statements,
        )
        checks = dict(item.checks or {})
        if checks.get("contradiction") != mark:
            checks["contradiction"] = mark
            item.checks = checks
            item.passes_checks = passes(checks)
    return held


async def refuse_approvals(session: AsyncSession, item_ids: Iterable[int]) -> None:
    """Have every approval of the items refused until `session`'s transaction
    ends (`lock_to_approve` in portal/app/routes/course_changes.py). Shared, so
    that two stores never wait on each other here. The session idles while the
    items are checked again elsewhere, so nothing times it out."""
    await lift_timeouts(session)
    for item_id in item_ids:
        key = func.hashtextextended(f"course_announcement_item|{item_id}", 0)
        await session.execute(select(func.pg_advisory_xact_lock_shared(key)))


async def mark_past_items(
    session_factory: async_sessionmaker[AsyncSession], now: datetime
) -> int:
    """Mark past every waiting or informational item whose days have all
    passed in Taipei. Returns how many."""
    last_day = cast(
        func.coalesce(
            CourseAnnouncementItem.payload["end_date"].astext,
            CourseAnnouncementItem.payload["date"].astext,
        ),
        Date,
    )
    async with session_scope(session_factory) as session:
        result = await session.execute(
            update(CourseAnnouncementItem)
            .where(
                CourseAnnouncementItem.state.in_(
                    [ItemState.pending.value, ItemState.info.value]
                ),
                last_day < now.astimezone(SCHOOL_TZ).date(),
            )
            .values(state=ItemState.past.value)
        )
    return result.rowcount or 0


def _item(
    extraction: CourseAnnouncementExtraction,
    course_no: str | None,
    *,
    kind: ItemKind = ItemKind.course_change,
    action: ItemAction | None = None,
    state: ItemState = ItemState.pending,
    payload: dict[str, Any] | None = None,
    change: CourseChange | None = None,
    evidence: str | None = None,
    checks: dict[str, Any] | None = None,
) -> CourseAnnouncementItem:
    return CourseAnnouncementItem(
        extraction_id=extraction.id,
        course_no=course_no,
        kind=kind.value,
        action=action and action.value,
        payload=payload or {},
        course_change_id=change and change.id,
        evidence=evidence,
        checks=checks,
        passes_checks=checks is not None and passes(checks),
        state=state.value,
    )


def _unique(
    facts: Iterable[tuple[dict[str, Any], str]],
) -> list[tuple[dict[str, Any], str]]:
    """The facts, a change stated twice kept once."""
    seen: dict[str, tuple[dict[str, Any], str]] = {}
    for payload, evidence in facts:
        seen.setdefault(json.dumps(payload, sort_keys=True), (payload, evidence))
    return list(seen.values())


def _info(facts: Iterable[Mapping[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """Extracted make-up classes or exams as information payloads, each with
    its evidence."""
    return [
        ({field: value for field, value in fact.items() if field != "evidence"}, fact["evidence"])
        for fact in facts
    ]


def _off_day(payload: Mapping[str, Any], evidence: str, weekdays: frozenset[int]) -> bool:
    """Whether a change other than a cancellation or an exam is for one day of
    a weekday the course never meets on, which makes it a make-up class.
    Evidence that names weekdays, none of them the date's, means the date may
    be wrong instead."""
    weekday = days_of(payload)[0].isoweekday()
    stated = stated_weekdays(evidence)
    return (
        payload["mode"] == "day"
        and payload["kind"] not in ("cancelled", "assessment")
        and weekday not in weekdays
        and (not stated or weekday in stated)
    )


def _other_dates(
    payload: Mapping[str, Any], stored: Iterable[tuple[CourseChange, datetime | None]]
) -> list[int]:
    """The course's assessments of the same name on other days, one of which
    an exam the post moves leaves for an operator to remove; a quiz's name is
    no sign, since a course holds many."""
    if payload["note_zh"] == EXAM_NAMES["quiz"][0]:
        return []
    day = days_of(payload)[0]
    return [
        change.id
        for change, _ in stored
        if change.kind == "assessment"
        and change.note_zh == payload["note_zh"]
        and not covers_day(stored_payload(change), day)
    ]


def _extracted_makeup(
    fact: Mapping[str, Any], codes: Sequence[str]
) -> tuple[str | None, dict[str, Any], str]:
    """An extracted make-up class as information for the post's course code,
    when it lists one, its periods named as a change's are."""
    ((payload, evidence),) = _info([fact])
    weekday = date.fromisoformat(payload["date"]).isoweekday()
    periods = normalize_periods(payload["periods"], {weekday})
    return (codes[0] if len(codes) == 1 else None, {**payload, "periods": periods}, evidence)


def _makeup(payload: Mapping[str, Any]) -> dict[str, Any]:
    """A change as a make-up class's information payload, with its
    description when it has one."""
    return {
        "date": payload["start_date"],
        **{field: payload[field] for field in ("start_time", "end_time", "periods", "room")},
        **{field: payload[field] for field in ("note_zh", "note_en") if payload[field]},
    }


def _merged(
    makeups: Iterable[tuple[str | None, dict[str, Any], str]],
) -> list[tuple[str | None, dict[str, Any], str]]:
    """The make-up classes, each with its course code or None, those of one
    course, date and periods whose details agree merged into one with the
    first one's evidence: a room and a start time stated apart are one class,
    two rooms two classes. A class of no named course merges into one of a
    course."""
    merged: list[tuple[str | None, dict[str, Any], str]] = []
    for course_no, payload, evidence in makeups:
        for n, (kept_course_no, kept, kept_evidence) in enumerate(merged):
            if (None in (course_no, kept_course_no) or course_no == kept_course_no) and _agree(
                kept, payload
            ):
                details = {key: value for key, value in kept.items() if value is not None}
                merged[n] = (kept_course_no or course_no, {**payload, **details}, kept_evidence)
                break
        else:
            merged.append((course_no, payload, evidence))
    return merged


def _agree(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    return (one["date"], one["periods"]) == (other["date"], other["periods"]) and all(
        one[key] is None or other[key] is None or one[key] == other[key]
        for key in one.keys() & other.keys()
    )


# An item in these states wrote the change it names.
_WROTE = (ItemState.applied.value, ItemState.approved.value, ItemState.edited.value)


async def _hand_changes(
    session: AsyncSession, announcement_id: str
) -> tuple[
    dict[int, tuple[str, datetime]],
    list[tuple[str, dict[str, Any], int]],
    dict[int, list[dict[str, Any]]],
]:
    """What operators did by hand to the changes the announcement's items
    wrote, or that they added from it: who last edited each and when, each
    deleted change's course, values and id (portal/app/routes/course_changes.py),
    as its item stated it and as it was when deleted, and the values each
    edited change had before each edit."""
    of_announcement = select(CourseAnnouncementExtraction.id).where(
        CourseAnnouncementExtraction.announcement_id == announcement_id
    )
    rows = (
        await session.execute(
            select(
                CourseAnnouncementItem.state,
                CourseAnnouncementItem.course_no,
                CourseAnnouncementItem.payload,
                CourseAnnouncementItem.course_change_id,
                CourseAnnouncementItem.deleted_change_id,
                CourseAnnouncementItem.edited_by,
                CourseAnnouncementItem.edited_at,
                CourseChangeHistory.before,
            )
            .outerjoin(
                CourseChangeHistory,
                (CourseChangeHistory.change_id == CourseAnnouncementItem.deleted_change_id)
                & (CourseChangeHistory.action == "deleted"),
            )
            .where(
                CourseAnnouncementItem.extraction_id.in_(of_announcement),
                CourseAnnouncementItem.state.in_(
                    (ItemState.edited.value, ItemState.removed.value)
                ),
            )
            .order_by(CourseAnnouncementItem.edited_at.nulls_first())
        )
    ).all()
    edits = {
        r.course_change_id: (r.edited_by, r.edited_at)
        for r in rows
        if r.state == ItemState.edited.value and r.edited_by and r.course_change_id
    }
    deletions = []
    for r in rows:
        if r.state != ItemState.removed.value or r.deleted_change_id is None:
            continue
        deletions.append((r.course_no, r.payload, r.deleted_change_id))
        if r.before:
            deletions.append((r.course_no, _kept_payload(r.before), r.deleted_change_id))
    # A change added by hand has no item; its history holds what was done to it.
    written = exists().where(
        CourseAnnouncementItem.course_change_id == CourseChangeHistory.change_id,
        CourseAnnouncementItem.state.in_(_WROTE),
    )
    history = await session.execute(
        select(
            CourseChangeHistory.change_id,
            CourseChangeHistory.action,
            CourseChangeHistory.changed_by,
            CourseChangeHistory.changed_at,
            CourseChangeHistory.before,
            written.label("written"),
        )
        .where(CourseChangeHistory.before["source_announcement_id"].astext == announcement_id)
        .order_by(CourseChangeHistory.id)
    )
    every = history.all()
    rows = [h for h in every if not h.written]
    # A deleted change counts as each of the values it had before each write.
    deleted = {h.change_id for h in rows if h.action == "deleted"}
    for h in rows:
        if h.change_id in deleted:
            deletions.append((h.before["course_no"], _kept_payload(h.before), h.change_id))
        else:
            edits[h.change_id] = (h.changed_by, h.changed_at)
    moved_from: dict[int, list[dict[str, Any]]] = {}
    for h in every:
        if h.change_id in edits:
            moved_from.setdefault(h.change_id, []).append(_kept_payload(h.before))
    return edits, deletions, moved_from


def _kept_payload(before: Mapping[str, Any]) -> dict[str, Any]:
    """`stored_payload` of a change's row as `course_change_history` keeps it."""
    columns = ("kind", "mode", "excluded_weekdays", *VALUE_FIELDS, "note_en")
    days = {key: date.fromisoformat(before[key]) for key in ("start_date", "end_date")}
    return stored_payload(CourseChange(**{key: before[key] for key in columns}, **days))


async def _earlier_changes(
    session: AsyncSession,
    extraction: CourseAnnouncementExtraction,
    listed: Collection[str],
    term_days: TermDates | None,
) -> list[dict[str, Any]]:
    """The changes the announcement's earlier finished extractions stated."""
    outputs = await session.scalars(
        select(CourseAnnouncementExtraction.raw_output).where(
            CourseAnnouncementExtraction.announcement_id == extraction.announcement_id,
            CourseAnnouncementExtraction.id < extraction.id,
            CourseAnnouncementExtraction.status == ExtractionStatus.done.value,
        )
    )
    return [change for output in outputs for change in stated_changes(output, listed, term_days)]


async def _course_changes(
    session: AsyncSession, term: str, course_no: str
) -> list[tuple[CourseChange, datetime | None]]:
    """The course's changes, each with the post time of the announcement it
    was taken from, None for one an operator entered."""
    rows = await session.execute(
        select(CourseChange, CourseAnnouncement.posted_at)
        .outerjoin(
            CourseAnnouncement, CourseAnnouncement.id == CourseChange.source_announcement_id
        )
        .where(CourseChange.term_code == term, CourseChange.course_no == course_no)
        .order_by(CourseChange.id)
        # The portal deletes a change without the course lock; this keeps the
        # ones an item will name until the items are stored.
        .with_for_update(of=CourseChange, read=True, key_share=True)
    )
    return [(change, posted_at) for change, posted_at in rows.all()]


def _pair(
    changes: Sequence[CourseChange],
    facts: Sequence[Mapping[str, Any]],
    moved_from: Mapping[int, Sequence[Mapping[str, Any]]],
) -> list[CourseChange | None]:
    """The applied change each fact restates or replaces, None for one it
    adds: a change of its kind at a class time it reaches, the same change
    first and one an operator moved from that class time last, and none
    paired twice."""

    def reaches(value: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
        return value["kind"] == payload["kind"] and same_class_time(value, payload)

    ways = (
        lambda change, payload: reaches(stored_payload(change), payload)
        and _same(stored_payload(change), payload),
        lambda change, payload: reaches(stored_payload(change), payload),
        lambda change, payload: any(reaches(v, payload) for v in moved_from.get(change.id, ())),
    )
    left = list(changes)
    pairs: list[CourseChange | None] = [None] * len(facts)
    for restates in ways:
        for n, payload in enumerate(facts):
            if pairs[n] is not None:
                continue
            pairs[n] = next((change for change in left if restates(change, payload)), None)
            if pairs[n] is not None:
                left.remove(pairs[n])
    return pairs


def _same(stored: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
    """Whether `payload` restates `stored`. A cancellation stated without a
    note restates one with a note."""
    unstated = _UNSTATED
    if payload["kind"] == "cancelled" and payload["note_zh"] is None:
        unstated = (*_UNSTATED, "note_zh")
    return all(stored[field] == payload[field] for field in payload if field not in unstated)


def _states(stored: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
    """Whether `payload` still states `stored`: a cancellation with or
    without a note states one with or without it."""
    if payload["kind"] == "cancelled":
        payload = {**payload, "note_zh": None}
    return _same(stored, payload)


def _removal(
    change: CourseChange,
    source_posted_at: datetime,
    *,
    announcement: CourseAnnouncement,
    code: str,
    stated: bool,
    stated_before: bool,
    held: Sequence[tuple[date, str]],
    statements: Sequence[Statement],
) -> str | None:
    """Why `change` should be removed: the evidence of a day held as usual
    that ends it (`held_revokes`); "" when the announcement it came from, or
    one whose earlier extraction stated it (`stated_before`), no longer
    states it (`stated`) and no other announcement of the course does; None
    to keep it."""
    own = change.source_announcement_id == announcement.id
    payload = stored_payload(change)

    def held_on(day: date, evidence: str) -> bool:
        return held_revokes(change.kind, evidence) and covers_day(payload, day)

    if own or source_posted_at < announcement.posted_at:
        for day, evidence in held:
            if held_on(day, evidence):
                return evidence
    if not stated and (own or stated_before):
        restated = any(
            statement.announcement_id != announcement.id
            and code in statement.course_codes
            and any(_states(payload, other) for other in statement.changes)
            for statement in statements
        )
        return None if restated else ""
    if not own:
        return None
    later = any(
        statement.announcement_id != announcement.id
        and code in statement.course_codes
        and statement.posted_at > announcement.posted_at
        and any(held_on(day, evidence) for day, evidence in statement.held)
        for statement in statements
    )
    return "" if later else None


def _last_day(payload: Mapping[str, Any]) -> date | None:
    """The last day an item's payload names, None when it names none."""
    day = payload.get("end_date") or payload.get("date")
    return date.fromisoformat(day) if day else None
