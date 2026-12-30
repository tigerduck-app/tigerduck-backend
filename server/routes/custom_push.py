"""The portal's custom push, on the admin listener only: count an audience,
hold it, and send to the audience held.

A send runs only on an audience held by `POST /admin/custom-push/audiences`
(an `admin_previews` row), before it expires and once. The audience's id is
the send's request id, so sending it again answers the first send. Each
signed-in device gets one `push_jobs` row on channel `custom`, which the push
pipeline delivers; a recorded push is also a bulletin, which the bulletin
dispatcher sends to the anonymous devices held.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import batched

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from server.academic_calendar.terms import current_term_code
from server.admin_audit import AdminAuditLog, AdminPreview
from server.auth.models import PushJob, User
from server.bulletins.models import Bulletin
from server.db import INSERT_CHUNK_ROWS, SessionDep
from server.feed_access import read_feeds_require_session
from server.models import CustomPushSend
from server.push.custom_push_targeting import (
    AppFamily,
    TargetClass,
    TargetFilter,
    VersionRule,
    anonymous_classes,
    by_class,
    custom_push_job,
    resolve_signed_in_targets,
    resolve_target_device_ids,
    rules_for,
)
from server.push.job_payloads import build_custom_push_payload
from server.security import AdminActor, require_shared_secret
from server.sync.models import BulletinUserMatchRun

admin_router = APIRouter(
    prefix="/admin/custom-push",
    tags=["admin"],
    dependencies=[Depends(require_shared_secret)],
)

ACTION = "push.custom.send"
AUDIENCE_TTL = timedelta(minutes=10)

# A course's name is its row's in `term_courses`
# (server/academic_calendar/models.py), its takers its enrolled rows.
_COURSE = text(
    """
    SELECT (SELECT course_name FROM term_courses
            WHERE semester = :term AND course_no = :code) AS name,
           count(DISTINCT user_id) AS students
    FROM user_courses
    WHERE semester = :term AND course_no = :code AND enrollment_status = 'enrolled'
    """
)


class AudienceRequest(BaseModel):
    # A filter this does not know, ignored, would send to more devices than asked.
    model_config = ConfigDict(extra="forbid")

    target_classes: list[TargetClass] = Field(min_length=1)
    user_id: str | None = Field(default=None, max_length=64)
    device_id: str | None = Field(default=None, max_length=128)
    list_id: int | None = Field(default=None, ge=1, le=2**63 - 1)
    course_code: str | None = Field(default=None, max_length=16)
    versions: dict[AppFamily, VersionRule] = Field(default_factory=dict)
    keeps_record: bool = False

    @field_validator("target_classes")
    @classmethod
    def _distinct(cls, v: list[TargetClass]) -> list[TargetClass]:
        return list(dict.fromkeys(v))

    @field_validator("course_code")
    @classmethod
    def _course_code(cls, v: str | None) -> str | None:
        if v is None:
            return None
        # Read as no course, a blank code would send to every student.
        if not v.strip():
            raise ValueError("course_code is blank")
        return v.strip().upper()

    @property
    def version_rules(self) -> dict[AppFamily, VersionRule]:
        """The rules of the apps the classes asked for run."""
        return rules_for(self.versions, self.target_classes)


class SendRequest(BaseModel):
    # The held audience's id, as `hold_audience` answered it.
    request_id: uuid.UUID
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(min_length=1, max_length=2000)
    force_ring: bool
    # As the portal passes it, checked by its rule (portal/app/operator_text.py).
    reason: str = Field(min_length=1, max_length=200)


def _refuse_a_targeted_record(req: AudienceRequest) -> None:
    # A record is a bulletin every user's feed lists, not only the target's.
    if not req.keeps_record:
        return
    if req.course_code is not None:
        raise HTTPException(status_code=422, detail="a course push cannot keep a record")
    if (
        req.user_id is not None
        or req.device_id is not None
        or req.list_id is not None
        or req.version_rules
    ):
        raise HTTPException(status_code=422, detail="a targeted push cannot keep a record")


async def _audience(session: AsyncSession, req: AudienceRequest, now: datetime) -> dict:
    """The devices `req` reaches at `now`, with their counts per class: the
    signed-in ones by the push pipeline's rule, and for a recorded push the
    anonymous ones the bulletin dispatcher sends to, which is none once the
    feeds need a session."""
    term = await current_term_code(session, now)
    course = None
    if req.course_code is not None and term is not None:
        row = (await session.execute(_COURSE, {"term": term, "code": req.course_code})).one()
        if row.students:
            course = {"code": req.course_code, "name": row.name, "students": row.students}
    filt = TargetFilter(
        target_classes=list(req.target_classes),
        user_id=req.user_id,
        device_id=req.device_id,
        list_id=req.list_id,
        course_code=req.course_code,
        term=term,
        versions=req.version_rules,
    )
    # A course nobody takes this term reaches nobody.
    missed = req.course_code is not None and course is None
    # A record is a bulletin, which goes only to a session once the feeds need one.
    to_sessions = req.keeps_record and await read_feeds_require_session(session)
    signed = (
        []
        if missed
        else await resolve_signed_in_targets(session, filt, now, session_required=to_sessions)
    )
    anonymous = (
        await resolve_target_device_ids(session, filt)
        if req.keeps_record and not to_sessions
        else []
    )
    targeted = req.user_id is not None or req.device_id is not None
    anonymous_rows = await anonymous_classes(session, anonymous)
    classes = list(req.target_classes)
    return {
        "devices": [str(t.device_id) for t in signed],
        "anonymous_devices": anonymous,
        "matched": by_class(
            [*((t.device_class, t.platform) for t in signed), *anonymous_rows], classes
        ),
        # The part of `matched` that no account is signed in on.
        "anonymous": by_class(anonymous_rows, classes),
        "term": term,
        "course": course,
        "versions": {family: rule.model_dump() for family, rule in filt.versions.items()},
        # The student, or the device and its owner, a targeted push is for;
        # it reaches signed-in devices only (`_refuse_a_targeted_record`).
        "target_user_id": str(signed[0].user_id) if signed and targeted else None,
        "target_device_id": str(signed[0].device_id) if signed and req.device_id else None,
    }


def _counts(audience: dict) -> dict:
    return {key: audience[key] for key in ("matched", "anonymous", "term", "course", "versions")}


def _answer(result: dict) -> dict:
    """A send's stored result without the message it keeps for a repeat."""
    return {key: value for key, value in result.items() if key != "message"}


