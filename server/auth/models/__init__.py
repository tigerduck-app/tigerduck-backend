"""Auth-domain ORM models.

Split by subject rather than kept in one 604-line module. Every name the
old `server.auth.models` exposed is re-exported here, so existing imports
resolve unchanged, and importing this package still registers every table
on `Base.metadata` for Alembic autogenerate.
"""
from .enums import (
    APPLE_HANDHELD_PLATFORMS,
    CredentialStatus,
    PushDeliveryStatus,
    PushJobStatus,
    PushTokenKind,
    PushTokenProvider,
    PushTokenStatus,
    SessionRevokedReason,
    UserDevicePlatform,
    UserStatus,
)
from .user import (
    ExternalAccount,
    ExternalAccountCredential,
    User,
)
from .device import (
    PUSH_TOKEN_ACTIVE_WHERE,
    ActiveUsersDay,
    AppMinVersion,
    AuthSession,
    DeviceActiveDay,
    DevicePushToken,
    MinVersionHistory,
    UserActivityBucket,
    UserDevice,
    VersionReportingDay,
)
from .intervention import (
    OVERRIDABLE_SWITCHES,
    REASON_CODES,
    SWITCH_COLUMNS,
    AdminSyncOverride,
    StudentIntervention,
)
from .push import (
    PUSH_JOB_DEDUPE_ACTIVE_STATUSES,
    PUSH_JOB_DEDUPE_ACTIVE_WHERE,
    PUSH_JOB_FINISHED_WHERE,
    PUSH_JOB_KEY_HELD_WHERE,
    PUSH_JOB_PENDING_WHERE,
    RELEASED_KEY_MARK,
    REMINDER_DUE_EPOCH,
    SENT_REMINDER_WHERE,
    SYNC_TRIGGER_ACTIVE_WHERE,
    PushDelivery,
    PushJob,
)

__all__ = [
    "APPLE_HANDHELD_PLATFORMS",
    "AdminSyncOverride",
    "OVERRIDABLE_SWITCHES",
    "REASON_CODES",
    "SWITCH_COLUMNS",
    "StudentIntervention",
    "AuthSession",
    "CredentialStatus",
    "ActiveUsersDay",
    "AppMinVersion",
    "DeviceActiveDay",
    "DevicePushToken",
    "ExternalAccount",
    "ExternalAccountCredential",
    "MinVersionHistory",
    "PushDelivery",
    "PushDeliveryStatus",
    "PUSH_JOB_DEDUPE_ACTIVE_STATUSES",
    "PUSH_JOB_DEDUPE_ACTIVE_WHERE",
    "PUSH_JOB_FINISHED_WHERE",
    "PUSH_JOB_KEY_HELD_WHERE",
    "PUSH_JOB_PENDING_WHERE",
    "PUSH_TOKEN_ACTIVE_WHERE",
    "PushJob",
    "PushJobStatus",
    "PushTokenKind",
    "PushTokenProvider",
    "PushTokenStatus",
    "RELEASED_KEY_MARK",
    "REMINDER_DUE_EPOCH",
    "SENT_REMINDER_WHERE",
    "SessionRevokedReason",
    "SYNC_TRIGGER_ACTIVE_WHERE",
    "User",
    "UserDevice",
    "UserDevicePlatform",
    "UserStatus",
    "UserActivityBucket",
    "VersionReportingDay",
]
