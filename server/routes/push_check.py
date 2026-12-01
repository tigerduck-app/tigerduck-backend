"""The portal's push check (Q18, docs/portal/MOCK-SPEC.md 2.7): would one
device get a push of one kind now, and which condition blocks it. It
evaluates the push pipeline's own recipient rules (`recipient_rules` in
server/push/pipeline.py) for that device, then whether such a push is
scheduled. Nothing is sent."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select

from server.admin_audit import AdminAuditLog
from server.auth.models import DevicePushToken, PushJob, PushJobStatus, User, UserDevice
from server.bulletins.user_dispatch import CHANNEL as BULLETIN_CHANNEL
from server.db import SessionDep
from server.sync.models import UserBulletinSubscription
from server.push.client_versions import schedules_reminders_locally
from server.push.course_reminders import CHANNEL as COURSE_CHANNEL
from server.push.dedupe import SCHEDULE_CHANNEL
from server.push.pipeline import recipient_rules, token_kind_for
from server.push.reminders import CHANNEL as REMINDER_CHANNEL
from server.security import AdminActor, require_shared_secret

admin_router = APIRouter(
    prefix="/admin/students/{user_id}",
    tags=["admin"],
    dependencies=[Depends(require_shared_secret)],
)

Kind = Literal["class_reminder", "assignment_reminder", "bulletin", "live_activity", "sync_wake"]
# (channel, scenario) of the jobs of each kind; a None scenario is any.
_JOBS: dict[str, tuple[str, str | None]] = {
    "class_reminder": (COURSE_CHANNEL, None),
    "assignment_reminder": (REMINDER_CHANNEL, None),
    "bulletin": (BULLETIN_CHANNEL, None),
    "live_activity": (SCHEDULE_CHANNEL, None),
    "sync_wake": ("system", "sync_trigger"),
}
assert set(_JOBS) == set(Kind.__args__)
# The kinds that show a notification, which the system's permission can block;
# a Live Activity and a sync wake show none.
_SHOWN = {"class_reminder", "assignment_reminder", "bulletin"}


class CheckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: uuid.UUID
    kind: Kind


def _check(id_: str, label: str, ok: bool, detail: str) -> dict:
    return {"id": id_, "label": label, "ok": ok, "detail": detail}


async def _next_job(session, user_id: uuid.UUID, device_id: uuid.UUID, kind: str):
    """The earliest pending job of `kind` this device would get; one already
    due waits for the next round."""
    channel, scenario = _JOBS[kind]
    query = select(func.min(PushJob.fire_at)).where(
        PushJob.user_id == user_id,
        PushJob.channel == channel,
        PushJob.status == PushJobStatus.pending.value,
        or_(PushJob.device_id.is_(None), PushJob.device_id == device_id),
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
    return await session.scalar(query)


@admin_router.post("/push-check")
async def push_check(
    user_id: uuid.UUID, body: CheckBody, actor: AdminActor, session: SessionDep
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
    for rule in recipient_rules(channel, scenario, token_kind, now):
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
            )
        )
        checks.append(_check("due", "Bulletin subscriptions", bool(subscribed), str(subscribed)))
    else:
        next_at = await _next_job(session, user_id, device.id, body.kind)
        checks.append(
            _check(
                "due",
                "Something to send",
                next_at is not None,
                next_at.isoformat() if next_at else "Nothing scheduled",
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
