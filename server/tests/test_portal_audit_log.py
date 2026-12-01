"""The audit log's list (docs/portal/MOCK-SPEC.md 2.10 and 5.1) against the
server's table: each row's target by kind and internal id, never a student
id or its detail, a deleted account's rows kept with `target_exists` false,
and the facets. In the server suite for the reason
test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes import audit as routes  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _request  # noqa: E402
from server.tests.test_portal_student import _student  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _log(pool, action: str, *, user=None, device=None, reason_code=None, **detail) -> None:
    await pool.execute(
        "INSERT INTO admin_audit_log (actor, action, target_user_id, target_device_id, detail, reason_code)"
        " VALUES ('ops@example.com', $1, $2, $3, $4::jsonb, $5)",
        action, user, device, json.dumps(detail), reason_code,
    )


async def test_rows_name_targets_by_kind_and_leave_out_detail(pool, db_session):
    user, phone = await _student(db_session)
    gone = await pool.fetchval("INSERT INTO users DEFAULT VALUES RETURNING id")
    await _log(pool, "sync_switch.override", user=user.id, device=phone.id, reason_code="support_case",
               reason="free text")
    await _log(pool, "account.delete", user=gone)
    await _log(pool, "device.deregister_matching", registration_id="ipad-9", count=1)
    await _log(pool, "course_announcement.reextract", announcement_id="123-456")
    await _log(pool, "course_change.delete", change_id=77, term="1151")
    await _log(pool, "backup.export")
    await pool.execute("DELETE FROM users WHERE id = $1", gone)

    listed = await routes.list_audit(_request(path="/api/audit"), _Response(), pool=pool)

    rows = [(r["action"], r["target_kind"], r["target_id"], r["target_exists"], r["reason_code"])
            for r in listed["items"]]
    assert rows == [
        ("backup.export", "system", None, True, None),
        ("course_change.delete", "course_change", "77", False, None),
        ("course_announcement.reextract", "announcement", "123-456", False, None),
        ("device.deregister_matching", "device", "ipad-9", False, None),
        ("account.delete", "student", str(gone), False, None),
        ("sync_switch.override", "student", str(user.id), True, "support_case"),
    ]
    assert all(set(r) == {"id", "at", "actor", "action", "target_kind", "target_id", "target_exists",
                          "reason_code"} for r in listed["items"])
    assert {f["value"]: f["count"] for f in listed["facets"]["reason_code"]} == {"none": 5, "support_case": 1}
    logged = await pool.fetch("SELECT action, detail->>'route' AS route FROM admin_audit_log WHERE action LIKE '%.list'")
    assert [tuple(r) for r in logged] == [("audit.list", "/api/audit")]


async def test_the_list_filters_by_target_kind(pool, db_session):
    user, _ = await _student(db_session)
    await _log(pool, "student.view", user=user.id)
    await _log(pool, "backup.export")

    students = await routes.list_audit(_request(path="/api/audit"), _Response(), pool=pool, target_kind="student")

    assert [r["action"] for r in students["items"]] == ["student.view"]
    assert {f["value"] for f in students["facets"]["target_kind"]} == {"student", "system"}


class _Response:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {}
