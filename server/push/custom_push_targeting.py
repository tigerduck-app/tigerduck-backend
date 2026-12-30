"""Shared device-filter resolution for the custom-push pipeline.

Used by:
* The portal's custom push (`server/routes/custom_push.py`): its preview
  counts and the audience a send is bound to.
* The bulletin dispatcher when `bulletin.dispatch_filter_json` is set.

Keeping this in one place guarantees the preview count and the actual
send target the same rows. A signed-in device counts only when the push
pipeline would deliver to it (`deliverable` in `push/pipeline.py`).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Text, and_, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from server.auth.models import AuthSession, DevicePushToken, PushTokenKind, User, UserDevice
from server.auth.models.enums import APP_FAMILIES
from server.auth.switch_overrides import effective
from server.db import in_array
from server.models import DeviceListMember, DevicePlatform, DeviceRegistration
from server.push.client_versions import parse_app_version, version_below
from server.push.pipeline import deliverable
from server.sync.models import UserCourse

TargetClass = Literal["iphone", "ipad", "mac", "android", "android_tablet"]

# The platform a signed-in device of each class reports, for a row from
# before `device_class` existed, which names only its platform.
_SIGNED_IN_PLATFORM = {
    "iphone": "ios",
    "ipad": "ipados",
    "mac": "macos",
    "android": "android",
    "android_tablet": "android",
}
# The same for an anonymous registration (`device_registrations`).
_ANONYMOUS_PLATFORM = {
    "iphone": "apple",
    "ipad": "apple",
    "mac": "apple",
    "android": "android",
    "android_tablet": "android",
}

# The apps, whose versions are numbered apart (APP_FAMILIES).
AppFamily = Literal["apple", "android"]


class VersionRule(BaseModel):
    """Which versions of one app a push goes to: those listed (`in`), or
    those below (`lt`), up to (`lte`), above (`gt`) or from (`gte`) the one
    listed. `4.2` is `4.2.0`, and so is the F-Droid build of it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["in", "lt", "lte", "gt", "gte"]
    versions: list[Annotated[str, Field(max_length=32, pattern=r"^[0-9]+(\.[0-9]+)*$")]] = Field(
        min_length=1, max_length=100
    )

    @model_validator(mode="after")
    def _one_bound(self) -> VersionRule:
        if self.op != "in" and len(self.versions) != 1:
            raise ValueError(f"{self.op} takes one version")
        return self

    def takes(self, app_version: str | None) -> bool:
        """Whether a device that reported `app_version` is one of them; one
        whose version is missing or does not parse is none."""
        version = parse_app_version(app_version)
        if version is None:
            return False
        below, above = False, False
        for listed in map(parse_app_version, self.versions):
            below, above = version_below(version, listed), version_below(listed, version)
            if not below and not above:
                return self.op in ("in", "lte", "gte")
        return (below and self.op in ("lt", "lte")) or (above and self.op in ("gt", "gte"))


def rules_for(
    versions: Mapping[AppFamily, VersionRule], classes: Iterable[TargetClass]
) -> dict[AppFamily, VersionRule]:
    """The rules of the apps that `classes` run on."""
    families = {APP_FAMILIES[_SIGNED_IN_PLATFORM[c]] for c in classes}
    return {family: rule for family, rule in versions.items() if family in families}


@dataclass(frozen=True)
class TargetFilter:
    target_classes: list[TargetClass] = field(default_factory=list)
    user_id: str | None = None
    device_id: str | None = None
    # Operator-managed cohort (see `device_lists` table). Its members are
    # signed-in devices (`user_devices`), so with it set no anonymous
    # registration matches.
    list_id: int | None = None
    # The takers of this course in `term`; anonymous devices take none.
    course_code: str | None = None
    term: str | None = None
    # The app versions of a family; one not named takes every version. An
    # anonymous registration has no version, so with any set none matches.
    versions: Mapping[AppFamily, VersionRule] = field(default_factory=dict)
    # Only these devices, as of a held audience: `user_devices` ids to
    # `resolve_signed_in_targets`, anonymous device ids to
    # `resolve_target_device_ids`.
    among: Sequence[uuid.UUID] | Sequence[str] | None = None


@dataclass(frozen=True)
class SignedInTarget:
    device_id: uuid.UUID
    user_id: uuid.UUID
    device_class: str
    platform: str


def _legacy_platforms_for(classes: list[str]) -> set[str]:
    """Legacy rows (device_class='') predate the column; fall back to
    matching by platform."""
    return {_ANONYMOUS_PLATFORM[c] for c in classes}


async def resolve_target_device_ids(
    session: AsyncSession,
    filt: TargetFilter,
) -> list[str]:
    """Return device_ids matching the filter. Order: ascending device_id."""
    classes = list(filt.target_classes)
    if not classes or filt.list_id is not None or filt.course_code is not None or filt.versions:
        return []

    legacy_platforms = _legacy_platforms_for(classes)
    class_clause = DeviceRegistration.device_class.in_(classes)
    legacy_clause = (DeviceRegistration.device_class == "") & (
        DeviceRegistration.platform.in_(legacy_platforms)
    )

    # Apple alert pushes consume the standard APNs `device_token_hex`;
    # Android pushes go via FCM (token stored in `pts_token_hex`). Mirrors
    # the gate in `server/bulletins/matcher.py` — keep them in sync.
    token_clause = or_(
        and_(
            DeviceRegistration.platform == DevicePlatform.apple.value,
            DeviceRegistration.device_token_hex.isnot(None),
            DeviceRegistration.device_token_hex != "",
        ),
        and_(
            DeviceRegistration.platform == DevicePlatform.android.value,
            DeviceRegistration.pts_token_hex.isnot(None),
            DeviceRegistration.pts_token_hex != "",
        ),
    )
    stmt = select(DeviceRegistration.device_id).where(
        DeviceRegistration.server_push_enabled.is_(True),
        # Linked devices are served by the user-level push_jobs flow, which
        # `resolve_signed_in_targets` reaches through `user_devices`. Without
        # this a device present in both tables receives every custom push
        # twice — the same rule `bulletins/matcher` already applies, and the
        # one `DeviceRegistration.linked_user_id` was added for.
        DeviceRegistration.linked_user_id.is_(None),
        token_clause,
        or_(class_clause, legacy_clause),
    )
    if filt.user_id is not None:
        stmt = stmt.where(DeviceRegistration.user_id == filt.user_id)
    if filt.device_id is not None:
        stmt = stmt.where(DeviceRegistration.device_id == filt.device_id)
    if filt.among is not None:
        stmt = stmt.where(in_array(DeviceRegistration.device_id, filt.among))
    stmt = stmt.order_by(DeviceRegistration.device_id)

    rows = (await session.execute(stmt)).scalars().all()
    return list(rows)


