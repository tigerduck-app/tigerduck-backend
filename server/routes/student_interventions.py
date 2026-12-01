"""The portal's interventions on one student (docs/portal/MOCK-SPEC.md 2.7).

A preview names what an action would change; a run recomputes it under the
account's lock, refuses (409) when what the operator saw changed, then makes
the change, its `student_interventions` row and its audit row in one
transaction. The audit row keeps only the reason code (Q57). No intervention
sends a notice of its own (Q9); a resend or a test push does reach the
student, as the preview says.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from server.admin_audit import AdminAuditLog
from server.auth.models import (
    OVERRIDABLE_SWITCHES,
    REASON_CODES,
    SWITCH_COLUMNS,
    AdminSyncOverride,
    AuthSession,
    CredentialStatus,
    DevicePushToken,
    ExternalAccount,
    ExternalAccountCredential,
    PushJob,
    PushTokenKind,
    SessionRevokedReason,
    StudentIntervention,
    User,
    UserDevice,
)
from server.auth.service import lock_accounts, lock_contest, revoke_contest
from server.db import SessionDep, storable_text
from server.push.dedupe import SCHEDULE_CHANNEL
from server.push.job_payloads import build_custom_push_payload
from server.push.pipeline import deliverable
from server.routes.user_devices import sign_out_device
from server.security import AdminActor, require_shared_secret
from server.sync.shared_data import count_shared_data, delete_shared_data
from server.syncjobs.executor import recover_stale_jobs
from server.syncjobs.credentials import revive_credentials
from server.syncjobs.models import SyncJob, SyncJobStatus, SyncPolicy
from server.syncjobs.provisioning import request_run

admin_router = APIRouter(
    prefix="/admin/students/{user_id}",
    tags=["admin"],
    dependencies=[Depends(require_shared_secret)],
)

Action = Literal[
    "sync_switch",
    "rerun_sync",
    "clear_stuck_jobs",
    "resend_push",
    "test_push",
    "end_session",
    "deregister_device",
    "reset_moodle_sign_in",
    "delete_sync_data",
]
Switch = Literal["cloud_sync", "server_push", "bulletin_push"]
ReasonCode = Literal["student_request", "support_case", "bug_investigation", "data_repair", "test"]
assert set(ReasonCode.__args__) == set(REASON_CODES)
assert set(Switch.__args__) == set(OVERRIDABLE_SWITCHES)

SWITCH_LABEL = {"cloud_sync": "Cloud sync", "server_push": "Server push", "bulletin_push": "Bulletin push"}
# The audit action of each intervention.
AUDIT_ACTION = {
    "sync_switch": "sync_switch.override",
    "rerun_sync": "sync.rerun",
    "clear_stuck_jobs": "sync.clear_stuck",
    "resend_push": "push.resend",
    "test_push": "push.test",
    "end_session": "session.end",
    "deregister_device": "device.deregister",
    "reset_moodle_sign_in": "moodle.reset_sign_in",
    "delete_sync_data": "sync_data.delete",
}
UNDO_AUDIT_ACTION = "sync_switch.undo"
# A Live Activity update or a sync trigger is not a message a student reads.
_NOT_RESENT = {SCHEDULE_CHANNEL}
_NOT_RESENT_SCENARIOS = {"sync_trigger"}
# What a test push shows on the student's device.
TEST_PUSH_TITLE = "TigerDuck"
TEST_PUSH_BODY = "測試通知 Test notification"


class InterventionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Action
    device_id: uuid.UUID | None = None
    session_id: int | None = None
    push_job_id: int | None = None
    switch: Switch | None = None
    value: bool | None = None


def _reason(value: str) -> str:
    value = storable_text(value).strip()
    if not value or "\n" in value or "\r" in value:
        raise ValueError("reason must be one line of text")
    return value


Reason = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_reason)]


class UndoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason_code: ReasonCode
    reason: Reason
    # The portal's id for this confirmation: a retried request answers the
    # first run instead of running again.
    request_id: uuid.UUID


class RunBody(InterventionBody):
    reason_code: ReasonCode
    reason: Reason
    request_id: uuid.UUID
    # The preview the operator confirmed; its before values must still hold.
    expect: dict


@dataclass
class Plan:
    title: str
    target: str
    rows: list[tuple[str, str, str]]
    run: Callable[[], Awaitable[None]] | None = None
    removes: list[tuple[str, int]] | None = None
    notifies: bool = False
    device_id: uuid.UUID | None = None
    # What the run leaves for the history row, such as the override it made.
    made: dict = field(default_factory=dict)

    def shown(self) -> dict:
        return {
            "title": self.title,
            "target": self.target,
            "rows": [{"label": label, "before": b, "after": a} for label, b, a in self.rows],
            "removes": (
                None
                if self.removes is None
                else [{"label": label, "count": n} for label, n in self.removes]
            ),
            "notifies": self.notifies,
        }


@dataclass
class Context:
    session: AsyncSession
    user: User
    body: InterventionBody
    actor: str
    now: datetime
    stale_lock: timedelta


def _on(value: bool) -> str:
    return "On" if value else "Off"


def _device_label(device: UserDevice) -> str:
    return f"{device.device_model or device.platform} {device.client_device_id[:6]}"


async def _device(ctx: Context) -> UserDevice:
    if ctx.body.device_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "device_id is required")
    device = await ctx.session.get(UserDevice, ctx.body.device_id)
    if device is None or device.user_id != ctx.user.id or device.deleted_at is not None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "device_id is not this student's device"
        )
    return device


async def _held(session: AsyncSession, device_id: uuid.UUID, switch: str) -> AdminSyncOverride | None:
    return (
        await session.execute(
            select(AdminSyncOverride)
            .where(
                AdminSyncOverride.device_id == device_id,
                AdminSyncOverride.switch == switch,
                AdminSyncOverride.released_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()


async def _sync_switch(ctx: Context) -> Plan:
    body = ctx.body
    if body.switch is None or body.value is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "switch and value are required")
    device = await _device(ctx)
    app_value = getattr(device, SWITCH_COLUMNS[body.switch])
    held = await _held(ctx.session, device.id, body.switch)
    now_value, source = (held.value, "admin") if held else (app_value, "app")
    label = SWITCH_LABEL[body.switch]

    async def run() -> None:
        # A later override replaces the one that holds; the app's value is
        # still the one from before either.
        if held is not None:
            held.released_at, held.released_by = ctx.now, "replaced"
            await ctx.session.flush()
        override = AdminSyncOverride(
            user_id=ctx.user.id,
            device_id=device.id,
            switch=body.switch,
            value=body.value,
            app_value_before=app_value,
            created_by=ctx.actor,
        )
        ctx.session.add(override)
        await ctx.session.flush()
        plan.made = {"override_id": override.id, "switch": body.switch}

    plan = Plan(
        title=f"Set {label} {_on(body.value)}",
        target=_device_label(device),
        rows=[(label, f"{_on(now_value)} ({source})", f"{_on(body.value)} (admin)")],
        run=run,
        device_id=device.id,
    )
    return plan


async def _jobs(ctx: Context) -> list[SyncJob]:
    return list(
        (
            await ctx.session.execute(
                select(SyncJob)
                .where(SyncJob.user_id == ctx.user.id)
                .order_by(SyncJob.job_type)
                .with_for_update()
            )
        ).scalars()
    )


def _tally(jobs: list[SyncJob]) -> str:
    counts: dict[str, int] = {}
    for job in jobs:
        counts[job.status] = counts.get(job.status, 0) + 1
    return ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "None"


async def _rerun_sync(ctx: Context) -> Plan:
    jobs = await _jobs(ctx)
    # A running job is already syncing; a disabled one waits for a sign-in,
    # which reset_moodle_sign_in answers.
    rerun = [j for j in jobs if j.status in (SyncJobStatus.pending.value, SyncJobStatus.failed.value)]
    if not rerun:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "no sync job to run again")
    # The worker claims no job of a policy that is off.
    off = set(
        (
            await ctx.session.execute(
                select(SyncPolicy.job_type).where(
                    SyncPolicy.job_type.in_([j.job_type for j in rerun]), SyncPolicy.enabled.is_(False)
                )
            )
        ).scalars()
    )
    after = f"{len(rerun)} queued now"
    if off:
        after += f"; policy off: {', '.join(sorted(off))}"

    async def run() -> None:
        for job in rerun:
            request_run(job, ctx.now)

    return Plan(
        title="Re-run Moodle sync",
        target="Sync jobs",
        rows=[("Sync jobs", _tally(jobs), after)],
        run=run,
    )


async def _clear_stuck_jobs(ctx: Context) -> Plan:
    cutoff = ctx.now - ctx.stale_lock
    stuck = [
        j
        for j in await _jobs(ctx)
        if j.status == SyncJobStatus.running.value and j.locked_at is not None and j.locked_at < cutoff
    ]
    if not stuck:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "no sync job is stuck")

    # A stale lock counts as an attempt (`recover_stale_jobs`), so a job at
    # its last attempt fails rather than runs again.
    failing = sum(1 for j in stuck if j.attempts + 1 >= j.max_attempts)
    after = f"{len(stuck) - failing} requeued" + (f", {failing} failed at the attempt limit" if failing else "")

    async def run() -> None:
        await recover_stale_jobs(ctx.session, cutoff, ctx.now, user_id=ctx.user.id)

    return Plan(
        title="Clear stuck sync jobs",
        target="Sync jobs",
        rows=[("Stuck jobs", f"{len(stuck)}: {', '.join(j.job_type for j in stuck)}", after)],
        run=run,
    )


async def _resend_push(ctx: Context) -> Plan:
    if ctx.body.push_job_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "push_job_id is required")
    job = await ctx.session.get(PushJob, ctx.body.push_job_id)
    if job is None or job.user_id != ctx.user.id:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "push_job_id is not this student's push"
        )
    if job.channel in _NOT_RESENT or job.scenario in _NOT_RESENT_SCENARIOS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "this push cannot be resent")
    device = await _device(ctx) if ctx.body.device_id is not None else None
    device_id = device.id if device is not None else job.device_id

    async def run() -> None:
        ctx.session.add(
            PushJob(
                user_id=ctx.user.id,
                device_id=device_id,
                # The original's key first, which the pipeline and the
                # portal's counts read by its parts.
                dedupe_key=f"{job.dedupe_key}:resend:{uuid.uuid4().hex}",
                channel=job.channel,
                scenario=job.scenario,
                fire_at=ctx.now,
                available_at=ctx.now,
                payload=job.payload,
            )
        )

    return Plan(
        title="Resend push",
        target=_device_label(device) if device is not None else "Every device",
        rows=[(f"Push {job.id}", job.status.capitalize(), "Sent again now")],
        run=run,
        notifies=True,
        device_id=device_id,
    )


async def _test_push(ctx: Context) -> Plan:
    device = await _device(ctx)
    reachable = await ctx.session.scalar(
        select(
            select(DevicePushToken.id)
            .join(UserDevice, UserDevice.id == DevicePushToken.device_id)
            .where(UserDevice.id == device.id, *deliverable(PushTokenKind.standard.value, ctx.now))
            .exists()
        )
    )
    if not reachable:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "this device has no push token to send to")

    async def run() -> None:
        request_id = uuid.uuid4().hex
        ctx.session.add(
            PushJob(
                user_id=ctx.user.id,
                device_id=device.id,
                dedupe_key=f"custom:test-{request_id}:{device.id}",
                channel="custom",
                scenario="custom",
                fire_at=ctx.now,
                available_at=ctx.now,
                payload=build_custom_push_payload(
                    title=TEST_PUSH_TITLE,
                    body=TEST_PUSH_BODY,
                    force_ring=False,
                    notification_id=request_id,
                ),
            )
        )

    return Plan(
        title="Send a test push",
        target=_device_label(device),
        rows=[("Test push", "—", "Sent now")],
        run=run,
        notifies=True,
        device_id=device.id,
    )


async def _end_session(ctx: Context) -> Plan:
    if ctx.body.session_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "session_id is required")
    # In the order a refresh locks them, after the account.
    await lock_contest(ctx.session, ctx.body.session_id)
    auth = await ctx.session.get(AuthSession, ctx.body.session_id)
    if (
        auth is None
        or auth.user_id != ctx.user.id
        or auth.revoked_at is not None
        or auth.expires_at <= ctx.now
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "session_id is not this student's live session"
        )
    device = await ctx.session.get(UserDevice, auth.device_id) if auth.device_id else None

    async def run() -> None:
        await revoke_contest(ctx.session, auth.id, ctx.now, SessionRevokedReason.admin_revoked)

    return Plan(
        title="End session",
        target=_device_label(device) if device is not None else f"Session {auth.id}",
        rows=[
            ("Session", f"Active, expires {auth.expires_at.date().isoformat()}", "Ended; the app signs in again")
        ],
        run=run,
        device_id=auth.device_id,
    )


async def _deregister_device(ctx: Context) -> Plan:
    device = await _device(ctx)

    async def run() -> None:
        await sign_out_device(ctx.session, device, ctx.now)

    return Plan(
        title="Deregister device",
        target=_device_label(device),
        rows=[("Registration", "Registered", "Deregistered; push tokens invalidated")],
        run=run,
        device_id=device.id,
    )


async def _reset_moodle_sign_in(ctx: Context) -> Plan:
    account = (
        await ctx.session.execute(
            select(ExternalAccount).where(ExternalAccount.user_id == ctx.user.id).order_by(ExternalAccount.id)
        )
    ).scalars().first()
    if account is None or account.credential_status == CredentialStatus.active.value:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "the Moodle sign-in has not failed")
    stored = await ctx.session.scalar(
        select(func.count())
        .select_from(ExternalAccountCredential)
        .where(ExternalAccountCredential.external_account_id == account.id)
    )
    # Without a stored token the next sync fails at once (credential_missing).
    if not stored:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "No Moodle token is stored; the student signs in again in the app."
        )
    since = account.last_auth_failure_at
    before = f"Failed{f' since {since.date().isoformat()}' if since else ''} ({account.last_auth_error or 'unknown'})"

    async def run() -> None:
        await revive_credentials(ctx.session, account)

    return Plan(
        title="Reset Moodle sign-in",
        target="School account",
        rows=[("Moodle sign-in", before, "Active; the next sync tries again")],
        run=run,
    )


async def _delete_sync_data(ctx: Context) -> Plan:
    counts = await count_shared_data(ctx.session, ctx.user.id)

    async def run() -> None:
        await delete_shared_data(
            ctx.session, ctx.user.id, courses=True, assignment_marks=True, assignments=True
        )

    return Plan(
        title="Delete shared sync data",
        target="Every device of this student",
        rows=[("Shared sync data", "Stored", "Deleted; devices upload again when sync is on")],
        removes=counts,
        run=run,
    )


PLANS: dict[str, Callable[[Context], Awaitable[Plan]]] = {
    "sync_switch": _sync_switch,
    "rerun_sync": _rerun_sync,
    "clear_stuck_jobs": _clear_stuck_jobs,
    "resend_push": _resend_push,
    "test_push": _test_push,
    "end_session": _end_session,
    "deregister_device": _deregister_device,
    "reset_moodle_sign_in": _reset_moodle_sign_in,
    "delete_sync_data": _delete_sync_data,
}
assert set(PLANS) == set(Action.__args__) == set(AUDIT_ACTION)


async def _student(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await session.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "student not found")
    return user


async def _context(
    request: Request, session: AsyncSession, user_id: uuid.UUID, body: InterventionBody, actor: str
) -> Context:
    # Before anything of the student's, as every sign-in and sign-out takes it.
    await lock_accounts(session, user_id)
    user = await _student(session, user_id)
    settings = request.app.state.settings
    return Context(
        session=session,
        user=user,
        body=body,
        actor=actor,
        now=datetime.now(UTC),
        stale_lock=timedelta(minutes=settings.sync_job_stale_lock_minutes),
    )


def _record(
    ctx: Context,
    plan: Plan,
    action: str,
    reason_code: str,
    reason: str,
    *,
    override_id: int | None,
    request_id: uuid.UUID,
) -> StudentIntervention:
    after: dict = {"value": plan.rows[0][2], "rows": plan.shown()["rows"], "removes": plan.shown()["removes"]}
    if "switch" in plan.made:
        after["switch"] = plan.made["switch"]
    row = StudentIntervention(
        user_id=ctx.user.id,
        device_id=plan.device_id,
        override_id=override_id,
        action=action,
        reason_code=reason_code,
        reason=reason,
        before={"title": plan.title, "target": plan.target, "value": plan.rows[0][1]},
        after=after,
        actor=ctx.actor,
        request_id=request_id,
    )
    ctx.session.add(row)
    return row


def _audit(ctx: Context, action: str, reason_code: str, device_id: uuid.UUID | None) -> None:
    ctx.session.add(
        AdminAuditLog(
            actor=ctx.actor,
            action=action,
            target_user_id=ctx.user.id,
            target_device_id=device_id,
            reason_code=reason_code,
        )
    )


def _entry(row: StudentIntervention, *, undo: str | None) -> dict:
    return {
        "id": f"i{row.id}",
        "at": row.created_at,
        "kind": "intervention",
        "title": row.before["title"],
        "detail": row.before.get("target"),
        "tone": "ok",
        "status": "Undone" if undo == "undone" else "Done",
        "device_id": str(row.device_id) if row.device_id else None,
        "intervention": {
            "id": str(row.id),
            "action": row.action,
            "actor": row.actor,
            "reason_code": row.reason_code,
            "reason": row.reason,
            "before": row.before.get("value", ""),
            "after": row.after.get("value", ""),
            "undo": undo,
            **({"switch": row.after["switch"]} if row.after.get("switch") else {}),
        },
    }


async def _answered(session: AsyncSession, user_id: uuid.UUID, request_id: uuid.UUID) -> dict | None:
    """The entry of the run this request already made, if it made one."""
    done = (
        await session.execute(
            select(StudentIntervention).where(StudentIntervention.request_id == request_id)
        )
    ).scalar_one_or_none()
    if done is None:
        return None
    if done.user_id != user_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "request_id was used for another student")
    override = await session.get(AdminSyncOverride, done.override_id) if done.override_id else None
    undo = None
    if override is not None:
        undo = "undone" if done.undone_by else ("available" if override.released_at is None else "released")
    return _entry(done, undo=undo)


async def _commit(session: AsyncSession) -> None:
    try:
        await session.commit()
    except IntegrityError as e:
        # Another run on the same device's switch, or the same request, won the race.
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This changed since the preview. Nothing was changed."
        ) from e


def _saw_the_same(expect: dict, plan: Plan) -> bool:
    shown = plan.shown()
    said = [r.get("before") for r in expect.get("rows") or []]
    return said == [r["before"] for r in shown["rows"]] and expect.get("removes") == shown["removes"]


@admin_router.post("/interventions/preview")
async def preview(
    user_id: uuid.UUID, body: InterventionBody, request: Request, actor: AdminActor, session: SessionDep
) -> dict:
    ctx = await _context(request, session, user_id, body, actor)
    plan = await PLANS[body.action](ctx)
    await session.rollback()
    return plan.shown()


@admin_router.post("/interventions")
async def intervene(
    user_id: uuid.UUID, body: RunBody, request: Request, actor: AdminActor, session: SessionDep
) -> dict:
    ctx = await _context(request, session, user_id, body, actor)
    if (first := await _answered(session, user_id, body.request_id)) is not None:
        return {"entry": first}
    plan = await PLANS[body.action](ctx)
    if not _saw_the_same(body.expect, plan):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This changed since the preview. Nothing was changed."
        )
    if plan.run is not None:
        await plan.run()
    row = _record(
        ctx, plan, body.action, body.reason_code, body.reason,
        override_id=plan.made.get("override_id"), request_id=body.request_id,
    )
    _audit(ctx, AUDIT_ACTION[body.action], body.reason_code, plan.device_id)
    try:
        await session.flush()
    except IntegrityError as e:
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This changed since the preview. Nothing was changed."
        ) from e
    await session.refresh(row)
    entry = _entry(row, undo="available" if row.override_id else None)
    await _commit(session)
    return {"entry": entry}


@admin_router.post("/interventions/{intervention_id}/undo")
async def undo(
    user_id: uuid.UUID,
    intervention_id: int,
    body: UndoBody,
    request: Request,
    actor: AdminActor,
    session: SessionDep,
) -> dict:
    ctx = await _context(request, session, user_id, InterventionBody(action="sync_switch"), actor)
    if (first := await _answered(session, user_id, body.request_id)) is not None:
        return {"entry": first}
    done = await session.get(StudentIntervention, intervention_id, with_for_update=True)
    if done is None or done.user_id != ctx.user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "intervention not found")
    override = (
        await session.get(AdminSyncOverride, done.override_id, with_for_update=True)
        if done.override_id
        else None
    )
    if override is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only a sync switch override can be undone.")
    if done.undone_by is not None or override.released_at is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "The value changed since the override. Nothing was undone."
        )
    override.released_at, override.released_by = ctx.now, "undo"
    device = await session.get(UserDevice, override.device_id)
    label = SWITCH_LABEL[override.switch]
    plan = Plan(
        title="Override undone",
        target=_device_label(device) if device is not None else "",
        rows=[
            (
                label,
                f"{_on(override.value)} (admin)",
                f"{_on(getattr(device, SWITCH_COLUMNS[override.switch]))} (app)" if device else "app",
            )
        ],
        device_id=override.device_id,
    )
    row = _record(
        ctx, plan, "sync_switch", body.reason_code, body.reason, override_id=None, request_id=body.request_id
    )
    _audit(ctx, UNDO_AUDIT_ACTION, body.reason_code, override.device_id)
    await session.flush()
    done.undone_by = row.id
    await session.refresh(row)
    entry = _entry(row, undo=None)
    await _commit(session)
    return {"entry": entry}
