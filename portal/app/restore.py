"""The database side of a restore (routes/backup.py): what may restore, who
still writes, and what a restored dump predates: the audit rows it lacks, and
the accounts deleted since, which the backend deletes again as it starts
(server/auth/deletions.py).

Apart from the routes, whose upload needs python-multipart, so the backend's
suite can run this SQL on the real schema (server/tests/test_restore_safety.py).
"""
from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
from fastapi import HTTPException

from .db import APP_NAME
from .status import docker_containers

# server/migrations/versions, mounted read-only (docker-compose.yml).
MIGRATIONS_DIR = Path("/backend-migrations")
BACKEND_CONTAINER = "tigerduck-internal"
# A volume the backend mounts read-only at the same path (docker-compose.yml).
DELETIONS_LOG = Path("/var/lib/tigerduck/deletions/deletions.jsonl")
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


async def reapply(conn, carried: list) -> int:
    """Puts back the carried audit rows the restored dump predates; returns how many."""
    newest = await conn.fetchval("SELECT max(ts) FROM admin_audit_log")
    missing = [tuple(r) for r in carried if newest is None or r["ts"] > newest]
    if missing:
        await conn.executemany(_INSERT_AUDIT, missing)
    return len(missing)


def append_line(path: Path, entry: dict, mode: int) -> None:
    """Appends `entry` with the time as one JSON line, on disk before it returns."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, mode)
    with os.fdopen(fd, "a") as fh:
        # The newline first ends a line a killed portal left unfinished.
        line = json.dumps({**entry, "at": datetime.now(UTC).isoformat()}, default=str)
        fh.write(f"\n{line}\n")
        fh.flush()
        os.fsync(fh.fileno())


def record_deletion(user_id) -> None:
    """Records a deleted account before its transaction commits, so none goes
    unrecorded: one whose deletion then fails is deleted on the backend's next
    start. Raises when the volume is missing, which fails the deletion. Mode
    644: the backend runs as another user."""
    append_line(DELETIONS_LOG, {"user_id": str(user_id)}, 0o644)


async def seed_deletions(conn) -> int:
    """Starts the log, once, with the deletions the audit log recorded before it
    existed; returns how many. Runs before the portal serves, so no deletion
    appends meanwhile."""
    if DELETIONS_LOG.exists() or not DELETIONS_LOG.parent.is_dir():
        return 0
    try:
        rows = await conn.fetch(
            "SELECT target_user_id, ts FROM admin_audit_log"
            " WHERE action = 'user.deregister' AND target_user_id IS NOT NULL ORDER BY ts"
        )
    except asyncpg.UndefinedTableError:
        # A new install the backend has not migrated yet has deleted no one.
        return 0
    seed = DELETIONS_LOG.with_suffix(".seed")
    seed.write_text("".join(
        json.dumps({"user_id": str(r["target_user_id"]), "at": r["ts"].isoformat()}) + "\n"
        for r in rows
    ))
    seed.chmod(0o644)
    os.replace(seed, DELETIONS_LOG)
    return len(rows)
