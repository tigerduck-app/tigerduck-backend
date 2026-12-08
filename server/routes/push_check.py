"""The portal's push check (Q18, docs/portal/MOCK-SPEC.md 2.7): would one
device get a push of one kind now, and which condition blocks it. It
evaluates the push pipeline's own recipient rules (`recipient_rules` in
server/push/pipeline.py) for that device, then whether such a push is
scheduled. Nothing is sent."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select

from server.admin_audit import AdminAuditLog
from server.auth.models import (
    PUSH_JOB_PENDING_WHERE,
    DevicePushToken,
    PushJob,
    User,
    UserDevice,
)
from server.bulletins.user_dispatch import CHANNEL as BULLETIN_CHANNEL
from server.config import Settings
from server.db import SessionDep
from server.push.client_versions import schedules_reminders_locally
from server.push.dedupe import SCHEDULE_CHANNEL
from server.feed_access import read_feeds_require_session
from server.push.pipeline import (
    carries_bulletin,
    recipient_rules,
    send_cancel_reason,
    token_kind_for,
)
from server.push.reminders import CHANNEL as REMINDER_CHANNEL
from server.security import AdminActor, require_shared_secret
from server.sync.models import UserBulletinSubscription

admin_router = APIRouter(
    prefix="/admin/students/{user_id}",
    tags=["admin"],
    dependencies=[Depends(require_shared_secret)],
)

Kind = Literal["assignment_reminder", "bulletin", "live_activity", "sync_wake"]
# (channel, scenario) of the jobs of each kind; a None scenario is any.
_JOBS: dict[str, tuple[str, str | None]] = {
    "assignment_reminder": (REMINDER_CHANNEL, None),
    "bulletin": (BULLETIN_CHANNEL, None),
    "live_activity": (SCHEDULE_CHANNEL, None),
    "sync_wake": ("system", "sync_trigger"),
}
assert set(_JOBS) == set(Kind.__args__)
# The kinds that show a notification, which the system's permission can block;
# a Live Activity and a sync wake show none.
_SHOWN = {"assignment_reminder", "bulletin"}
# Pending jobs looked at past the ones the pipeline would cancel: a day of
# class starts at most.
_JOBS_LOOKED_AT = 50


class CheckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: uuid.UUID
    kind: Kind


def _check(id_: str, label: str, ok: bool, detail: str) -> dict:
    return {"id": id_, "label": label, "ok": ok, "detail": detail}


async def _next_job(
    session, user_id: uuid.UUID, device_id: uuid.UUID, kind: str, *, settings: Settings, now: datetime
) -> tuple[datetime | None, str | None]:
    """When the earliest pending job of `kind` this device would get goes out,
    the later of its fire time and the time the pipeline put it off to; one
    already due waits for the next round. When none would, the reason the
    pipeline would cancel the earliest or leave this device out of it."""
    channel, scenario = _JOBS[kind]
    send_at = func.greatest(PushJob.fire_at, PushJob.available_at)
    query = (
        select(PushJob, send_at)
        .where(
            # SQL text, so a generic plan still reads idx_push_jobs_user_pending.
            PUSH_JOB_PENDING_WHERE,
            PushJob.user_id == user_id,
            PushJob.channel == channel,
            or_(PushJob.device_id.is_(None), PushJob.device_id == device_id),
        )
        .order_by(send_at, PushJob.id)
    )
    if scenario is not None:
        query = query.where(PushJob.scenario == scenario)
    if kind == "live_activity":
        # A start, which goes to this device's push-to-start token; the
        # pipeline cancels a schedule job without a device.
        query = query.where(
            PushJob.device_id == device_id,
            PushJob.payload["kind"].astext.is_distinct_from("live_activity_end"),
        )
    if kind == "sync_wake":
        # The device whose change filed the wake is not woken.
        query = query.where(PushJob.payload["source_device_id"].astext.is_distinct_from(str(device_id)))
    skipped = None
    soonest = None
    for job, at in (await session.execute(query.limit(_JOBS_LOOKED_AT))).all():
        if soonest is not None and at >= soonest:
            break
        reason, held_until = await send_cancel_reason(
            session, job, device_id=device_id, settings=settings, now=now
        )
        if reason is not None:
            skipped = skipped or reason
            continue
        # A held start can go out after a later job.
        when = max(at, held_until) if held_until else at
        soonest = when if soonest is None else min(soonest, when)
    return soonest, None if soonest else skipped


@admin_router.post("/push-check")
async def push_check(
    user_id: uuid.UUID, body: CheckBody, actor: AdminActor, session: SessionDep, request: Request
) -> dict:
    user = await session.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "student not found")
    device = await session.get(UserDevice, body.device_id)
    if device is None or device.user_id != user_id:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "device_id is not this student's device"
        )
    now = datetime.now(UTC)
    channel, scenario = _JOBS[body.kind]
    token_kind = token_kind_for(channel, None)
    checks = []
    session_required = carries_bulletin(channel, None) and await read_feeds_require_session(session)
    for rule in recipient_rules(
        channel, scenario, token_kind, now, session_required=session_required
    ):
        met = await session.scalar(
            select(
                select(UserDevice.id)
                .outerjoin(DevicePushToken, DevicePushToken.device_id == UserDevice.id)
                .where(UserDevice.id == device.id, *rule.where)
                .exists()
            )
        )
        checks.append(_check(rule.id, rule.label, bool(met), "Yes" if met else "No"))
    if body.kind in _SHOWN:
        permission = device.notification_permission
        checks.append(
            _check(
                "notifications",
                "Notifications allowed",
                permission != "denied",
                (permission or "not reported").capitalize(),
            )
        )
    if body.kind == "assignment_reminder":
        # The pipeline leaves out a device that schedules its own reminders.
        local = schedules_reminders_locally(device.platform, device.app_version)
        checks.append(
            _check(
                "app_version",
                "App takes the server's reminders",
                not local,
                f"{device.platform} {device.app_version or 'unknown version'}",
            )
        )
    next_at = None
    if body.kind == "bulletin":
        # A bulletin is filed for a device whose subscription matches it.
        subscribed = await session.scalar(
            select(func.count()).where(
                UserBulletinSubscription.device_id == device.id,
                UserBulletinSubscription.enabled.is_(True),
                UserBulletinSubscription.deleted_at.is_(None),
            )
        )
        checks.append(_check("due", "Bulletin subscriptions", bool(subscribed), str(subscribed)))
    else:
        next_at, skipped = await _next_job(
            session, user_id, device.id, body.kind,
            settings=request.app.state.settings, now=now,
        )
        checks.append(
            _check(
                "due",
                "Something to send",
                next_at is not None,
                next_at.isoformat() if next_at else skipped or "Nothing scheduled",
            )
        )
    blocked = next((c for c in checks if not c["ok"]), None)
    session.add(
        AdminAuditLog(
            actor=actor,
            action="push.check",
            target_user_id=user_id,
            target_device_id=device.id,
            detail={"kind": body.kind},
        )
    )
    return {
        "verdict": "blocked" if blocked else "would_send",
        "blocked_by": blocked["label"] if blocked else None,
        "checks": checks,
        "next_at": next_at,
    }