@admin_router.post("/preview")
async def preview(req: AudienceRequest, session: SessionDep) -> dict:
    """The counts `hold_audience` would hold now; holds nothing."""
    _refuse_a_targeted_record(req)
    return _counts(await _audience(session, req, datetime.now(UTC)))


@admin_router.post("/audiences")
async def hold_audience(req: AudienceRequest, session: SessionDep) -> dict:
    """Resolve the audience and hold it for a send for `AUDIENCE_TTL`."""
    _refuse_a_targeted_record(req)
    now = datetime.now(UTC)
    audience = await _audience(session, req, now)
    if req.course_code is not None and audience["course"] is None:
        term = audience["term"]
        raise HTTPException(
            status_code=422,
            detail=f"no student takes {req.course_code} in {term}"
            if term
            else "no term is published",
        )
    if not audience["matched"]["total"]:
        raise HTTPException(status_code=422, detail="no device matches")
    held = AdminPreview(
        action=ACTION,
        expires_at=now + AUDIENCE_TTL,
        subject={
            **audience,
            "keeps_record": req.keeps_record,
            "target_classes": list(req.target_classes),
            "list_id": req.list_id,
            "course_code": req.course_code,
        },
    )
    session.add(held)
    await session.flush()
    return {
        "request_id": held.id.hex,
        "expires_at": held.expires_at.isoformat(),
        **_counts(audience),
    }


