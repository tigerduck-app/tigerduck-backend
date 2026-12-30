"""The portal's interventions on one student (docs/portal/MOCK-SPEC.md 2.7).

A preview names what an action would change; a run recomputes it under the
account's lock, refuses (409) when what the operator saw changed, then makes
the change, its `student_interventions` row and its audit row in one
transaction. The audit row keeps only the reason code (Q57). No intervention
sends a notice of its own (Q9); a resend or a test push does reach the
student, as the preview says.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, get_args

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from server.academic_calendar.terms import SCHOOL_TZ
from server.admin_audit import AdminAuditLog, AdminPreview
from server.auth.models import (
    OVERRIDABLE_SWITCHES,
    REASON_CODES,
    SWITCH_COLUMNS,
    AdminSyncOverride,
    AuthSession,
    CredentialStatus,
    ExternalAccount,
    ExternalAccountCredential,
    PushJob,
    SessionRevokedReason,
    StudentIntervention,
    User,
    UserDevice,
)
from server.auth.service import lock_accounts, lock_contest, revoke_contest
from server.db import SessionDep, storable_text
from server.pen_pals import pairings
from server.pen_pals.models import PenPalPairing, PenPalSuspension
from server.push.dedupe import SCHEDULE_CHANNEL
from server.push.job_payloads import build_custom_push_payload
from server.push.custom_push_targeting import (
    TargetClass,
    TargetFilter,
    custom_push_job,
    resolve_signed_in_targets,
)
from server.routes.user_devices import sign_out_device
from server.security import AdminActor, require_shared_secret
from server.sync.changelog import lock_sync_state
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
    "end_pen_pal",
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
    "end_pen_pal": "pen_pal.end",
}
UNDO_AUDIT_ACTION = "sync_switch.undo"
# The held preview a run takes (`AdminPreview`), and how long it holds.
PREVIEW_ACTION = "student.intervene"
PREVIEW_TTL = timedelta(minutes=15)
# A Live Activity update or a sync trigger is not a message a student reads.
_NOT_RESENT = {SCHEDULE_CHANNEL}
_NOT_RESENT_SCENARIOS = {"sync_trigger"}
# What a test push shows on the student's device.
TEST_PUSH_TITLE = "TigerDuck"
TEST_PUSH_BODY = "測試通知 Test notification"


BIGINT_MAX = 2**63 - 1


class InterventionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Action
    device_id: uuid.UUID | None = None
    session_id: int | None = Field(default=None, ge=1, le=BIGINT_MAX)
    push_job_id: int | None = Field(default=None, ge=1, le=BIGINT_MAX)
    switch: Switch | None = None
    value: bool | None = None
    pairing_id: uuid.UUID | None = None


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


class RunBody(UndoBody):
    # The preview's id: the run takes the intervention it holds.
    request_id: uuid.UUID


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


async def _device(ctx: Context, *, lock: bool = False) -> UserDevice:
    if ctx.body.device_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "device_id is required")
    device = await ctx.session.get(UserDevice, ctx.body.device_id, with_for_update=True if lock else None)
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
    # The device before its override, the order the app's own switch report
    # takes them in (server/auth/switch_overrides.py apply_app_switches).
    device = await _device(ctx, lock=True)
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
    if ctx.body.device_id is not None:
        device = await _device(ctx)
    else:
        device = await ctx.session.get(UserDevice, job.device_id) if job.device_id else None
    device_id = device.id if device is not None else job.device_id

    async def run() -> None:
        resend = uuid.uuid4().hex
        payload = job.payload
        # The apps show a popup once per `notification_id`.
        if payload.get("notification_id"):
            payload = {**payload, "notification_id": resend}
        ctx.session.add(
            PushJob(
                user_id=ctx.user.id,
                device_id=device_id,
                # The original's key first, which the pipeline and the
                # portal's counts read by its parts.
                dedupe_key=f"{job.dedupe_key.split(':resend:')[0]}:resend:{resend}",
                channel=job.channel,
                scenario=job.scenario,
                fire_at=ctx.now,
                available_at=ctx.now,
                payload=payload,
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
    # As the portal's custom push to this one device would find it.
    targets = await resolve_signed_in_targets(
        ctx.session,
        TargetFilter(target_classes=list(get_args(TargetClass)), device_id=str(device.id)),
        ctx.now,
    )
    if not targets:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "this device takes no custom push: no push token, or server push is off",
        )

    async def run() -> None:
        request_id = uuid.uuid4().hex
        payload = build_custom_push_payload(
            title=TEST_PUSH_TITLE, body=TEST_PUSH_BODY, force_ring=False, notification_id=request_id
        )
        ctx.session.add(PushJob(**custom_push_job(targets[0], f"test-{request_id}", payload, ctx.now)))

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
    # Held through the delete, so an upload cannot add rows the operator did not see.
    await lock_sync_state(ctx.session, ctx.user.id)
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


async def _end_pen_pal(ctx: Context) -> Plan:
    """Names the pairing by its id and not the other student: the history
    row outlives that student's account, and must not keep who they were
    paired with."""
    if ctx.body.pairing_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "pairing_id is required")
    pairing = await ctx.session.get(PenPalPairing, ctx.body.pairing_id)
    if pairing is None or ctx.user.id not in (pairing.low_user_id, pairing.high_user_id):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "pairing_id is not this student's pairing"
        )

    async def run() -> None:
        # A student's own ending can land between the read above and here.
        if not await pairings.end(ctx.session, pairing.id):
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This changed since the preview. Nothing was changed."
            )

    return Plan(
        title="End pen pal pairing",
        target=f"Pairing {pairing.id.hex[:8]}",
        rows=[("Pairing", f"Paired {pairing.paired_at.astimezone(SCHOOL_TZ):%Y-%m-%d}", "Ended")],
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
    "end_pen_pal": _end_pen_pal,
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


async def _commit(session: AsyncSession) -> None:
    try:
        await session.commit()
    except IntegrityError as e:
        # Another run on the same device's switch won the race.
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This changed since the preview. Nothing was changed."
        ) from e


async def _entry_of(session: AsyncSession, intervention_id: int) -> dict:
    """The entry of an intervention as it stands now."""
    row = await session.get(StudentIntervention, intervention_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "intervention not found")
    override = await session.get(AdminSyncOverride, row.override_id) if row.override_id else None
    undo = None
    if override is not None:
        undo = "undone" if row.undone_by else ("available" if override.released_at is None else "released")
    return _entry(row, undo=undo)


def _saw_the_same(expect: dict, plan: Plan) -> bool:
    shown = plan.shown()
    said = [r.get("before") for r in expect.get("rows") or []]
    return said == [r["before"] for r in shown["rows"]] and expect.get("removes") == shown["removes"]


@admin_router.get("/pen-pals")
async def pen_pals(user_id: uuid.UUID, session: SessionDep) -> dict:
    """The student's pairings, oldest first: who with and since when, and the
    suspension that stops new ones. What each allows and the nicknames are
    the students' own and are not here."""
    student = await _student(session, user_id)
    suspension = await session.scalar(
        select(PenPalSuspension).where(
            PenPalSuspension.student_id == student.student_id, PenPalSuspension.lifted_at.is_(None)
        )
    )
    rows = await session.execute(pairings.with_other(user_id).order_by(PenPalPairing.paired_at, PenPalPairing.id))
    return {
        "pen_pals": [
            {
                "id": str(pairing.id),
                "user_id": str(other.id),
                "student_id": other.student_id,
                "paired_at": pairing.paired_at,
            }
            for pairing, other in rows
        ],
        "suspension": suspension
        and {"id": suspension.id, "since": suspension.since, "by": suspension.by, "reason": suspension.reason},
    }


