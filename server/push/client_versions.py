"""Which client versions still schedule their own assignment reminders,
and which take a Time Sensitive one.

The backend started sending assignment reminders in 2.1.0, the same
release that removed the iOS local scheduler. Between the backend
deploying and a given phone updating -- which may be weeks, or never on
F-Droid -- a 2.0.2 device would receive every reminder twice: once from
its own UNUserNotificationCenter, once from us.

So delivery is gated on the reported app version, and the gate fails
CLOSED. Neither mistake is free. Skipping a device that is in fact 2.1.0
or later loses that reminder outright: 2.1.0 removed the local
scheduler, so nothing else will show it. Sending to one that is in fact
older shows the reminder twice, which the user will read as a bug. The
gate errs toward skipping because a device it cannot place has not yet
reported a 2.1.0+ version, and it becomes eligible as soon as its
registration does.
"""

from __future__ import annotations

import re

from server.auth.models import APPLE_HANDHELD_PLATFORMS

#: The release that removed the iOS local scheduler and started relying
#: on backend delivery. Keep in step with `MARKETING_VERSION` in
#: tigerduck-app and `versionName` in tigerduck-app-android.
BACKEND_REMINDERS_MIN_VERSION: tuple[int, ...] = (2, 1, 0)

#: The first release whose iOS app carries the Time Sensitive Notifications
#: entitlement. Apple does not document what a build without it does with
#: `interruption-level`, so an older build gets a plain alert. Keep in step
#: with the app release that adds the entitlement.
TIME_SENSITIVE_MIN_VERSION: tuple[int, ...] = (4, 0, 0)

#: Leading dotted integers only. Anything after them -- the F-Droid
#: flavor's "-fdroid", a "+build" tag -- is ignored, and anything that
#: does not start with a digit does not parse at all.
_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)")

def parse_app_version(raw: str | None) -> tuple[int, ...] | None:
    if not raw:
        return None
    match = _VERSION_RE.match(raw.strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def version_below(version: tuple[int, ...], minimum: tuple[int, ...]) -> bool:
    """`version` older than `minimum`, `4.1` and `4.1.0` being the same."""
    width = max(len(version), len(minimum))
    return version + (0,) * (width - len(version)) < minimum + (0,) * (width - len(minimum))


def schedules_reminders_locally(platform: str, app_version: str | None) -> bool:
    """True when the backend must NOT send this device an assignment
    reminder: it schedules its own (Android, Wear OS, iOS before 2.1.0),
    takes no notifications (a computer), or cannot be shown to be a 2.1.0+
    iPhone or iPad."""
    if platform not in APPLE_HANDHELD_PLATFORMS:
        # Everything else schedules these locally (Android, Wear OS; spec
        # 4.2) or takes no notifications at all (a computer).
        return True
    parsed = parse_app_version(app_version)
    if parsed is None:
        return True  # fail closed -- see the module docstring
    return parsed < BACKEND_REMINDERS_MIN_VERSION


def takes_time_sensitive(platform: str, app_version: str | None) -> bool:
    """Whether an assignment reminder to this device may be Time Sensitive:
    an iPhone or iPad shown to run `TIME_SENSITIVE_MIN_VERSION` or later."""
    parsed = parse_app_version(app_version)
    return (
        platform in APPLE_HANDHELD_PLATFORMS
        and parsed is not None
        and parsed >= TIME_SENSITIVE_MIN_VERSION
    )
