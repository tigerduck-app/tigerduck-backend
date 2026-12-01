"""Crash reports from the apps (docs/portal/MOCK-SPEC.md 3.2), on `/v4` only:
a signed-in app's with its session, a signed-out one's with the secret its
anonymous registration bound. A report keeps its exception type and top
frames; a field the body does not name, such as a message or a reason, is
refused (Q60)."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.dependencies import AnyAppVersionDep
from server.auth.models import CRASH_RETENTION_DAYS, CrashReport, UserDevice
from server.auth.rate_limit import SlidingWindowLimiter
from server.auth.schemas import AppBuild, DeviceSecret
from server.db import SessionDep, in_array
from server.models import DeviceRegistration
from server.routes.auth import _client_ip
from server.routes.user_devices import refuse_secret, secret_matches

router = APIRouter(prefix="/crashes", tags=["crashes"])

MAX_REPORTS = 20
MAX_FRAMES = 64
# Uploads per device, and per address for signed-out ones, in
# `UPLOAD_WINDOW_SECONDS`. An app sends what it kept once a launch, and a
# campus shares a few addresses.
UPLOAD_MAX_CALLS = 10
UPLOAD_IP_MAX_CALLS = 300
UPLOAD_WINDOW_SECONDS = 3600
# Reports a device stores in a day; past it the rest are refused, so a looping
# app cannot fill the table.
DEVICE_DAILY_MAX = 50
# Reports a day of every signed-out device together that name no account:
# anyone can register a new device id, so the per-device cap does not bound them.
ANONYMOUS_DAILY_MAX = 1000
# Namespace ("TDCR") of the per-device upload lock, in the two-int4 key form of
# the sign-in lock in server/auth/service.py.
_UPLOAD_LOCK = 0x54444352
# Its second key for the signed-out uploads' shared count, taken before a device's.
_SIGNED_OUT_KEY = 0

# One line of text: Postgres text cannot hold a NUL.
Line = Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f\x7f]*$")]


class CrashFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image: Line = Field(min_length=1, max_length=128)
    symbol: Line | None = Field(default=None, max_length=256)
    # Apple's offset into the image's text segment and the image's UUID,
    # which symbolication reads with the build's dSYM.
    offset: int | None = Field(default=None, ge=0, le=2**63 - 1)
    build_id: str | None = Field(default=None, max_length=64, pattern=r"^[0-9A-Fa-f-]+$")
    location: Line | None = Field(default=None, max_length=256)
    in_app: bool = False


class CrashReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_report_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    # The account the app stored at the launch that crashed.
    user_id: uuid.UUID | None = None
    source: Literal["metrickit", "exit_info", "uncaught_handler"]
    platform: Literal["ios", "ipados", "macos", "android"]
    app_version: str = Field(min_length=1, max_length=32, pattern=r"^[0-9A-Za-z.+_-]+$")
    app_build: AppBuild | None = None
    os_version: Line = Field(max_length=32)
    model: Line = Field(max_length=64)
    # A type, never a message: no colon, as in Kotlin's "Type: message".
    exception_type: str = Field(min_length=1, max_length=96, pattern=r"^[^\x00-\x1f\x7f:]*$")
    occurred_at: AwareDatetime
    frames: list[CrashFrame] = Field(min_length=1, max_length=MAX_FRAMES)


class CrashUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reports: list[CrashReportIn] = Field(min_length=1, max_length=MAX_REPORTS)


class AnonymousCrashUpload(CrashUpload):
    # As `AnonymousDeviceRequest.device_id`.
    device_id: Line = Field(min_length=8, max_length=59)
    device_secret: DeviceSecret


def frame_text(frame: dict) -> str:
    if frame.get("symbol"):
        return frame["symbol"]
    if frame.get("offset") is not None:
        return f"{frame['image']} + 0x{frame['offset']:x}"
    return frame["image"]


def top_frame(frames: list[dict]) -> str:
    """The first frame in the app's own code, or the first frame."""
    return frame_text(next((f for f in frames if f.get("in_app")), frames[0]))[:400]


def signature(exception_type: str, top: str) -> str:
    return hashlib.sha256(f"{exception_type}\n{top}".encode()).hexdigest()


