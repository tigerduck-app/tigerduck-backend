"""Log lines from Loki for the Logs page (docs/portal/MOCK-SPEC.md 2.9).

Alloy (monitoring/alloy/config.alloy) labels each line with its compose
`service`, and Loki adds `detected_level`. The queries go to Loki as POST
forms, so their text stays out of URLs.
"""
from __future__ import annotations

import json
import re
import zlib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import HTTPException

# On tigerduck-monitoring (docker-compose.yml).
LOKI_URL = "http://tigerduck-loki:3100"
LOKI_TIMEOUT = 30.0

# The page's levels by the `detected_level` values Loki gives
# (https://grafana.com/docs/loki/latest/reference/loki-http-api/); a line
# with none is shown as info.
LEVELS: dict[str, tuple[str, ...]] = {
    "error": ("error", "critical", "fatal"),
    "warning": ("warn", "warning"),
    "info": ("info", "unknown"),
    "debug": ("debug", "trace"),
}
_LEVEL_OF = {detected: level for level, found in LEVELS.items() for detected in found}

# structlog's ConsoleRenderer, which the backend uses in development.
_CONSOLE = re.compile(r"^\S+ \[(?:debug|info|warning|warn|error|critical|exception)\s*\] (\S+)\s*(.*)$")
_CONSOLE_KV = re.compile(r"([\w.-]+)=('[^']*'|\"[^\"]*\"|\S+)")
_JSON_SKIP = {"event", "level", "timestamp", "logger"}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def level_of(detected: str | None) -> str:
    return _LEVEL_OF.get(detected or "", "info")


def parse_line(text: str) -> tuple[str, list[list[str]]]:
    """A line's event and fields, from structlog's JSON (production) or
    console (development) output; any other line is its own event."""
    if text.startswith("{"):
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        if isinstance(body, dict) and "event" in body:
            kv = [
                [k, v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)]
                for k, v in body.items()
                if k not in _JSON_SKIP
            ]
            return str(body["event"]), kv
    if m := _CONSOLE.match(text):
        return m[1], [[k, v] for k, v in _CONSOLE_KV.findall(m[2])]
    return text, []


def _string(text: str) -> str:
    """A LogQL string: LogQL reads Go's escapes, which JSON's are a subset of."""
    return json.dumps(text, ensure_ascii=False)


def _literal(text: str) -> str:
    """`text` as an RE2 pattern that matches it literally, as Go's
    `regexp.QuoteMeta` writes it."""
    return re.sub(r"[\\.+*?()|\[\]{}^$]", r"\\\g<0>", text)


def _any(values: tuple[str, ...]) -> str:
    return _string("|".join(_literal(v) for v in values))


@dataclass(frozen=True)
class Subject:
    """The ids a student's or device's lines carry, in `user_id` and
    `device_id`."""

    user_ids: tuple[str, ...]
    device_ids: tuple[str, ...]


def pipeline(services: list[str], contains: str, subject: Subject | None) -> str:
    """The stream selector and filters that the lines and the counts share."""
    query = f"{{service=~{_string('|'.join(services) or '.+')}}}"
    if contains:
        query += f" |~ {_string('(?i)' + _literal(contains))}"
    if subject:
        # Equality, never a regex: an id is matched whole.
        held = [f"user_id={_string(i)}" for i in subject.user_ids] + [
            f"device_id={_string(i)}" for i in subject.device_ids
        ]
        query += (
            f" |~ {_any(subject.user_ids + subject.device_ids)}"
            ' | json user_id="user_id", device_id="device_id" | __error__=""'
            f" | {' or '.join(held)}"
        )
    return query


def with_levels(query: str, levels: Sequence[str]) -> str:
    if not levels:
        return query
    detected = tuple(d for level in levels for d in LEVELS[level])
    return f"{query} | detected_level=~{_any(detected)}"


def counts(query: str, seconds: int) -> str:
    """Lines per service and level over the last `seconds` before the query time."""
    return f"sum by (service, detected_level) (count_over_time({query} [{seconds}s]))"


def to_ns(at: datetime) -> int:
    return (at - _EPOCH) // timedelta(microseconds=1) * 1000


def _iso(ns: int) -> str:
    at = _EPOCH + timedelta(milliseconds=ns // 1_000_000)
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def lines(streams: list[dict], limit: int) -> tuple[list[dict], bool]:
    """The newest `limit` lines of Loki's streams, newest first, and whether
    there were more."""
    entries = sorted(
        ((int(ns), s["stream"], text) for s in streams for ns, text in s["values"]),
        key=lambda e: e[0],
        reverse=True,
    )
    shown = []
    for ns, labels, text in entries[:limit]:
        event, kv = parse_line(text)
        service = labels.get("service", "")
        shown.append({
            # The same line in two answers, which the page's live mode merges.
            "id": f"{ns}-{zlib.crc32(f'{service} {text}'.encode()):08x}",
            "ts": _iso(ns),
            "level": level_of(labels.get("detected_level")),
            "service": service,
            "event": event,
            "kv": kv,
        })
    return shown, len(entries) > limit


def facets(
    counted: list[tuple[str, str, int]], levels: Sequence[str], services: Sequence[str]
) -> dict:
    """From (service, level, lines): each level's count within the chosen
    services, and each service's within the chosen levels."""
    by_level: Counter[str] = Counter()
    by_service: Counter[str] = Counter()
    for service, level, n in counted:
        if not services or service in services:
            by_level[level] += n
        if not levels or level in levels:
            by_service[service] += n

    def rows(c: Counter[str]) -> list[dict]:
        return [{"value": v, "count": n} for v, n in c.most_common() if n]

    return {"level": rows(by_level), "service": rows(by_service)}


async def loki(path: str, form: dict[str, Any]) -> list[dict]:
    """`data.result` of a Loki query; 502 when Loki cannot answer."""
    try:
        async with httpx.AsyncClient(base_url=LOKI_URL, timeout=LOKI_TIMEOUT) as client:
            r = await client.post(f"/loki/api/v1/{path}", data=form)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Loki is unavailable.") from exc
    if r.status_code != 200:
        raise HTTPException(502, f"Loki refused the query: {r.text.strip()[:200]}")
    return r.json()["data"]["result"]