@admin_router.post("/interventions/preview")
async def preview(
    user_id: uuid.UUID, body: InterventionBody, request: Request, actor: AdminActor, session: SessionDep
) -> dict:
    """The intervention's before and after, held for one run as `request_id`."""
    ctx = await _context(request, session, user_id, body, actor)
    shown = (await PLANS[body.action](ctx)).shown()
    await session.rollback()
    held = AdminPreview(
        id=uuid.uuid4(),
        action=PREVIEW_ACTION,
        expires_at=ctx.now + PREVIEW_TTL,
        subject={"user_id": str(user_id), "body": body.model_dump(mode="json"), "shown": shown},
    )
    session.add(held)
    return {**shown, "request_id": held.id.hex, "expires_at": held.expires_at}


@admin_router.post("/interventions")
async def intervene(
    user_id: uuid.UUID, body: RunBody, request: Request, actor: AdminActor, session: SessionDep
) -> dict:
    """Runs the held preview once; a repeat answers with the first run."""
    held = await session.get(AdminPreview, body.request_id, with_for_update=True)
    if held is None or held.action != PREVIEW_ACTION or held.subject["user_id"] != str(user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "preview not found")
    # The reason's text stays in student_interventions, which goes with the account.
    why = [body.reason_code, hashlib.sha256(body.reason.encode()).hexdigest()]
    if held.result is not None:
        if held.result["why"] != why:
            raise HTTPException(status.HTTP_409_CONFLICT, "already run with a different reason")
        return {"entry": await _entry_of(session, held.result["intervention_id"])}
    if held.expires_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_410_GONE, "preview expired")
    action = InterventionBody.model_validate(held.subject["body"])
    ctx = await _context(request, session, user_id, action, actor)
    changed = HTTPException(
        status.HTTP_409_CONFLICT, "This changed since the preview. Nothing was changed."
    )
    try:
        plan = await PLANS[action.action](ctx)
    except HTTPException as refused:
        # The preview took this body, so what it names has gone since.
        if refused.status_code != status.HTTP_422_UNPROCESSABLE_ENTITY:
            raise
        raise changed from None
    if not _saw_the_same(held.subject["shown"], plan):
        raise changed
    if plan.run is not None:
        await plan.run()
    row = _record(
        ctx, plan, action.action, body.reason_code, body.reason,
        override_id=plan.made.get("override_id"),
    )
    _audit(ctx, AUDIT_ACTION[action.action], body.reason_code, plan.device_id)
    try:
        await session.flush()
    except IntegrityError as e:
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This changed since the preview. Nothing was changed."
        ) from e
    await session.refresh(row)
    entry = _entry(row, undo="available" if row.override_id else None)
    held.result = {"intervention_id": row.id, "why": why}
    await _commit(session)
    return {"entry": entry}


@admin_router.post("/interventions/{intervention_id}/undo")
async def undo(
    user_id: uuid.UUID,
    intervention_id: Annotated[int, Path(ge=1, le=BIGINT_MAX)],
    body: UndoBody,
    request: Request,
    actor: AdminActor,
    session: SessionDep,
) -> dict:
    ctx = await _context(request, session, user_id, InterventionBody(action="sync_switch"), actor)
    done = await session.get(StudentIntervention, intervention_id, with_for_update=True)
    if done is None or done.user_id != ctx.user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "intervention not found")
    if done.device_id is not None:
        await session.get(UserDevice, done.device_id, with_for_update=True)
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
        ctx, plan, "sync_switch", body.reason_code, body.reason, override_id=None
    )
    _audit(ctx, UNDO_AUDIT_ACTION, body.reason_code, override.device_id)
    await session.flush()
    done.undone_by = row.id
    await session.refresh(row)
    entry = _entry(row, undo=None)
    await _commit(session)
    return {"entry": entry}
