"""Pydantic request/response models for the /v3 auth endpoints."""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Platform = Literal[
    "ios", "ipados", "macos", "windows", "linux", "watchos", "wearos", "android", "web",
]

# The operator-facing form factors. Kept in step with
# `server.push.custom_push_targeting.TargetClass` and the `device_class`
# literal on the anonymous registration — all three describe the same set,
# and a value that only one of them knows about is a device nobody can send
# to.
DeviceClass = Literal["iphone", "ipad", "mac", "android", "android_tablet"]

# The secret an app mints for its anonymous registration: 32 random bytes,
# unpadded base64url.
DeviceSecret = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]

# One line of text: Postgres text cannot hold a NUL.
Line = Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f\x7f]*$")]

IconName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]

# The build number the app reports beside its version: Android's versionCode,
# Apple's CFBundleVersion. A string or a JSON number, kept as printable ASCII
# text; blank is the same as absent.
AppBuild = Annotated[
    str,
    Field(coerce_numbers_to_str=True),
    StringConstraints(strip_whitespace=True, max_length=32, pattern=r"^[!-~]*$"),
]


# Which form factors a platform can honestly report. Custom-push targeting
# matches on `device_class` alone once one is stored, so a mismatched pair
# would put a device in the wrong audience and drop it from the right one.
_APPLE_CLASSES = frozenset({"iphone", "ipad", "mac"})
_ANDROID_CLASSES = frozenset({"android", "android_tablet"})
_CLASSES_FOR_PLATFORM: dict[str, frozenset[str]] = {
    "ios": _APPLE_CLASSES,
    "ipados": _APPLE_CLASSES,
    "macos": _APPLE_CLASSES,
    "apple": _APPLE_CLASSES,
    "android": _ANDROID_CLASSES,
}


def check_device_class(platform: str, device_class: str | None) -> None:
    """Raise ValueError unless `device_class` is one `platform` can report."""
    if device_class is None:
        return
    if device_class not in _CLASSES_FOR_PLATFORM.get(platform, frozenset()):
        raise ValueError(f"device_class {device_class!r} does not fit platform {platform!r}")


class DeviceInfo(BaseModel):
    client_device_id: str = Field(min_length=1, max_length=128)
    platform: Platform
    # Form factor for operator targeting. `platform` already separates
    # ios / ipados / macos, but Android reports one value for phones and
    # tablets alike, so the distinction has to ride here. Optional: a client
    # that does not send it leaves the column empty and targeting falls back
    # to matching on `platform`, which is what every pre-column row does.
    device_class: DeviceClass | None = None
    app_version: str | None = Field(default=None, max_length=32)
    app_build: AppBuild | None = None
    os_version: str | None = Field(default=None, max_length=32)
    # Hardware model, see UserDevice.device_model. Optional: absent leaves
    # the stored value alone, so a client that predates the field never
    # blanks it.
    device_model: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def device_class_fits_platform(self) -> "DeviceInfo":
        check_device_class(self.platform, self.device_class)
        return self


class LoginRequest(BaseModel):
    # Older app releases also send the student's `password`, ignored like any
    # unknown field; forbidding extra fields would refuse their logins.
    model_config = ConfigDict(extra="ignore")

    # Accounts are keyed by it, and Moodle matches it in any case; the apps
    # send it trimmed and upper-cased.
    student_id: Annotated[
        str,
        StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=64),
    ]
    moodle_token: str | None = Field(default=None, max_length=256)
    moodle_private_token: str | None = Field(default=None, max_length=256)
    device_info: DeviceInfo


class UserOut(BaseModel):
    id: str
    student_id: str | None
    display_name: str | None


class LoginResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int
    user: UserOut
    device_id: str


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=256)


class RefreshResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int


class UpdateCredentialsRequest(BaseModel):
    moodle_token: str = Field(min_length=1, max_length=512)
    moodle_private_token: str | None = Field(default=None, max_length=512)


class UpdateCredentialsResponse(BaseModel):
    updated: bool


class UpdateCredentialsV4Response(BaseModel):
    updated: bool
    # False when the token was taken without asking Moodle.
    verified: bool


class PushTokenIn(BaseModel):
    provider: Literal["apns", "fcm"]
    token_kind: Literal["standard", "push_to_start", "live_activity_update"]
    token_value: str = Field(min_length=1, max_length=512)
    bundle_id: str | None = Field(default=None, max_length=128)
    topic: str | None = Field(default=None, max_length=160)
    environment: Literal["development", "production"] | None = None
    scope_key: str = Field(default="", max_length=160)

    @model_validator(mode="after")
    def live_activity_tokens_are_apns(self) -> "PushTokenIn":
        # Live Activities are ActivityKit's; an FCM token of either kind
        # would be selected for a schedule job and handed to FCM with a
        # per-activity collapse key it cannot honour.
        if self.provider == "fcm" and self.token_kind != "standard":
            raise ValueError("fcm tokens are standard only")
        return self


