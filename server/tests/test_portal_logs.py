"""The Logs page's search (docs/portal/MOCK-SPEC.md 2.9) with Loki faked: a
student or device resolved to the ids lines carry, the audit row a student
search writes, and the checks on the range. In the server suite for the
reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.logs import to_ns  # noqa: E402
from portal.app.routes import logs as routes  # noqa: E402
from server.auth.models import User, UserDevice  # noqa: E402
from server.models import DeviceRegistration  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _request  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

LINE = '{"event": "sync.run", "level": "info", "timestamp": "x", "job": "courses"}'


@pytest.fixture
def loki(monkeypatch) -> list[tuple[str, dict]]:
    calls: list[tuple[str, dict]] = []

    async def fake(path: str, form: dict) -> list[dict]:
        calls.append((path, form))
        if path == "query":
            return [{"metric": {"service": "backend", "detected_level": "info"}, "value": [0, "2"]}]
        return [{
            "stream": {"service": "backend", "detected_level": "info"},
            "values": [["1764550800000000000", LINE]],
        }]

    monkeypatch.setattr(routes, "loki", fake)
    return calls


def _query(minutes: int = 60, **body) -> routes.LogQuery:
    now = datetime.now(UTC)
    return routes.LogQuery.model_validate(
        {"from": (now - timedelta(minutes=minutes)).isoformat(), "to": now.isoformat(), **body}
    )


async def _student(db_session) -> tuple[str, str]:
    user = User(student_id="B11000001", display_name="Wang Xiaoming")
    db_session.add(user)
    await db_session.flush()
    device = UserDevice(user_id=user.id, client_device_id="C-1", platform="ios")
    db_session.add(device)
    await db_session.commit()
    return str(user.id), str(device.id)


async def _searches(pool) -> list[tuple[str, str]]:
    rows = await pool.fetch(
        "SELECT action, target_user_id::text AS uid, detail FROM admin_audit_log ORDER BY id"
    )
    # The row keeps no search text.
    assert all(r["detail"] in (None, "{}") for r in rows)
    return [(r["action"], r["uid"]) for r in rows]


async def test_a_student_search_matches_their_ids_and_is_audited_once(loki, pool, db_session):
    user_id, device_id = await _student(db_session)
    body = _query(subject={"kind": "student", "text": " b11000001 "}, services=["backend"])

    found = await routes.query_logs(body, _request(), pool=pool)
    await routes.query_logs(body, _request(), pool=pool)

    assert found["subject"] == {"kind": "student", "found": True}
    assert [{k: v for k, v in line.items() if k != "id"} for line in found["lines"]] == [{
        "ts": "2025-12-01T01:00:00.000Z", "level": "info", "service": "backend",
        "event": "sync.run", "kv": [["job", "courses"]],
    }]
    assert found["facets"]["level"] == [{"value": "info", "count": 2}]
    lines = loki[0][1]["query"]
    assert lines.startswith('{service=~"backend"}')
    # Not the client id, which the phone's earlier accounts used too.
    assert lines.endswith(f' | user_id="{user_id}" or device_id="{device_id}"')
    # The counts span every service, so the menu shows the others.
    assert loki[1][1]["query"].startswith('sum by (service, detected_level) (count_over_time({service=~".+"}')
    assert await _searches(pool) == [("logs.search_by_student", user_id)]


async def test_a_student_is_found_by_their_exact_name(loki, pool, db_session):
    await _student(db_session)

    named = await routes.query_logs(
        _query(subject={"kind": "student", "text": "Wang Xiaoming"}), _request(), pool=pool
    )
    part = await routes.query_logs(
        _query(subject={"kind": "student", "text": "Wang"}), _request(), pool=pool
    )

    assert named["subject"]["found"] and len(loki) == 2
    assert part == {
        "lines": [], "truncated": False, "subject": {"kind": "student", "found": False},
        "facets": {"level": [], "service": []},
    }
    assert len(loki) == 2


async def test_a_device_is_found_by_either_id_and_not_audited(loki, pool, db_session):
    _, device_id = await _student(db_session)

    for text in ("C-1", device_id):
        result = await routes.query_logs(
            _query(subject={"kind": "device", "text": text}), _request(), pool=pool
        )
        assert result["subject"] == {"kind": "device", "found": True}

    ranges = [q["query"] for path, q in loki if path == "query_range"]
    assert len(ranges) == 2
    assert all(q.endswith(f' | device_id="{device_id}" or device_id="C-1"') for q in ranges)
    assert await _searches(pool) == []


async def test_a_device_without_an_account_is_found(loki, pool, db_session):
    db_session.add(DeviceRegistration(
        device_id="anon-1", user_id="anon-1", pts_token_hex="", bundle_id="b", attrs_type="a",
        apns_env="production",
    ))
    await db_session.commit()

    result = await routes.query_logs(
        _query(subject={"kind": "device", "text": "anon-1"}), _request(), pool=pool
    )

    assert result["subject"] == {"kind": "device", "found": True}
    assert loki[0][1]["query"].endswith(' | device_id="anon-1"')


async def test_a_live_poll_looks_back_for_lines_that_arrived_late(loki, pool):
    body = _query()
    after = body.to - timedelta(seconds=5)

    result = await routes.query_logs(
        body.model_copy(update={"after": after}), _request(), pool=pool
    )

    assert [path for path, _ in loki] == ["query_range"]
    assert loki[0][1]["start"] == to_ns(after - routes.LIVE_OVERLAP)
    assert result["facets"] == {"level": [], "service": []}


async def test_lines_show_with_their_own_counts_when_the_count_fails(monkeypatch, pool):
    async def counts_time_out(path: str, form: dict) -> list[dict]:
        if path == "query":
            raise HTTPException(502, "Loki is unavailable.")
        return [{
            "stream": {"service": "backend", "detected_level": "warn"},
            "values": [["1764550800000000000", LINE], ["1764550801000000000", LINE]],
        }]

    monkeypatch.setattr(routes, "loki", counts_time_out)
    result = await routes.query_logs(_query(), _request(), pool=pool)

    assert len(result["lines"]) == 2
    assert result["facets"] == {
        "level": [{"value": "warning", "count": 2}], "service": [{"value": "backend", "count": 2}],
    }


async def test_a_range_ending_ahead_ends_now(loki, pool):
    body = _query()
    await routes.query_logs(
        body.model_copy(update={"to": body.to + timedelta(days=400)}), _request(), pool=pool
    )

    assert loki[0][1]["end"] <= to_ns(datetime.now(UTC))


async def test_the_range_lies_within_lokis_year(loki, pool):
    for minutes, to in ((60, -61), (366 * 1440, 0)):
        body = _query(minutes)
        body = body.model_copy(update={"to": body.to + timedelta(minutes=to)})
        with pytest.raises(HTTPException) as refused:
            await routes.query_logs(body, _request(), pool=pool)
        assert refused.value.status_code == 422

    await routes.query_logs(_query(365 * 1440), _request(), pool=pool)
    assert len(loki) == 2


@pytest.mark.parametrize(
    "body",
    [{"services": ["Backend"]}, {"services": ['a"}']}, {"levels": ["warn"]}, {"limit": 1001},
     {"services": ["backend"] * 21}, {"contains": "x" * 201}, {"contains": "a\ud800"},
     {"contains": "a\x00"}, {"contains": "a\u202e"},
     {"subject": {"kind": "student", "text": "b1\x00"}}],
)
async def test_a_malformed_query_is_refused(body):
    with pytest.raises(ValidationError):
        _query(**body)


async def test_finding_a_student_is_audited_even_when_loki_fails(monkeypatch, pool, db_session):
    user_id, _ = await _student(db_session)

    async def down(path: str, form: dict) -> list[dict]:
        raise HTTPException(502, "Loki is unavailable.")

    monkeypatch.setattr(routes, "loki", down)
    with pytest.raises(HTTPException):
        await routes.query_logs(
            _query(subject={"kind": "student", "text": "B11000001"}), _request(), pool=pool
        )

    assert await _searches(pool) == [("logs.search_by_student", user_id)]
