"""Map a push_jobs row's JSONB payload onto transport requests.

The payload is self-contained (title/body + routing hint keys written by
the source generator), so the pipeline never re-joins domain tables.
Extra payload keys ride along stringified — APNs as top-level message
keys, FCM inside `data` (FCM requires string values).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from server.push.dedupe import SCHEDULE_CHANNEL
from server.push.notification_copy import (
    REAUTH_SCENARIO,
    SESSION_REAUTH_REASON,
    reminder_due_epoch,
)
from server.push.payload import (
    ApnsRequest,
    FcmRequest,
    PushKind,
    _normalize_snapshot_for_apns,
    _to_unix_seconds,
    build_alert_request,
    build_custom_push_popup_apns,
    build_custom_push_popup_fcm,
    build_fcm_alert_request,
    thread_id_for,
)
from server.push.reminders import CHANNEL as REMINDER_CHANNEL

_RESERVED = {"title", "body"}
_DEFAULT_TTL_SECONDS = 24 * 3600
_SYNC_TRIGGER_FCM_TTL_SECONDS = 12 * 3600

# Keys a schedule job's payload carries alongside the client's snapshot:
# written by `/schedule/sync` and `/live-activities/register`, read by the
# pipeline, never part of the content-state.
_ACTIVITY_ROUTING_KEYS = ("kind", "activity_id", "source_id")

# `attributes-type` for a push-to-start when the token row does not say.
# The client registers its push-to-start token under the ActivityAttributes
# type name as `scope_key`, and `_send_one` passes that through; this is
# only for a row registered before it did.
_DEFAULT_ACTIVITY_ATTRIBUTES_TYPE = "TigerDuckActivityAttributes"

# channel → Android notification channel id (client must have registered).
_ANDROID_CHANNELS = {
    "assignment": "assignments",
    "course": "courses",
    "bulletin": "bulletins_sound",
    "system": "system",
    "custom": "bulletins_sound",
}

# FCM allows at most 4 active collapse keys per device at once. The
# schedule channel is keyed per activity in `_collapse_key` instead.
#
# Class and homework reminders have none, like bulletins: on iOS a collapse
# id replaces the notification already on screen as well as an undelivered
# one, so a shared one left a single reminder of either kind showing, and
# never a stack of them.
_COLLAPSE_KEYS = {
    "sync_trigger": "sync",
}


def build_custom_push_payload(
    *,
    title: str,
    body: str,
    force_ring: bool,
    notification_id: str | None = None,
    bulletin_id: int | None = None,
) -> dict:
    """The push_jobs payload for one of the portal's custom pushes.

    `kind` and its id are what each app routes on: a popup needs its
    `notification_id` (the apps de-dupe shown popups by it), a recorded push
    the `bulletin_id` of the stored bulletin it opens. Android's FcmService
    drops a message that names neither, so without them a custom push
    reached every Android device and showed on none.
    """
    payload: dict = {"title": title, "body": body, "force_ring": force_ring}
    if bulletin_id is not None:
        payload.update(kind="custom_push_bulletin", bulletin_id=bulletin_id)
    else:
        payload.update(kind="custom_push_popup", notification_id=notification_id)
    return payload


def _collapse_key(channel: str, payload: dict[str, Any]) -> str | None:
    kind = payload.get("kind", "")
    if kind == "sync_trigger":
        return _COLLAPSE_KEYS["sync_trigger"]
    if channel == SCHEDULE_CHANNEL:
        # APNs keeps one undelivered push per collapse id. One id for the
        # whole channel let class B's start evict class A's while the phone
        # was asleep, and A never appeared. Per activity, so that only a
        # later push for the *same* activity replaces an earlier one — an
        # end overtaking an undelivered start is the right outcome, the
        # class is over. Hashed: the id is up to 160 characters and APNs
        # caps the header at 64 bytes.
        activity_id = payload.get("activity_id")
        if not activity_id:
            return None
        return "la:" + hashlib.sha256(activity_id.encode()).hexdigest()[:32]
    return _COLLAPSE_KEYS.get(channel)


def _alert_expiration(
    channel: str, payload: dict[str, Any], timestamp: int, ttl_seconds: int
) -> int:
    """When APNs may drop an alert it could not deliver. An assignment
    reminder is held until its due time at most: a phone offline until
    after the deadline must not show "due in 2 hours" when it comes back."""
    expiration = timestamp + ttl_seconds
    due_epoch = reminder_due_epoch(payload)
    if channel == REMINDER_CHANNEL and due_epoch is not None:
        return min(expiration, due_epoch)
    return expiration


def _extras(payload: dict[str, Any]) -> dict[str, str]:
    return {
        key: value if isinstance(value, str) else str(value)
        for key, value in payload.items()
        if key not in _RESERVED and value is not None
    }


def build_apns_for_job(
    *,
    payload: dict[str, Any],
    channel: str,
    token_value: str,
    bundle_id: str,
    now: datetime | None = None,
    ttl_seconds: int = _DEFAULT_TTL_SECONDS,
    attributes_type: str | None = None,
    time_sensitive: bool = False,
) -> ApnsRequest:
    """Build the APNs request for one delivery of `payload` on `channel`.

    `attributes_type` is only read for a Live Activity start: it is the
    `ActivityAttributes` type name the client registered its push-to-start
    token under (the token's `scope_key`), which ActivityKit needs to know
    which attributes struct to decode `attributes` into.

    `time_sensitive`, whether the recipient's app takes a Time Sensitive
    alert (`client_versions.takes_time_sensitive`), is only read for an
    assignment reminder.
    """
    timestamp = int((now or datetime.now(UTC)).timestamp())
    collapse = _collapse_key(channel, payload)

    if channel == SCHEDULE_CHANNEL:
        # The job payload is the client's snapshot flattened together with
        # the routing keys the source route added alongside it. Strip only
        # those routing keys — every remaining entry is a LiveActivitySnapshot
        # field and has to survive the trip back. `scenario` in particular:
        # it is non-optional on the client, so hoisting it out of the
        # snapshot makes the state undecodable.
        snapshot = {
            k: v for k, v in payload.items() if k not in _ACTIVITY_ROUTING_KEYS
        }
        normalized_snapshot = _normalize_snapshot_for_apns(snapshot)
        aps: dict[str, Any] = {
            "timestamp": timestamp,
            # `TigerDuckActivityAttributes.ContentState` is a single
            # `snapshot` property, so the state nests under that key. A flat
            # object fails to decode, and ActivityKit discards a push it
            # cannot decode — for an "end" that means the activity is never
            # dismissed and the Dynamic Island sits there until iOS's own
            # stale cleanup; for a "start" it means nothing appears at all.
            "content-state": {"snapshot": normalized_snapshot},
        }
        if payload.get("kind") == "live_activity_end":
            aps["event"] = "end"
            aps["dismissal-date"] = timestamp
        else:
            # A schedule job starts an activity that is not running yet, so
            # it goes to the push-to-start token and has to carry everything
            # `Activity.request` would on the device: the attributes type
            # and value ActivityKit instantiates, and the alert Apple
            # requires on a start so the person is told why something just
            # appeared. `activityId` is the one attribute the client
            # defines, and `/schedule/sync` composes it the same way the
            # client does, so the activity this push starts is the one the
            # client will later register an update token for and end.
            activity_id = payload.get("activity_id")
            if not activity_id:
                # The pipeline settles such a job before it gets here; any
                # other caller is told so rather than handed a KeyError.
                raise ValueError("schedule start job carries no activity_id")
            aps["event"] = "start"
            aps["attributes-type"] = (
                attributes_type or _DEFAULT_ACTIVITY_ATTRIBUTES_TYPE
            )
            aps["attributes"] = {"activityId": activity_id}
            # Ask iOS (18+, the app's minimum) for the new activity's update
            # token. Without it the system neither issues one nor wakes an
            # app that is not running, so the app never registers the
            # activity and the server never files its end push.
            aps["input-push-token"] = 1
            aps["alert"] = {
                "title": str(snapshot.get("title") or ""),
                "body": str(snapshot.get("subtitle") or ""),
            }
            # Same marker the client sets locally (`staleDate` =
            # `countdownTarget`), so a started-by-push activity greys out at
            # the same moment if its end push is lost.
            stale_at = _to_unix_seconds(snapshot.get("countdownTarget"))
            if stale_at is not None:
                aps["stale-date"] = stale_at
        message: dict[str, Any] = {"aps": aps}
        return ApnsRequest(
            device_token=token_value,
            topic=f"{bundle_id}.push-type.liveactivity",
            expiration=timestamp + ttl_seconds,
            priority=10,
            message=message,
            kind=PushKind.live_activity,
            collapse_id=collapse,
        )

    if payload.get("kind") == "sync_trigger":
        message = {
            "aps": {"content-available": 1},
            "kind": "sync_trigger",
        }
        return ApnsRequest(
            device_token=token_value,
            topic=bundle_id,
            expiration=timestamp + 300,
            priority=5,
            message=message,
            kind=PushKind.background,
            collapse_id=collapse,
        )

    # The portal's custom pushes: the same requests the retired custom-push
    # dispatchers built, which is what the apps' handlers were written
    # against — top-level title/body for the popup's tap handler, and a
    # sound only when the operator asked for one.
    title = str(payload.get("title") or "")
    body = str(payload.get("body") or "")
    force_ring = str(payload.get("force_ring")).lower() in {"true", "1"}
    if payload.get("kind") == "custom_push_popup":
        return build_custom_push_popup_apns(
            device_token=token_value,
            bundle_id=bundle_id,
            title=title,
            body=body,
            notification_id=str(payload.get("notification_id") or ""),
            force_ring=force_ring,
            ttl_seconds=ttl_seconds,
            now=now,
        )
    if payload.get("kind") == "custom_push_bulletin":
        return build_alert_request(
            device_token=token_value,
            bundle_id=bundle_id,
            title=title,
            body=body,
            bulletin_id=int(payload["bulletin_id"]),
            source_url="",
            canonical_org="server",
            ttl_seconds=ttl_seconds,
            now=now,
            kind="custom_push_bulletin",
            force_ring=force_ring,
        )

    # Standard alert (existing logic)
    message = {
        "aps": {
            "alert": {"title": title, "body": body},
            "badge": 1,
            "sound": "default",
            "mutable-content": 1,
            "thread-id": thread_id_for(channel),
        },
        **_extras(payload),
    }
    if channel == REMINDER_CHANNEL and time_sensitive:
        # Breaks through a Focus and the scheduled summary, which would
        # otherwise hold a reminder past the due time it warns of.
        message["aps"]["interruption-level"] = "time-sensitive"
    return ApnsRequest(
        device_token=token_value,
        topic=bundle_id,
        expiration=_alert_expiration(channel, payload, timestamp, ttl_seconds),
        priority=10,
        message=message,
        kind=PushKind.alert,
        collapse_id=collapse,
    )


def build_fcm_for_job(
    *,
    payload: dict[str, Any],
    channel: str,
    token_value: str,
    ttl_seconds: int = _DEFAULT_TTL_SECONDS,
) -> FcmRequest:
    collapse = _collapse_key(channel, payload)

    if payload.get("kind") == "sync_trigger":
        return FcmRequest(
            token=token_value,
            title="",
            body="",
            data={"kind": "sync_trigger"},
            # Long enough to outlast Doze. FCM holds a normal-priority
            # message for a dozing phone until its next maintenance window,
            # which comes hours apart once Doze deepens, and drops it if the
            # TTL runs out first. The collapse key keeps one per phone, so
            # a long TTL queues one sync, not a backlog.
            ttl_seconds=_SYNC_TRIGGER_FCM_TTL_SECONDS,
            collapse_key=collapse,
            # The app shows nothing for a sync trigger. FCM demotes an app
            # whose high-priority messages keep showing nothing, and the
            # demotion reaches the messages that do show; Firebase files
            # background sync under normal priority.
            priority="normal",
        )

    title = str(payload.get("title") or "")
    body = str(payload.get("body") or "")
    # The portal's custom pushes, built as on APNs by the builders the
    # retired dispatchers used: a lowercase `force_ring` FcmService reads,
    # and the silent channel unless the operator asked for a sound.
    force_ring = str(payload.get("force_ring")).lower() in {"true", "1"}
    if payload.get("kind") == "custom_push_popup":
        return build_custom_push_popup_fcm(
            fcm_token=token_value,
            title=title,
            body=body,
            notification_id=str(payload.get("notification_id") or ""),
            force_ring=force_ring,
            ttl_seconds=ttl_seconds,
        )
    if payload.get("kind") == "custom_push_bulletin":
        return build_fcm_alert_request(
            fcm_token=token_value,
            title=title,
            body=body,
            bulletin_id=int(payload["bulletin_id"]),
            source_url="",
            canonical_org="server",
            ttl_seconds=ttl_seconds,
            kind="custom_push_bulletin",
            force_ring=force_ring,
        )

    data = {
        "title": title,
        "body": body,
        "android_channel_id": _ANDROID_CHANNELS.get(channel, "system"),
        **_extras(payload),
    }
    # Android shows nothing for the session reauth push while signed out, and
    # FCM demotes an app whose high-priority messages show nothing; the push
    # can wait for a dozing phone.
    session_reauth = (
        payload.get("kind") == REAUTH_SCENARIO
        and payload.get("reason") == SESSION_REAUTH_REASON
    )
    return FcmRequest(
        token=token_value,
        title=title,
        body=body,
        data=data,
        ttl_seconds=ttl_seconds,
        collapse_key=collapse,
        priority="normal" if session_reauth else "high",
    )
