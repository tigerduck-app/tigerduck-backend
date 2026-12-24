"""Whose Moodle token the server may use: a user with a device the sync
worker serves."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import InstrumentedAttribute

from server.auth.models import (
    DevicePushToken,
    PushTokenKind,
    PushTokenStatus,
    UserDevice,
)
from server.auth.switch_overrides import effective
from server.config import Settings
from server.syncjobs.models import SyncJob, SyncJobType


def has_syncing_device(
    settings: Settings, now: datetime, user_id: InstrumentedAttribute[uuid.UUID]
) -> sa.Exists:
    """Whether the user in `user_id` has a device with TigerSync on that is
    still in use: seen lately, or reached by a push lately. Signing out
    deletes the device. Until one is back, the user's sync jobs wait
    unclaimed (tigerduck-backend#85) and no course announcement poll uses
    their token."""
    return sa.exists().where(
        UserDevice.user_id == user_id,
        UserDevice.deleted_at.is_(None),
        effective("cloud_sync").is_(True),
        sa.or_(
            UserDevice.last_seen_at
            > now - timedelta(days=settings.sync_job_device_active_days),
            sa.exists().where(
                DevicePushToken.device_id == UserDevice.id,
                DevicePushToken.token_kind == PushTokenKind.standard.value,
                DevicePushToken.status == PushTokenStatus.active.value,
                DevicePushToken.last_success_at
                > now - timedelta(days=settings.sync_job_device_push_days),
            ),
        ),
    )


def _switched_on(
    user_id: InstrumentedAttribute[uuid.UUID] | uuid.UUID,
    *switches: InstrumentedAttribute[bool],
) -> sa.Exists:
    """Whether a device of the user with TigerSync on has one of `switches`
    on, however long ago it was seen, as `_cleanup_orphaned_sync_data`
    (server/routes/user_devices.py) keeps the data for those too."""
    return sa.exists().where(
        UserDevice.user_id == user_id,
        UserDevice.deleted_at.is_(None),
        effective("cloud_sync").is_(True),
        sa.or_(*(switch.is_(True) for switch in switches)),
    )


def assignments_are_wanted(
    user_id: InstrumentedAttribute[uuid.UUID] | uuid.UUID,
) -> sa.Exists:
    return _switched_on(
        user_id, UserDevice.sync_assignments, UserDevice.sync_assignment_reminders
    )


def job_is_wanted(settings: Settings, now: datetime) -> sa.ColumnElement[bool]:
    """Whether the user of the `sync_jobs` row has a device in use and a
    switch on that the job serves. The assignments job also keeps the Moodle
    course list the course announcements are polled by, so course sync alone
    still wants it."""
    return sa.and_(
        has_syncing_device(settings, now, SyncJob.user_id),
        sa.or_(
            sa.and_(
                SyncJob.job_type == SyncJobType.ntust_courses.value,
                _switched_on(SyncJob.user_id, UserDevice.sync_courses),
            ),
            sa.and_(
                SyncJob.job_type == SyncJobType.moodle_assignments.value,
                sa.or_(
                    _switched_on(SyncJob.user_id, UserDevice.sync_courses),
                    assignments_are_wanted(SyncJob.user_id),
                ),
            ),
        ),
    )
