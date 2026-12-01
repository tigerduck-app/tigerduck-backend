"""The Logs page's LogQL, and Loki's answers as the page shows them."""
from __future__ import annotations

import json

from app.logs import Subject, counts, facets, lines, parse_line, pipeline, with_levels


def test_a_backend_json_line_is_its_event_and_fields() -> None:
    line = '{"event": "push.sent", "level": "info", "timestamp": "x", "job_id": 5, "ok": true}'
    assert parse_line(line) == ("push.sent", [["job_id", "5"], ["ok", "true"]])


def test_a_console_line_is_its_event_and_fields() -> None:
    line = "2026-10-29T01:02:03Z [warning  ] moodle.sync.slow   duration_ms=9000 name='a b'"
    assert parse_line(line) == ("moodle.sync.slow", [["duration_ms", "9000"], ["name", "'a b'"]])


def test_any_other_line_is_its_own_event() -> None:
    for line in (
        "WARNING:apscheduler.scheduler: Run time of job was missed",
        "2026-10-29 01:02:03.123 UTC [61] FATAL:  role \"x\" does not exist",
        '{"msg": "no event"}',
        "{not json",
    ):
        assert parse_line(line) == (line, [])


def test_every_service_and_level_without_filters() -> None:
    assert with_levels(pipeline([], "", None), []) == '{service=~".+"}'


def test_services_levels_and_text_filter_the_query() -> None:
    query = with_levels(pipeline(["backend", "portal"], "a.b", None), ["error", "warning"])
    assert query == (
        '{service=~"backend|portal"} |~ "(?i)a\\\\.b"'
        ' | detected_level=~"error|critical|fatal|warn|warning"'
    )


def test_the_text_is_matched_literally() -> None:
    text = 'say "hi" \\ (x|y)* ^$ [1]{2} 中文 \n'
    query = pipeline([], text, None)
    pattern = json.loads(query.removeprefix('{service=~".+"} |~ '))
    assert pattern == '(?i)say "hi" \\\\ \\(x\\|y\\)\\* \\^\\$ \\[1\\]\\{2\\} 中文 \n'


def test_a_subject_matches_the_ids_lines_carry() -> None:
    query = pipeline([], "", Subject(("u1",), ("d1", "c.1")))
    assert query == (
        '{service=~".+"} |~ "u1|d1|c\\\\.1"'
        ' | json user_id="user_id", device_id="device_id" | __error__=""'
        ' | user_id="u1" or device_id="d1" or device_id="c.1"'
    )
    assert pipeline([], "", Subject((), ("d1",))).endswith(' | device_id="d1"')


def test_counts_group_by_service_and_level() -> None:
    assert counts('{service=~".+"}', 900) == (
        'sum by (service, detected_level) (count_over_time({service=~".+"} [900s]))'
    )


def _stream(service: str, level: str, *values: tuple[int, str]) -> dict:
    return {
        "stream": {"service": service, "detected_level": level},
        "values": [[str(ns), text] for ns, text in values],
    }


def test_lines_are_the_newest_first_across_streams() -> None:
    streams = [
        _stream("backend", "warn", (1_764_550_800_123_456_789, '{"event": "a", "level": "warning"}')),
        _stream("postgres", "unknown", (1_764_550_801_000_000_000, "plain")),
        _stream("backend", "info", (1_764_550_799_000_000_000, '{"event": "old"}')),
    ]

    shown, truncated = lines(streams, 2)

    assert [{k: v for k, v in line.items() if k != "id"} for line in shown] == [
        {"ts": "2025-12-01T01:00:01.000Z", "level": "info", "service": "postgres", "event": "plain", "kv": []},
        {"ts": "2025-12-01T01:00:00.123Z", "level": "warning", "service": "backend", "event": "a", "kv": []},
    ]
    assert truncated
    assert lines(streams, 3)[1] is False


def test_a_line_keeps_its_id_across_answers_and_differs_from_its_neighbours() -> None:
    ns = 1_764_550_800_123_456_789
    first = lines([_stream("backend", "info", (ns, "a"), (ns, "b"))], 10)[0]
    again = lines([_stream("backend", "info", (ns, "a"))], 10)[0]

    assert again[0]["id"] in {line["id"] for line in first}
    assert len({line["id"] for line in first}) == 2


def test_facets_count_each_menu_within_the_others_choice() -> None:
    counted = [
        ("backend", "error", 3), ("backend", "error", 1), ("backend", "info", 10),
        ("postgres", "error", 2), ("postgres", "info", 5),
    ]

    assert facets(counted, ["error"], ["backend"]) == {
        "level": [{"value": "info", "count": 10}, {"value": "error", "count": 4}],
        "service": [{"value": "backend", "count": 4}, {"value": "postgres", "count": 2}],
    }
    assert facets(counted, [], [])["level"] == [
        {"value": "info", "count": 15}, {"value": "error", "count": 6},
    ]
