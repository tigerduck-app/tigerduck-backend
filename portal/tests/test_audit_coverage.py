"""Every portal route that changes state, shows one student's data or lists
many students or devices writes an audit row.

Reads the route modules rather than running them: the routes need a database
these tests do not have. A new route has to land in one of the sets below.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROUTES = Path(__file__).resolve().parents[1] / "app" / "routes"
WRITE_METHODS = {"post", "put", "patch", "delete"}
# POSTs that change nothing in the database, or hold an audience for a send
# without sending. Staging a restore keeps a file in the portal's volume; the
# restore itself writes the audit row.
READ_ONLY_WRITES = {
    ("backup.py", "stage_rollback"),
    ("backup.py", "stage_upload"),
    ("custom_push.py", "preview"),
    ("custom_push.py", "hold_audience"),
    ("student.py", "preview_intervention"),
}
# Writes the backend's admin listener records in admin_audit_log itself, in
# the change's transaction, with the operator `forward_to_backend` names in
# X-Admin-Actor.
BACKEND_AUDITED_WRITES = {
    ("course_announcements.py", "reextract"),
    ("custom_push.py", "send"),
    ("moodle/push.py", "force_push_tick"),
    ("links.py", "create_link"),
    ("links.py", "test_link"),
    ("links.py", "update_link"),
    ("student.py", "intervene"),
    ("student.py", "undo_intervention"),
    ("student.py", "push_check"),
    *(
        ("tls_pins.py", name)
        for name in (
            "add_pin", "remove_pin", "set_monitored_hosts", "extend_expiry",
            "set_auto_publish", "publish", "resign",
        )
    ),
}
# GETs that return one student's data (user.view) or many students' ids or
# devices (user.list).
PERSONAL_READS = {
    ("audit.py", "list_audit"),
    ("course_announcements.py", "get_announcement"),
    ("course_announcements.py", "list_announcements"),
    ("review_inbox.py", "inbox"),
    *(
        ("student.py", name)
        for name in ("student", "timeline", "timetable", "sync", "push_queue", "sessions", "pen_pals")
    ),
    ("device_lists.py", "list_members"),
    ("devices.py", "list_devices"),
    ("device_page.py", "device_detail"),
    ("device_page.py", "device_timeline"),
    ("crashes.py", "crashes"),
    ("crashes.py", "crash"),
    ("moodle/inspection.py", "list_moodle_students"),
    ("moodle/inspection.py", "search_students"),
    ("moodle/inspection.py", "student_timetable"),
    ("moodle/inspection.py", "sync_courses"),
    ("moodle/inspection.py", "sync_events"),
    ("moodle/jobs.py", "list_moodle_jobs"),
    ("moodle/jobs.py", "retry_preview"),
    ("moodle/logs.py", "sync_logs"),
    ("moodle/status.py", "moodle_stats"),
    ("users.py", "get_user"),
}
# GETs that return neither.
OTHER_READS = {
    ("academic_calendar.py", "get_calendar"),
    ("crashes.py", "summary"),
    ("app_home.py", "app_home"),
    ("announcement.py", "get_bulletin"),
    ("announcement.py", "list_bulletins"),
    ("announcement.py", "taxonomy"),
    ("app_minimums.py", "minimums"),
    ("app_versions.py", "app_versions"),
    ("app_versions.py", "daily"),
    ("app_versions.py", "version_detail"),
    ("backup.py", "list_restores"),
    ("backup_status.py", "backup_status"),
    ("trends.py", "trend"),
    ("course_announcements.py", "pending_count"),
    ("course_changes.py", "list_changes"),
    ("course_changes.py", "list_courses"),
    ("custom_push.py", "recent"),
    ("custom_push.py", "send_state"),
    ("device_lists.py", "get_list"),
    ("device_lists.py", "list_lists"),
    ("links.py", "list_links"),
    ("moodle/status.py", "moodle_status"),
    ("overview.py", "activity"),
    ("overview.py", "overview"),
    ("status.py", "env_info"),
    ("status.py", "health"),
    ("status.py", "ready"),
    ("status.py", "status_payload"),
    ("status.py", "version_info"),
    ("tls_pins.py", "get_tls_pins"),
    ("users.py", "user_stats"),
}


def _functions() -> list[tuple[str, ast.AsyncFunctionDef, str]]:
    """(module path, node, source) for every async function of the routes."""
    found = []
    for path in sorted(ROUTES.rglob("*.py")):
        source = path.read_text()
        module = path.relative_to(ROUTES).as_posix()
        for node in ast.parse(source).body:
            if isinstance(node, ast.AsyncFunctionDef):
                found.append((module, node, ast.get_source_segment(source, node)))
    return found


def _routes() -> list[tuple[str, str, str, str]]:
    """(module path, function, HTTP method, source) for every route."""
    return [
        (module, node.name, deco.func.attr, body)
        for module, node, body in _functions()
        for deco in node.decorator_list
        if isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
    ]


def _audits() -> re.Pattern:
    """A call of audit() or of a function of the routes that calls it."""
    names = {"audit", "audit_each"}
    while True:
        pattern = re.compile(rf"await ({'|'.join(sorted(names))})\(")
        more = {node.name for _, node, body in _functions() if pattern.search(body)} - names
        if not more:
            return pattern
        names |= more


def test_every_write_route_calls_audit() -> None:
    writes = [r for r in _routes() if r[2] in WRITE_METHODS]
    audits = _audits()
    missing = [
        (module, name)
        for module, name, _, body in writes
        if (module, name) not in READ_ONLY_WRITES | BACKEND_AUDITED_WRITES
        and not audits.search(body)
    ]
    unforwarded = [
        (module, name)
        for module, name, _, body in writes
        if (module, name) in BACKEND_AUDITED_WRITES
        and "await _forward(" not in body
        and "await forward_to_backend(" not in body
    ]

    assert len(writes) > 20
    assert not missing, f"write routes without an audit() call: {missing}"
    assert not unforwarded, f"backend-audited routes that skip _forward: {unforwarded}"


def test_every_read_route_is_classified_and_personal_reads_call_audit() -> None:
    reads = {(m, n): body for m, n, method, body in _routes() if method == "get"}

    unclassified = set(reads) - PERSONAL_READS - OTHER_READS
    assert not unclassified, f"add these GET routes to PERSONAL_READS or OTHER_READS: {unclassified}"
    audits = _audits()
    missing = [key for key in PERSONAL_READS if not audits.search(reads[key])]
    assert not missing, f"personal reads without an audit() call: {missing}"
