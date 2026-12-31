"""A user's devices, their login sessions, and their push tokens."""

from __future__ import annotations
import uuid
from datetime import date, datetime
import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from server.db import Base, among, foreign_key_index
from .enums import PushTokenStatus
from .records import NOTIFICATION_PERMISSIONS

# User and UserDevice reference each other, so a runtime import here
# would be a cycle. Both references are annotations, and with
# `from __future__ import annotations` SQLAlchemy resolves the target
# through its class registry rather than this module's globals — so
# the import is only needed by type checkers.
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .user import User

#: The predicate of `ux_push_token_active` as SQL text, for an `ON CONFLICT`
#: aimed at that partial index: as a bound value, a generic plan of the
#: statement would not find the index (Postgres 42P10).
PUSH_TOKEN_ACTIVE_WHERE = sa.text("status = 'active'")


class UserDevice(Base):
    __tablename__ = "user_devices"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
        default=uuid.uuid4,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    client_device_id: Mapped[str] = mapped_column(String(128))
    platform: Mapped[str] = mapped_column(String(16))
    # Form factor, for operator targeting. `platform` already separates
    # ios / ipados / macos, but every Android device — phone or tablet —
    # reports platform "android", so without this column an operator could
    # address an iPad and not an Android tablet. Mirrors
    # `device_registrations.device_class`; empty means a client that
    # registered before the column existed, and the targeting query falls
    # back to `platform` for those.
    device_class: Mapped[str] = mapped_column(
        String(16), default="", server_default=""
    )
    device_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Hardware model as the device reports it: "Google Pixel 8" on Android,
    # the machine identifier ("iPhone17,3", "Mac15,3") on Apple. For support
    # work in the portal only; nothing targets or gates on it.
    device_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Written with each app_version, so a version reported without a build
    # leaves it unknown rather than another version's.
    app_build: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # When a sign-in or register last wrote app_version (`report_version`).
    version_registered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    os_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # BCP-47 tag reported by the device at registration. Nullable: rows
    # predating this column, and clients that have not shipped the field
    # yet, fall back to English at send time. Never gated on a preference —
    # gating would leave a window where a device is registered but has no
    # language, exactly when the first push may need one. A device fact
    # like `app_version` / `os_version` above, not a user preference.
    locale: Mapped[str | None] = mapped_column(String(35), nullable=True)
    server_push_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    # Gates ONLY the bulletin channel, in push/pipeline.py::_materialize.
    # Separate from `server_push_enabled` above, which today reaches
    # nothing but operator custom-push targeting
    # (custom_push_targeting.py) -- bulletins
    # are part of the always-on essential-info sync (spec §6), and this is
    # the per-device control the bulletins page itself owns.
    bulletin_push_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    # Gates the pen pal pushes. Null until an app reports it, and such a
    # device gets none: its app does not know them.
    pen_pal_push_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    sync_courses: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    sync_course_colors: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    sync_course_names: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    sync_assignments: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    cloud_sync_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    # Device-level "does this device push THIS category to the cloud".
    # Separate from the user-level values in the `notification` settings
    # document: the document says how long before a deadline to remind,
    # these say whether this particular device takes part at all.
    sync_assignment_reminders: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    sync_live_activity: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa.text("true")
    )
    # The system's notification permission as the app last reported it
    # (`NOTIFICATION_PERMISSIONS`), and when; null until an app reports it.
    notification_permission: Mapped[str | None] = mapped_column(String(16), nullable=True)
    notification_permission_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When push/session_reauth.py last asked this device to sign in again,
    # which it does once every 7 days at most.
    session_reauth_pushed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped["User"] = relationship(back_populates="devices")
    push_tokens: Mapped[list["DevicePushToken"]] = relationship(
        back_populates="device", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("user_id", "client_device_id"),
        CheckConstraint(
            "platform IN ('ios', 'ipados', 'macos', 'windows', 'linux', "
            "'watchos', 'wearos', 'android', 'web')",
            name="chk_device_platform",
        ),
        CheckConstraint(
            among("notification_permission", NOTIFICATION_PERMISSIONS),
            name="chk_user_devices_notification_permission",
        ),
    )

    def report_notification_permission(self, permission: str | None, at: datetime) -> None:
        """Store the notification permission an app reported, when it sent one."""
        if permission is not None:
            self.notification_permission = permission
            self.notification_permission_at = at

    def report_version(self, version: str, build: str | None, at: datetime) -> None:
        """Store the app version and build a sign-in or register sent."""
        self.app_version = version
        self.app_build = build or None
        self.version_registered_at = at