def custom_push_job(target: SignedInTarget, request_id: str, payload: dict, now: datetime) -> dict:
    """The `push_jobs` row of a custom push `request_id` to one signed-in device."""
    return {
        "user_id": target.user_id,
        "device_id": target.device_id,
        "dedupe_key": f"custom:{request_id}:{target.device_id}",
        "channel": "custom",
        "scenario": "custom",
        "fire_at": now,
        "available_at": now,
        "payload": payload,
    }


async def resolve_signed_in_targets(
    session: AsyncSession,
    filt: TargetFilter,
    now: datetime,
    *,
    session_required: bool = False,
) -> list[SignedInTarget]:
    """The signed-in devices matching the filter that the push pipeline
    sends a custom push to at `now`; with `session_required`, as it sends a
    push that carries a bulletin once the feeds need a session
    (`recipient_rules`). Order: ascending device id."""
    classes = list(filt.target_classes)
    if not classes:
        return []
    platforms = {_SIGNED_IN_PLATFORM[c] for c in classes}
    stmt = (
        select(
            UserDevice.id,
            UserDevice.user_id,
            func.coalesce(UserDevice.device_class, ""),
            UserDevice.platform,
            UserDevice.app_version,
        )
        .distinct()
        .join(DevicePushToken, DevicePushToken.device_id == UserDevice.id)
        .where(
            *deliverable(PushTokenKind.standard.value, now),
            effective("server_push").is_(True),
            or_(
                UserDevice.device_class.in_(classes),
                and_(
                    func.coalesce(UserDevice.device_class, "") == "",
                    UserDevice.platform.in_(platforms),
                ),
            ),
        )
        .order_by(UserDevice.id)
    )
    if session_required:
        stmt = stmt.where(AuthSession.live_on(UserDevice.user_id, UserDevice.id, now))
    if filt.user_id is not None:
        # A student id matches as sign-in stores it, trimmed and upper-cased.
        stmt = stmt.join(User, User.id == UserDevice.user_id).where(
            or_(
                User.student_id == filt.user_id.strip().upper(),
                cast(User.id, Text) == filt.user_id,
            )
        )
    if filt.device_id is not None:
        stmt = stmt.where(cast(UserDevice.id, Text) == filt.device_id)
    if filt.among is not None:
        stmt = stmt.where(in_array(UserDevice.id, filt.among))
    if filt.list_id is not None:
        stmt = stmt.where(
            exists().where(
                DeviceListMember.device_id == UserDevice.id,
                DeviceListMember.list_id == filt.list_id,
            )
        )
    if filt.course_code is not None:
        # Its enrolled rows in the term.
        stmt = stmt.where(
            exists().where(
                UserCourse.user_id == UserDevice.user_id,
                UserCourse.semester == filt.term,
                UserCourse.course_no == filt.course_code,
                UserCourse.enrollment_status == "enrolled",
            )
        )
    rows = (await session.execute(stmt)).all()
    return [
        SignedInTarget(device_id, user_id, device_class, platform)
        for device_id, user_id, device_class, platform, app_version in rows
        if (rule := filt.versions.get(APP_FAMILIES.get(platform))) is None
        or rule.takes(app_version)
    ]


def by_class(rows: Iterable[tuple[str, str]], classes: list[str]) -> dict[str, int]:
    """Count `(device_class, platform)` rows per selected class, plus a total.

    A row with no class is one of the classes sharing its platform, but which
    one is unknowable. It is credited only when the selection leaves no
    ambiguity; otherwise it is its own "<platform> (unspecified)" line rather
    than inflating whichever class happens to sort first.
    """
    matched = {c: 0 for c in classes}
    for device_class, platform in rows:
        if device_class in matched:
            matched[device_class] += 1
            continue
        candidates = [
            c
            for c in classes
            if platform in (_SIGNED_IN_PLATFORM[c], _ANONYMOUS_PLATFORM[c])
        ]
        if len(candidates) == 1:
            matched[candidates[0]] += 1
        elif candidates:
            key = f"{platform} (unspecified)"
            matched[key] = matched.get(key, 0) + 1
    return {**matched, "total": sum(matched.values())}


async def anonymous_classes(
    session: AsyncSession, device_ids: list[str]
) -> list[tuple[str, str]]:
    """`(device_class, platform)` of each anonymous registration in `device_ids`."""
    if not device_ids:
        return []
    rows = await session.execute(
        select(DeviceRegistration.device_class, DeviceRegistration.platform).where(
            in_array(DeviceRegistration.device_id, device_ids)
        )
    )
    return [tuple(row) for row in rows.all()]

