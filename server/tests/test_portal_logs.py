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
    assert found["lines"] == [{
        "ts": "2025-12-01T01:00:00.000Z", "level": "info", "service": "backend",
        "event": "sync.run", "kv": [["job", "courses"]],
    }]
    assert found["facets"]["level"] == [{"value": "info", "count": 2}]
    lines = loki[0][1]["query"]
    assert lines.startswith('{service=~"backend"}')
    assert f'user_id=~"{user_id}" or device_id=~"{device_id}|C-1"' in lines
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

    assert all(
        q["query"].endswith(f' | device_id=~"{device_id}|C-1"')
        for path, q in loki if path == "query_range"
    )
    assert await _searches(pool) == []


async def test_a_live_poll_asks_only_for_the_newer_lines(loki, pool):
    body = _query()
    after = body.to - timedelta(seconds=30)

    result = await routes.query_logs(
        body.model_copy(update={"after": after}), _request(), pool=pool
    )

    assert [path for path, _ in loki] == ["query_range"]
    assert loki[0][1]["start"] == to_ns(after + timedelta(milliseconds=1))
    assert result["facets"] == {"level": [], "service": []}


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
     {"contains": "x" * 201}],
)
async def test_a_malformed_query_is_refused(body):
    with pytest.raises(ValidationError):
        _query(**body)
