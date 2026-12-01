"""The history kept a year: finished push jobs with their deliveries and
bulletin user matches a year after they were created, and the text of a
term's course announcements, with what quotes it, a year after the term ends."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from server.academic_calendar.models import CourseChange, CourseChangeHistory, SemesterTerm
from server.academic_calendar.terms import SCHOOL_TZ
from server.auth.models import PushDelivery, PushJob, User
from server.bulletins.jobs import retention_job
from server.bulletins.models import Bulletin
from server.config import Settings
from server.course_announcements.extractor import _claim
from server.course_announcements.ingest import classify_pending, queue_extractions
from server.course_announcements.models import (
    CourseAnnouncement,
    CourseAnnouncementExtraction,
    CourseAnnouncementItem,
    CourseAnnouncementItemDecision,
)
from server.course_announcements.retention import clear_announcement_text
from server.db import build_session_factory
from server.push.retention import prune_terminal_push_jobs
from server.sync.models import BulletinUserMatch, BulletinUserMatchRun

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)
GONE, KEPT = NOW - timedelta(days=366), NOW - timedelta(days=364)


async def _user(session) -> User:
    user = User(student_id="b1")
    session.add(user)
    await session.flush()
    return user


async def test_finished_push_jobs_go_a_year_after_they_were_created(
    db_session, prepared_engine
) -> None:
    user = await _user(db_session)
    jobs = {
        name: PushJob(user_id=user.id, dedupe_key=name, channel="system", scenario="s",
                      fire_at=GONE, payload={}, status=status, created_at=created,
                      updated_at=NOW)
        for name, status, created in [
            ("sent long ago", "sent", GONE),
            ("cancelled long ago", "cancelled", GONE),
            ("sent lately", "sent", KEPT),
            ("pending long", "pending", GONE),
        ]
    }
    db_session.add_all(jobs.values())
    await db_session.flush()
    db_session.add_all(
        PushDelivery(push_job_id=job.id, user_id=user.id, provider="apns",
                     token_kind="standard", token_hash=name, status="sent")
        for name, job in jobs.items()
    )
    await db_session.commit()

    deleted = await prune_terminal_push_jobs(build_session_factory(prepared_engine), Settings())

    assert deleted == 2
    left = (await db_session.execute(select(PushJob.dedupe_key))).scalars().all()
    assert sorted(left) == ["pending long", "sent lately"]
    deliveries = (await db_session.execute(select(PushDelivery.token_hash))).scalars().all()
    assert sorted(deliveries) == ["pending long", "sent lately"]


async def test_bulletin_matches_go_a_year_after_matching_and_stay_matched(
    db_session, prepared_engine
) -> None:
    user = await _user(db_session)
    bulletins = [
        Bulletin(source="ntust_general", external_id=name, source_url=f"https://x/{name}",
                 title=name, processing_state="processed")
        for name in ("matched long ago", "matched lately")
    ]
    db_session.add_all(bulletins)
    await db_session.flush()
    for bulletin, matched in zip(bulletins, (GONE, KEPT)):
        db_session.add_all(
            [
                BulletinUserMatch(bulletin_id=bulletin.id, user_id=user.id,
                                  matched_at=matched, pushed_at=matched),
                BulletinUserMatchRun(bulletin_id=bulletin.id, matched_at=matched),
            ]
        )
    await db_session.commit()

    deleted = await retention_job(build_session_factory(prepared_engine), Settings())

    assert deleted == 1
    left = (await db_session.execute(select(BulletinUserMatch.bulletin_id))).scalars().all()
    assert left == [bulletins[1].id]
    runs = (await db_session.execute(select(BulletinUserMatchRun.bulletin_id))).scalars().all()
    assert sorted(runs) == sorted(b.id for b in bulletins)


def _announcement(id: str, term: str, *, classified: bool = True) -> CourseAnnouncement:
    raw = None if classified else "Invented"
    return CourseAnnouncement(
        id=id, term_code=term, moodle_course_id=7001, course_codes=["CS2001301"],
        subject="Invented", text="Invented\n\nBody", raw_subject=raw, raw_message=raw,
        route="sent" if classified else "unclassified", scores={}, labels=[],
        posted_at=NOW, modified_at=NOW, group_id=-1, has_attachment=False,
    )


async def test_announcement_text_goes_a_year_after_its_term_ends(
    db_session, prepared_engine
) -> None:
    today = datetime.now(SCHOOL_TZ).date()
    db_session.add_all(
        [
            SemesterTerm(code="1131", start_date=today - timedelta(days=500),
                         end_date=today - timedelta(days=366)),
            SemesterTerm(code="1132", start_date=today - timedelta(days=500),
                         end_date=today - timedelta(days=364)),
        ]
    )
    await db_session.flush()
    # 1121 has no semester_terms row: when it ended is unknown.
    db_session.add_all(
        [
            _announcement("long over", "1131"),
            _announcement("not yet converted", "1131", classified=False),
            _announcement("lately over", "1132"),
            _announcement("unknown term", "1121"),
        ]
    )
    await db_session.flush()
    extractions = [
        CourseAnnouncementExtraction(announcement_id=id, version=NOW,
                                     raw_output={"course_changes": [], "quote": "Invented"})
        for id in ("long over", "lately over")
    ]
    db_session.add_all(extractions)
    await db_session.flush()
    change = CourseChange(
        term_code="1131", course_no="CS2001301", kind="note", mode="day",
        start_date=date(2025, 1, 6), end_date=date(2025, 1, 6), note_zh="Invented",
        created_by="ops", updated_by="ops", source_announcement_id="long over",
    )
    db_session.add(change)
    await db_session.flush()
    items = [
        CourseAnnouncementItem(extraction_id=e.id, kind="course_change", evidence="Invented",
                               payload={"kind": "room", "room": "TR-313"},
                               checks={"evidence": {"ok": True}}, reason="Invented",
                               note="Invented", course_change_id=change.id)
        for e in extractions
    ]
    db_session.add_all(items)
    await db_session.flush()
    db_session.add_all(
        CourseAnnouncementItemDecision(item_id=item.id, decided_by="ops", action="rejected",
                                       reason_code="other", note="Invented")
        for item in items
    )
    db_session.add_all(
        CourseChangeHistory(change_id=change.id, term_code=term, changed_by="ops",
                            action="edited", before={"room": "TR-313"})
        for term in ("1131", "1132")
    )
    await db_session.commit()
    factory = build_session_factory(prepared_engine)

    assert await clear_announcement_text(factory, Settings()) == 2
    assert await clear_announcement_text(factory, Settings()) == 0

    texts = dict(
        (await db_session.execute(select(
            CourseAnnouncement.id,
            func.concat_ws("|", CourseAnnouncement.raw_subject, CourseAnnouncement.raw_message,
                           CourseAnnouncement.subject, CourseAnnouncement.text),
        ))).all()
    )
    assert texts == {
        "long over": "|",
        "not yet converted": "|",
        "lately over": "Invented|Invented\n\nBody",
        "unknown term": "Invented|Invented\n\nBody",
    }
    # The version never classified is cleared for good.
    routes = dict(
        (await db_session.execute(select(CourseAnnouncement.id, CourseAnnouncement.route))).all()
    )
    assert routes["not yet converted"] == "cleared"
    assert routes["long over"] == "sent"
    # What quotes the text goes with it: the extraction's output and its
    # items' evidence, rejection reason and note, and the decisions on them.
    quotes = dict(
        (await db_session.execute(
            select(CourseAnnouncementExtraction.announcement_id,
                   func.concat_ws("|", CourseAnnouncementExtraction.raw_output.op("->>")("quote"),
                                  CourseAnnouncementItem.evidence, CourseAnnouncementItem.reason,
                                  CourseAnnouncementItem.note))
            .join(CourseAnnouncementItem)
        )).all()
    )
    assert quotes == {"long over": "", "lately over": "Invented|Invented|Invented|Invented"}
    decided = await db_session.scalars(select(CourseAnnouncementItemDecision.item_id))
    assert list(decided) == [items[1].id]
    # The course change history of a term goes a year after it ends.
    kept = await db_session.scalars(select(CourseChangeHistory.term_code))
    assert list(kept) == ["1132"]
    # Course changes and the items' facts and checks stay.
    assert await db_session.scalar(select(CourseChange.term_code)) == "1131"
    assert (await db_session.execute(
        select(CourseAnnouncementItem.kind, CourseAnnouncementItem.payload,
               CourseAnnouncementItem.checks)
    )).all() == [
        ("course_change", {"kind": "room", "room": "TR-313"}, {"evidence": {"ok": True}})
    ] * 2


async def test_a_cleared_announcement_is_neither_classified_nor_extracted(
    db_session, prepared_engine
) -> None:
    today = datetime.now(SCHOOL_TZ).date()
    db_session.add(SemesterTerm(code="1131", start_date=today - timedelta(days=500),
                                end_date=today - timedelta(days=366)))
    await db_session.flush()
    db_session.add_all([_announcement("not yet converted", "1131", classified=False),
                        _announcement("long over", "1131")])
    await db_session.commit()
    factory = build_session_factory(prepared_engine)
    await clear_announcement_text(factory, Settings())

    async with factory() as session:
        assert await queue_extractions(
            session, "1131", CourseAnnouncement.term_code == "1131", any_route=True
        ) == 0

    class Unreachable:
        async def info(self):
            raise AssertionError("asked the classifier about a cleared announcement")

        async def classify(self, posts):
            raise AssertionError("sent a cleared announcement to the classifier")

    assert await classify_pending(factory, Unreachable()) == 0


async def test_clearing_the_text_stops_its_queued_and_running_extractions(
    db_session, prepared_engine
) -> None:
    today = datetime.now(SCHOOL_TZ).date()
    db_session.add(SemesterTerm(code="1131", start_date=today - timedelta(days=500),
                                end_date=today - timedelta(days=366)))
    await db_session.flush()
    # One live extraction per announcement.
    db_session.add_all(_announcement(status, "1131") for status in ("queued", "running", "done"))
    await db_session.flush()
    db_session.add_all(
        CourseAnnouncementExtraction(announcement_id=status, version=NOW, status=status)
        for status in ("queued", "running", "done")
    )
    await db_session.commit()
    factory = build_session_factory(prepared_engine)

    await clear_announcement_text(factory, Settings())

    statuses = (await db_session.execute(
        select(CourseAnnouncementExtraction.status).order_by(CourseAnnouncementExtraction.id)
    )).scalars().all()
    assert statuses == ["superseded", "superseded", "done"]
    assert await _claim(factory, datetime.now(UTC)) is None