@admin_router.post("")
async def send(req: SendRequest, actor: AdminActor, session: SessionDep) -> dict:
    """Queue the push to the held audience, or answer the first send of it
    when the same message is sent again."""
    held = await session.get(AdminPreview, req.request_id, with_for_update=True)
    if held is None or held.action != ACTION:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="audience not found")
    message = req.model_dump(exclude={"request_id"})
    if held.result is not None:
        changed = [k for k, v in message.items() if held.result["message"][k] != v]
        if changed:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"already sent with a different {', '.join(changed)}",
            )
        return _answer(held.result)
    now = datetime.now(UTC)
    if held.expires_at <= now:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="audience expired")

    audience = held.subject
    if await _names_the_target(session, req.reason, audience["target_user_id"]):
        raise HTTPException(status_code=422, detail="reason names the student id")
    request_id = held.id.hex
    kind = "record" if audience["keeps_record"] else "popup"
    # The audience held, less the devices that stopped taking pushes since,
    # as the bulletin dispatcher sends to them, or left its app versions.
    classes = TargetFilter(
        target_classes=audience["target_classes"],
        versions={
            family: VersionRule.model_validate(rule)
            for family, rule in (audience.get("versions") or {}).items()
        },
    )
    to_sessions = audience["keeps_record"] and await read_feeds_require_session(session)
    devices = await resolve_signed_in_targets(
        session,
        replace(classes, among=[uuid.UUID(device_id) for device_id in audience["devices"]]),
        now,
        session_required=to_sessions,
    )
    anonymous = (
        []
        if to_sessions
        else await resolve_target_device_ids(
            session, replace(classes, among=audience["anonymous_devices"])
        )
    )
    matched = len(audience["devices"])
    queued = len(devices) + len(anonymous)
    session.add(
        CustomPushSend(
            request_id=request_id,
            title=req.title,
            kind=kind,
            target_classes=",".join(audience["target_classes"]),
            total=queued,
        )
    )
    bulletin_id = None
    if audience["keeps_record"]:
        bulletin = Bulletin(
            source="custom_push",
            external_id=f"custom-{request_id}",
            source_url="",
            title=req.title,
            title_clean=req.title,
            summary=req.body,
            body_clean=req.body,
            canonical_org="server",
            content_tags=["server_notification"],
            importance="normal",
            posted_at=now,
            processing_state="processed",
            processing_attempts=0,
            is_deleted=False,
            dispatch_filter_json={
                "target_classes": audience["target_classes"],
                "user_id": None,
                "device_id": None,
                "list_id": None,
                "force_ring": req.force_ring,
                # The dispatcher sends to the anonymous devices this audience
                # holds (bulletins/dispatcher.py); the bulletin feed reads this row.
                "audience": request_id,
            },
        )
        session.add(bulletin)
        await session.flush()
        bulletin_id = bulletin.id
        # Delivered through push_jobs already: the subscription dispatcher
        # skips a bulletin with a match run.
        session.add(BulletinUserMatchRun(bulletin_id=bulletin_id))

    payload = build_custom_push_payload(
        title=req.title,
        body=req.body,
        force_ring=req.force_ring,
        notification_id=None if audience["keeps_record"] else request_id,
        bulletin_id=bulletin_id,
    )
    for chunk in batched(devices, INSERT_CHUNK_ROWS):
        await session.execute(
            pg_insert(PushJob)
            .values([custom_push_job(target, request_id, payload, now) for target in chunk])
            .on_conflict_do_nothing()
        )
    target_user_id, target_device_id = audience["target_user_id"], audience["target_device_id"]
    session.add(
        AdminAuditLog(
            actor=actor,
            action=ACTION,
            target_user_id=uuid.UUID(target_user_id) if target_user_id else None,
            target_device_id=uuid.UUID(target_device_id) if target_device_id else None,
            detail={
                "request_id": request_id,
                "kind": kind,
                "target_classes": audience["target_classes"],
                "list_id": audience["list_id"],
                "course_code": audience["course_code"],
                # Absent from an audience held before the rules were.
                "versions": audience.get("versions") or {},
                "term": audience["term"] if audience["course"] else None,
                "force_ring": req.force_ring,
                "matched": matched,
                "queued": queued,
                "reason": req.reason,
            },
        )
    )
    held.result = {
        "request_id": request_id,
        "kind": kind,
        "matched": matched,
        "queued": queued,
        "message": message,
    }
    # The signed-in devices are sent to; only their count is kept.
    held.subject = {**audience, "devices": matched}
    return _answer(held.result)


@admin_router.get("/{request_id}")
async def send_state(request_id: uuid.UUID, session: SessionDep) -> dict:
    """Whether the audience was sent to, and the send's answer if so. Waits
    for a send of it in progress."""
    held = await session.get(AdminPreview, request_id, with_for_update={"read": True})
    if held is None or held.action != ACTION:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="audience not found")
    if held.result is None:
        return {"sent": False}
    return {"sent": True, **_answer(held.result)}


async def _names_the_target(session: AsyncSession, reason: str, user_id: str | None) -> bool:
    """Whether `reason` holds the targeted student's id, in any case: the
    audit row keeps the reason, and never a student id."""
    if user_id is None:
        return False
    named = await session.scalar(
        select(User.id).where(
            User.id == uuid.UUID(user_id),
            User.student_id != "",
            func.strpos(reason.upper(), func.upper(User.student_id)) > 0,
        )
    )
    return named is not None