class AuthSession(Base):
    """One refresh-token lineage entry. Access tokens are stateless JWTs;
    refresh tokens are stored only as HMAC-SHA-256 hashes."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_devices.id", ondelete="SET NULL"),
        nullable=True,
    )
    refresh_token_hash: Mapped[str] = mapped_column(String(128), unique=True)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The sign-in this session descends from, carried through each rotation,
    # since the sessions before it are pruned (server/auth/retention.py).
    # Null where it is not known: a session from before the column that
    # the migration left, and those rotated from one.
    signed_in_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # On a revoked row, the session that replaced it. On a live row, the
    # next in the ring of live sessions that rotating one token again left
    # (`settle_contest` in server/auth/service.py).
    replaced_by_session_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("auth_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Set when this token is presented again and refused past the grace.
    reuse_detected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # When the client first showed it holds this session: its access token
    # accepted, or its refresh token rotated. The token before it is rotated
    # again, if presented again, only while this is null.
    first_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When this rotated token was last rotated again, for a client that may
    # not have received its successor.
    rerotated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("expires_at > issued_at", name="chk_session_time"),
        CheckConstraint(
            "revoked_reason IS NULL OR revoked_reason IN ("
            "'logout', 'rotated', 'superseded', 'reuse_detected', "
            "'expired', 'admin_revoked', 'credential_revoked')",
            name="chk_revoked_reason",
        ),
        Index(
            "idx_auth_sessions_user_active",
            "user_id",
            postgresql_where=sa.text("revoked_at IS NULL"),
        ),
        # A device's newest session, which push/session_reauth.py reads for
        # each device it looks at; every refresh adds a row.
        Index("idx_auth_sessions_device", "device_id", "id"),
        # Deleting a session sets null on the rows replaced by it
        # (server/auth/retention.py); without it, a read of the table per row.
        Index(
            "idx_auth_sessions_replaced_by",
            "replaced_by_session_id",
            postgresql_where=sa.text("replaced_by_session_id IS NOT NULL"),
        ),
        # The reuse count the exporter and Grafana take every 30 seconds
        # (monitoring/sql-exporter/collectors/devices.collector.yml).
        Index(
            "idx_auth_sessions_reuse_detected",
            "reuse_detected_at",
            postgresql_where=sa.text("reuse_detected_at IS NOT NULL"),
        ),
    )

    @classmethod
    def live_on(cls, user_id, device_id, now: datetime) -> sa.Exists:
        """Whether that user's device holds a session neither revoked nor
        run out at `now`, through idx_auth_sessions_user_active."""
        return sa.exists().where(
            cls.user_id == user_id,
            cls.device_id == device_id,
            cls.revoked_at.is_(None),
            cls.expires_at > now,
        )


class DeviceActiveDay(Base):
    """A Taipei day the backend saw a device on (server/auth/activity.py),
    with the first and last time, and the app version, build and channel it
    had last that day. The Userbase dashboard reads it."""

    __tablename__ = "device_active_days"

    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_devices.id", ondelete="CASCADE"),
        primary_key=True,
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # As in user_devices; None for a day before versions were kept, or a
    # device that never reported one.
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    app_build: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Where the app came from (`app_channel`, server/auth/activity.py); None
    # for a day before channels were kept.
    channel: Mapped[str | None] = mapped_column(String(16), nullable=True)


class AppMinVersion(Base):
    """The oldest app version a channel still serves, as the portal sets it
    (docs/portal/MOCK-SPEC.md 2.2); server/auth/app_minimums.py gates
    signed-in requests on it."""

    __tablename__ = "app_min_versions"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('apple', 'play', 'fdroid')", name="chk_app_min_versions_channel"
        ),
    )

    channel: Mapped[str] = mapped_column(String(16), primary_key=True)
    min_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_by: Mapped[str] = mapped_column(Text)


class MinVersionHistory(Base):
    """Every minimum set or cleared, with the operator's reason."""

    __tablename__ = "min_version_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    channel: Mapped[str] = mapped_column(String(16))
    min_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    by: Mapped[str] = mapped_column(Text)


