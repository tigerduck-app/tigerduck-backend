"""Status and kind enumerations for the auth and push tables."""

from __future__ import annotations
from enum import StrEnum


class UserStatus(StrEnum):
    active = "active"
    suspended = "suspended"
    pending_deletion = "pending_deletion"
class CredentialStatus(StrEnum):
    active = "active"
    expired = "expired"
    invalid = "invalid"
    revoked = "revoked"
class UserDevicePlatform(StrEnum):
    ios = "ios"
    ipados = "ipados"
    macos = "macos"
    windows = "windows"
    watchos = "watchos"
    wearos = "wearos"
    android = "android"
    web = "web"


#: iPhone and iPad: the only platforms the backend sends assignment and
#: class reminders to, and the only ones a credential reauth push is filed for.
#: Listing what is included rather than what is not makes a platform added
#: later fail closed. A tuple, so it serves a Python `in` check and a SQL
#: `IN (...)` alike, in a stable order.
APPLE_HANDHELD_PLATFORMS: tuple[str, ...] = (
    UserDevicePlatform.ios.value,
    UserDevicePlatform.ipados.value,
)


class SessionRevokedReason(StrEnum):
    logout = "logout"
    rotated = "rotated"
    # One of the live sessions that rotating one token again leaves, revoked
    # when another of them is used first (`settle_contest` in
    # server/auth/service.py).
    superseded = "superseded"
    # Nothing sets it any more; rows revoked with their family on a reuse
    # keep it.
    reuse_detected = "reuse_detected"
    expired = "expired"
    admin_revoked = "admin_revoked"
    credential_revoked = "credential_revoked"
    # A web session the student ended from the app (`DELETE /v4/web-sessions`).
    ended_by_app = "ended_by_app"
    # A web session whose approving device signed out (docs/web-sessions.md).
    approver_signed_out = "approver_signed_out"


class AuthSessionKind(StrEnum):
    """What an `auth_sessions` row signs in: an app on a device, or
    TigerDuck Web, read only and on no device (docs/web-sessions.md)."""

    app = "app"
    web = "web"


class WebPairingStatus(StrEnum):
    """A web pairing's stored state. One that is pending, or approved and
    not picked up, past its time is expired, which is not stored."""

    pending = "pending"
    approved = "approved"
    denied = "denied"
    cancelled = "cancelled"
    used = "used"
class PushTokenProvider(StrEnum):
    apns = "apns"
    fcm = "fcm"
class PushTokenKind(StrEnum):
    standard = "standard"
    push_to_start = "push_to_start"
    live_activity_update = "live_activity_update"
class PushTokenStatus(StrEnum):
    active = "active"
    invalidated = "invalidated"
    expired = "expired"
class PushJobStatus(StrEnum):
    pending = "pending"
    processing = "processing"
    sent = "sent"
    partial_failed = "partial_failed"
    failed = "failed"
    cancelled = "cancelled"
class PushDeliveryStatus(StrEnum):
    pending = "pending"
    sent = "sent"
    failed = "failed"
    skipped = "skipped"
