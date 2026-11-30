"""The database side of a restore (routes/backup.py): what may restore, who
still writes, and the audit rows and deletions a restored dump predates.

Apart from the routes, whose upload needs python-multipart, so the backend's
suite can run this SQL on the real schema (server/tests/test_restore_safety.py).
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import asyncpg
from fastapi import HTTPException

from .db import APP_NAME
from .routes.deregister import _delete_account
from .status import docker_containers

# server/migrations/versions, mounted read-only (docker-compose.yml).
MIGRATIONS_DIR = Path("/backend-migrations")
BACKEND_CONTAINER = "tigerduck-internal"
# Docker's states for a container that runs no process.
_STOPPED = {"absent", "created", "exited", "dead"}

_REVISION = re.compile(r"""^revision(?:\s*:\s*str)?\s*=\s*['"]([^'"]+)['"]""", re.M)

# The read-only monitor role (monitoring/postgres/monitor-role.sh) cannot write.
_OTHER_SESSIONS = """
SELECT count(*) FROM pg_stat_activity
WHERE datname = current_database() AND backend_type = 'client backend'
  AND pid <> pg_backend_pid() AND application_name <> $1
  AND usename <> 'tigerduck_monitor'
"""

_AUDIT_COLUMNS = "ts, actor, action, target_user_id, target_device_id, detail, ip"
_INSERT_AUDIT = f"""
INSERT INTO admin_audit_log ({_AUDIT_COLUMNS})
VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7)
"""


def known_revisions() -> set[str]:
    """Every revision in the backend's migrations; `alembic upgrade head` starts from any."""
    found = {
        m.group(1)
        for path in MIGRATIONS_DIR.glob("*.py")
        for m in _REVISION.finditer(path.read_text())
    }
    if not found:
        raise HTTPException(500, f"No backend migrations readable in {MIGRATIONS_DIR}")
    return found


async def live_tables(conn) -> set[str]:
    """Alembic's tables. `pg_restore --clean` drops only what the dump holds, so
    a table the dump lacks would stay behind for `alembic upgrade` to trip on."""
    return {r["tablename"] for r in await conn.fetch(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    )}


async def writers(conn) -> list[str]:
    """What still writes to the database; a restore runs only when nothing does."""
    containers = {c["name"]: c["state"] for c in await docker_containers()}
    if "(docker socket)" in containers:
        state = "unknown"
    else:
        state = containers.get(BACKEND_CONTAINER, "absent")
    blockers = []
    if state not in _STOPPED:
        blockers.append(f"Backend container: {state}")
    sessions = await conn.fetchval(_OTHER_SESSIONS, APP_NAME)
    if sessions:
        blockers.append(f"Other database sessions: {sessions}")
    return blockers


async def audit_since(conn, since: datetime) -> list:
    """Audit rows written after the export, which the restore would lose."""
    try:
        return await conn.fetch(
            f"SELECT {_AUDIT_COLUMNS} FROM admin_audit_log WHERE ts > $1 ORDER BY ts", since
        )
    except asyncpg.UndefinedTableError:
        return []


async def reapply(conn, carried: list) -> tuple[list, int]:
    """Puts back the carried audit rows the restored dump predates and deletes
    again the accounts they deregistered. Returns (accounts deleted, rows put back)."""
    newest = await conn.fetchval("SELECT max(ts) FROM admin_audit_log")
    missing = [tuple(r) for r in carried if newest is None or r["ts"] > newest]
    if missing:
        await conn.executemany(_INSERT_AUDIT, missing)
    deregistered = {
        r["target_user_id"]
        for r in carried
        if r["action"] == "user.deregister" and r["target_user_id"] is not None
    }
    deleted = []
    for user_id in sorted(deregistered):
        if await conn.fetchval("SELECT 1 FROM users WHERE id = $1", user_id):
            await _delete_account(conn, user_id)
            deleted.append(user_id)
    return deleted, len(missing)