def _limit(limiter: SlidingWindowLimiter, key: str) -> None:
    if not limiter.allow(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_crash_reports")
    limiter.record(key)


async def _accounts(
    session: AsyncSession,
    client_device_id: str,
    claimed: set[uuid.UUID],
    registered_at: datetime | None,
) -> dict[uuid.UUID, uuid.UUID]:
    """Each claimed account this device signed into, with that device row.
    An account it never signed into is not the device's to name. A signed-out
    upload names one only if its registration is older than that device row:
    the id is random per install, so a registration made later for it is not
    the app's own."""
    if not claimed:
        return {}
    query = select(UserDevice.user_id, UserDevice.id).where(
        UserDevice.client_device_id == client_device_id, in_array(UserDevice.user_id, claimed)
    )
    if registered_at is not None:
        query = query.where(UserDevice.created_at >= registered_at)
    return {user_id: device_id for user_id, device_id in (await session.execute(query)).all()}


async def _store(
    session: AsyncSession,
    client_device_id: str,
    reports: list[CrashReportIn],
    *,
    device_id: uuid.UUID | None = None,
    registered_at: datetime | None = None,
) -> None:
    """Stores the new reports up to the device's daily cap; `device_id` is
    the signed-in device row, kept for a report that names no account of it,
    and `registered_at` a signed-out device's registration time."""
    now = datetime.now(UTC)
    kept_from = now - timedelta(days=CRASH_RETENTION_DAYS)
    if registered_at is not None:
        await session.execute(select(func.pg_advisory_xact_lock(_UPLOAD_LOCK, _SIGNED_OUT_KEY)))
    await session.execute(
        select(func.pg_advisory_xact_lock(_UPLOAD_LOCK, func.hashtext(client_device_id)))
    )
    seen = set(
        await session.scalars(
            select(CrashReport.client_report_id).where(
                CrashReport.client_device_id == client_device_id,
                in_array(CrashReport.client_report_id, {r.client_report_id for r in reports}),
            )
        )
    )
    fresh = []
    for report in reports:
        if report.occurred_at >= kept_from and report.client_report_id not in seen:
            seen.add(report.client_report_id)
            fresh.append(report)
    if not fresh:
        return
    stored_today = await session.scalar(
        select(func.count()).where(
            CrashReport.client_device_id == client_device_id,
            CrashReport.received_at > now - timedelta(days=1),
        )
    )
    accounts = await _accounts(
        session, client_device_id, {r.user_id for r in fresh if r.user_id}, registered_at
    )
    kept = fresh[: DEVICE_DAILY_MAX - stored_today]
    if registered_at is not None:
        # The signed-out devices' shared cap is on the reports that name no account.
        unnamed_today = await session.scalar(
            select(func.count()).where(
                CrashReport.device_id.is_(None), CrashReport.received_at > now - timedelta(days=1)
            )
        )
        room = ANONYMOUS_DAILY_MAX - unnamed_today
        capped = []
        for report in kept:
            if report.user_id not in accounts:
                if room <= 0:
                    continue
                room -= 1
            capped.append(report)
        kept = capped
    if not kept:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too_many_crash_reports")
    rows = []
    for report in kept:
        frames = [f.model_dump(exclude_none=True) for f in report.frames]
        top = top_frame(frames)
        claimed = accounts.get(report.user_id) if report.user_id else None
        rows.append({
            "client_device_id": client_device_id,
            "client_report_id": report.client_report_id,
            "user_id": report.user_id if claimed else None,
            "device_id": claimed or device_id,
            "platform": report.platform,
            "app_version": report.app_version,
            "app_build": report.app_build or None,
            "os_version": report.os_version,
            "model": report.model,
            "source": report.source,
            "exception_type": report.exception_type,
            "top_frame": top,
            "signature": signature(report.exception_type, top),
            "frames": frames,
            # A clock ahead of the server's would sort a crash into the future.
            "occurred_at": min(report.occurred_at, now),
        })
    await session.execute(
        pg_insert(CrashReport).values(rows).on_conflict_do_nothing(constraint="uq_crash_reports_report")
    )


@router.post("", status_code=status.HTTP_204_NO_CONTENT)
async def upload_crashes(
    upload: CrashUpload, auth: AnyAppVersionDep, request: Request, session: SessionDep
) -> None:
    if auth.device_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "device_id_required")
    client_device_id = await session.scalar(
        select(UserDevice.client_device_id).where(UserDevice.id == auth.device_id)
    )
    if client_device_id is None:
        # A phone signed into another account since loses this row.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device_not_found")
    _limit(request.app.state.crash_upload_limiter, client_device_id)
    await _store(session, client_device_id, upload.reports, device_id=auth.device_id)


@router.post("/anonymous", status_code=status.HTTP_204_NO_CONTENT)
async def upload_anonymous_crashes(
    upload: AnonymousCrashUpload, request: Request, session: SessionDep
) -> None:
    """A signed-out device's reports, owned by the `device_secret` its
    anonymous registration bound; a row with none takes no reports."""
    _limit(request.app.state.crash_ip_limiter, _client_ip(request))
    row = await session.get(DeviceRegistration, upload.device_id)
    if row is None or row.secret_hash is None or not secret_matches(row, upload.device_secret):
        refuse_secret(upload.device_id, "crash_upload")
    # After the secret, so a wrong one cannot spend this device's uploads.
    _limit(request.app.state.crash_upload_limiter, upload.device_id)
    await _store(session, upload.device_id, upload.reports, registered_at=row.created_at)