# What the app reads from `UNUserNotificationCenter` or
# `NotificationManagerCompat`; null leaves the stored value.
NotificationPermission = Literal["allowed", "denied", "provisional"]


class DeviceRegisterV3Request(DeviceInfo):
    push_token: PushTokenIn | None = None
    # Links the anonymous registration of `client_device_id` to the caller
    # (`register_device`). Not on `DeviceInfo`, so login takes none.
    device_secret: DeviceSecret | None = None
    cloud_sync_enabled: bool | None = None
    # None means "not reported" and leaves the stored value untouched --
    # same convention as cloud_sync_enabled above. Lets a client carry the
    # bulletin opt-out on every register call, self-healing the flag onto
    # a device that dropped and re-registered, without a 2.0.x client
    # (which never sends this field) ever resetting it.
    bulletin_push_enabled: bool | None = None
    # None means "not reported" and leaves the stored value untouched --
    # same convention as cloud_sync_enabled and bulletin_push_enabled above.
    # Lets a client carry the global push opt-out on every register call,
    # so a 2.0.x client that never sends this field can never reset it.
    server_push_enabled: bool | None = None
    pen_pal_push_enabled: bool | None = None
    # BCP-47 tag, e.g. "zh-Hant-TW". Reported unconditionally on every
    # registration call (not gated behind a preference toggle) — see
    # UserDevice.locale for why. Optional so older clients keep working.
    # max_length mirrors UserDevice.locale's String(35) column.
    locale: str | None = Field(default=None, max_length=35)
    notification_permission: NotificationPermission | None = None
    # The alternate icons this build ships, by asset or alias name.
    app_icons: list[IconName] | None = Field(default=None, max_length=128)


class DeviceRegisterV3Response(BaseModel):
    device_id: str
    push_token_id: int | None


class DeviceItem(BaseModel):
    id: str
    client_device_id: str
    platform: str
    app_version: str | None
    os_version: str | None
    last_seen_at: str | None
    created_at: str


class DeviceListV3Response(BaseModel):
    items: list[DeviceItem]


class DevicePreferencesV3Request(BaseModel):
    # The system's permission when it changed between register calls.
    notification_permission: NotificationPermission | None = None
    server_push_enabled: bool | None = None
    # None leaves the stored value unchanged, same as every other switch
    # on this request -- an old client that has never heard of this field
    # must not reset it back to true on every PATCH.
    bulletin_push_enabled: bool | None = None
    pen_pal_push_enabled: bool | None = None
    sync_courses: bool | None = None
    sync_course_colors: bool | None = None
    sync_course_names: bool | None = None
    sync_assignments: bool | None = None
    cloud_sync_enabled: bool | None = None
    sync_assignment_reminders: bool | None = None
    sync_live_activity: bool | None = None
    # Lets the device push a changed system language between register calls
    # rather than waiting for the next app launch. See UserDevice.locale.
    # max_length mirrors UserDevice.locale's String(35) column.
    locale: str | None = Field(default=None, max_length=35)


class DevicePreferencesV3Response(BaseModel):
    device_id: str
    server_push_enabled: bool
    bulletin_push_enabled: bool
    # Null until an app that knows the pen pal pushes reports it.
    pen_pal_push_enabled: bool | None
    sync_courses: bool
    sync_course_colors: bool
    sync_course_names: bool
    sync_assignments: bool
    cloud_sync_enabled: bool
    sync_assignment_reminders: bool
    sync_live_activity: bool


class ScheduleScenario(str, Enum):
    class_preparing = "classPreparing"
    in_class = "inClass"
    assignment_urgent = "assignmentUrgent"


class ScheduleEventV3(BaseModel):
    # One occurrence, not one course: the client's timetable slot id is
    # "{course_no}_{yyyyMMdd}_{period}" and an assignment's is its own id, so a
    # weekly class posts a fresh source_id each week. That is what lets
    # `ux_push_jobs_dedupe_active` keep a sent start job on record without
    # blocking next week's, and what makes `"{scenario}::{source_id}"` name
    # exactly one Live Activity.
    source_id: str = Field(min_length=1, max_length=128, pattern=r"^[^:]+$")
    scenario: ScheduleScenario
    fire_at: AwareDatetime
    snapshot: dict[str, Any] = Field(default_factory=dict)


class ScheduleSyncV3Request(BaseModel):
    events: list[ScheduleEventV3] = Field(max_length=200)


class ScheduleSyncV3Response(BaseModel):
    pending: int
    replaced: int


class LiveActivityRegisterV3Request(BaseModel):
    activity_id: str = Field(min_length=1, max_length=160)
    source_id: str = Field(min_length=1, max_length=128)
    update_token_hex: str = Field(min_length=1, max_length=512)
    countdown_target: AwareDatetime
    snapshot: dict[str, Any] = Field(default_factory=dict)
    bundle_id: str = Field(default="org.ntust.app.TigerDuck", max_length=128)
    environment: str | None = Field(default=None, pattern=r"^(development|production)$")


class LiveActivityRegisterV3Response(BaseModel):
    token_id: int
    end_job_id: int | None = None