class VersionReportingDay(Base):
    """How many requests to an endpoint that takes the app version left it
    out, sent it blank or sent one, per Taipei day and app family
    (server/auth/activity.py)."""

    __tablename__ = "version_reporting_days"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(32), primary_key=True)
    family: Mapped[str] = mapped_column(String(16), primary_key=True)
    missing: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    blank: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    present: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class UserActivityBucket(Base):
    """An account with a signed-in request in a 5-minute bucket, per app
    family (server/auth/activity.py). The portal's Overview counts the
    distinct accounts of each interval from it."""

    __tablename__ = "user_activity_5m"
    __table_args__ = (foreign_key_index("user_activity_5m", "user_id"),)

    bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    # APP_FAMILIES of the calling device's platform, or `other`.
    family: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )


class ActiveUsersDay(Base):
    """The distinct accounts of a Taipei day per app family, and over every
    family as `all`, written from `user_activity_5m` before its rows of the
    day are pruned (server/auth/retention.py) and kept for good."""

    __tablename__ = "active_users_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    family: Mapped[str] = mapped_column(String(16), primary_key=True)
    users: Mapped[int] = mapped_column(Integer)


class DevicePushToken(Base):
    __tablename__ = "device_push_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_devices.id", ondelete="CASCADE")
    )
    provider: Mapped[str] = mapped_column(String(16))
    token_kind: Mapped[str] = mapped_column(String(32))
    # SHA-256 of the raw token (uniqueness lookups); raw value is kept for
    # actual delivery. Possession of a push token alone cannot send a push
    # (still needs our APNs/FCM credentials), so plaintext is acceptable.
    token_hash: Mapped[str] = mapped_column(String(64))
    token_value: Mapped[str] = mapped_column(String(512))
    bundle_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    topic: Mapped[str | None] = mapped_column(String(160), nullable=True)
    environment: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # What the token is bound to: the activity id for a Live Activity
    # update token, the `ActivityAttributes` type name the client starts
    # activities with for a push-to-start token (the start push has to name
    # it as `attributes-type`), empty for a standard token.
    scope_key: Mapped[str] = mapped_column(String(160), default="", server_default="")
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16), default=PushTokenStatus.active.value, server_default="active"
    )
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    device: Mapped[UserDevice] = relationship(back_populates="push_tokens")

    __table_args__ = (
        CheckConstraint(
            "provider IN ('apns', 'fcm')", name="chk_push_token_provider"
        ),
        CheckConstraint(
            "token_kind IN ('standard', 'push_to_start', 'live_activity_update')",
            name="chk_push_token_kind",
        ),
        CheckConstraint(
            "status IN ('active', 'invalidated', 'expired')",
            name="chk_push_token_status",
        ),
        CheckConstraint(
            "environment IS NULL OR environment IN ('development', 'production')",
            name="chk_push_token_env",
        ),
        Index(
            "ux_push_token_active",
            "provider",
            "token_kind",
            "token_hash",
            "scope_key",
            unique=True,
            postgresql_where=sa.text("status = 'active'"),
        ),
        Index("idx_push_tokens_device_active", "device_id", "token_kind", "status"),
        Index(
            "idx_push_tokens_expiry",
            "status",
            "expires_at",
            postgresql_where=sa.text("status = 'active'"),
        ),
    )
