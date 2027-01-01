"""Which queued push jobs will reach which device.

The push pipeline picks a job's recipients only when the job fires
(`server/push/pipeline.py::_materialize`). This replays those rules ahead
of time so the device panel can show what the server has planned for each
device. The portal talks raw SQL and does not import the server package,
so the rules are restated here; keep them in step with `_materialize` and
`server/push/client_versions.py`.
"""

from __future__ import annotations

import json
import re
from typing import Any

#: Platforms that take server assignment reminders (APPLE_HANDHELD_PLATFORMS).
_APPLE_HANDHELD = ("ios", "ipados")
#: Platforms that take no push at all (NO_PUSH_PLATFORMS): the computers.
NO_PUSH_PLATFORMS = ("macos", "windows", "linux")
#: BACKEND_REMINDERS_MIN_VERSION: the first release that relies on the
#: server for assignment reminders instead of scheduling its own.
_REMINDERS_MIN_VERSION = (2, 1, 0)
_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)")

_SCHEDULE = "schedule"
_ASSIGNMENT = "assignment"
_BULLETIN = "bulletin"


def _parse_version(raw: str | None) -> tuple[int, ...] | None:
    if not raw:
        return None
    match = _VERSION_RE.match(raw.strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def _takes_assignment_reminders(device: dict[str, Any]) -> bool:
    if device["platform"] not in _APPLE_HANDHELD:
        return False
    version = _parse_version(device.get("app_version"))
    # Fails closed like the pipeline: an unplaceable version gets nothing.
    return version is not None and version >= _REMINDERS_MIN_VERSION


def _token_kind(job: dict[str, Any]) -> str:
    if job["channel"] != _SCHEDULE:
        return "standard"
    if job["payload"].get("kind") == "live_activity_end":
        return "live_activity_update"
    return "push_to_start"


def payload_of(raw: Any) -> dict[str, Any]:
    """asyncpg hands JSONB back as text unless a codec is registered."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def recipients(
    job: dict[str, Any],
    devices: list[dict[str, Any]],
    tokens: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The devices `job` is addressed to, each with whether it holds the
    token the push needs. A device without one is still listed, marked
    not ready: the job is planned for it but will not arrive.

    `job["payload"]` must already be a dict (see `payload_of`); `tokens`
    must already be filtered to active, unexpired rows.
    """
    payload = job["payload"]
    kind = _token_kind(job)
    is_end = kind == "live_activity_update"
    sync_trigger = job["scenario"] == "sync_trigger"
    targets = payload.get("target_device_ids") if job["channel"] == _BULLETIN else None

    out = []
    for device in devices:
        device_id = str(device["id"])
        if device.get("deleted_at") is not None:
            continue
        if device["platform"] in NO_PUSH_PLATFORMS:
            continue
        if job.get("device_id") is not None and str(job["device_id"]) != device_id:
            continue
        if sync_trigger and (
            device.get("cloud_sync_enabled") is False
            or payload.get("source_device_id") == device_id
        ):
            continue
        if job["scenario"].startswith("pen_pal_") and device.get("pen_pal_push_enabled") is not True:
            continue
        if job["channel"] == _ASSIGNMENT and not (
            device.get("cloud_sync_enabled") is not False
            and device.get("sync_assignment_reminders") is not False
            and _takes_assignment_reminders(device)
        ):
            continue
        if job["channel"] == _BULLETIN:
            if device.get("bulletin_push_enabled") is False:
                continue
            if targets is not None and device_id not in targets:
                continue
        ready = any(
            str(t["device_id"]) == device_id
            and t["token_kind"] == kind
            and (not is_end or t["scope_key"] == payload.get("activity_id"))
            for t in tokens
        )
        out.append({"device_id": device_id, "token_ready": ready})
    return out


_PEN_PAL_TITLES = {"pen_pal_request": "Pen pal request", "pen_pal_paired": "New pen pal"}


def summary(job: dict[str, Any]) -> dict[str, str]:
    """A title and a line of detail to show for the job, from whichever
    payload shape its channel uses."""
    p = job["payload"]
    if job["channel"] == _ASSIGNMENT:
        # Copy is written per recipient at send time; show its inputs.
        return {
            "title": str(p.get("assignment_title") or ""),
            "body": str(p.get("course_name") or ""),
        }
    if p.get("kind") in _PEN_PAL_TITLES:
        # The words are the app's, in the language of each device.
        return {"title": _PEN_PAL_TITLES[p["kind"]], "body": str(p.get("name") or "")}
    return {
        # A class reminder sent before 4.11.0 has no title, only its course name.
        "title": str(p.get("title") or p.get("course_name") or ""),
        "body": str(p.get("body") or p.get("subtitle") or ""),
    }


async def queued(conn: Any, user_id: Any, devices: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The account's pushes still due to go out, soonest first, each with
    its title and the devices it is addressed to. `devices` are the
    account's `user_devices` rows with the columns `recipients` reads."""
    rows = await conn.fetch(
        "SELECT pj.id, pj.channel, pj.scenario, pj.status, pj.device_id, "
        "pj.fire_at, pj.attempts, pj.max_attempts, pj.last_error, pj.payload "
        "FROM push_jobs pj "
        "WHERE pj.user_id = $1 AND pj.status IN ('pending', 'processing') "
        "ORDER BY pj.fire_at, pj.id LIMIT $2",
        user_id, limit,
    )
    tokens = [dict(t) for t in await conn.fetch(
        "SELECT t.device_id, t.token_kind, t.scope_key "
        "FROM device_push_tokens t "
        "JOIN user_devices d ON d.id = t.device_id "
        "WHERE d.user_id = $1 AND t.status = 'active' "
        "AND (t.expires_at IS NULL OR t.expires_at > now())",
        user_id,
    )]
    out = []
    for row in rows:
        job = dict(row)
        job["payload"] = payload_of(job["payload"])
        out.append({
            "id": job["id"],
            "channel": job["channel"],
            "scenario": job["scenario"],
            "kind": job["payload"].get("kind"),
            "status": job["status"],
            "fire_at": job["fire_at"],
            "attempts": job["attempts"],
            "max_attempts": job["max_attempts"],
            "last_error": job["last_error"],
            **summary(job),
            "recipients": recipients(job, devices, tokens),
        })
    return out
