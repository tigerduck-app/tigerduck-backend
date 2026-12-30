"""The database side of a restore (routes/backup.py): what may restore, who
still writes, and what a restored dump predates: the audit rows it lacks, and
the accounts deleted since, which the backend deletes again as it starts
(server/auth/deletions.py).

Apart from the routes, whose upload needs python-multipart, so the backend's
suite can run this SQL on the real schema (server/tests/test_restore_safety.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import asyncpg
from fastapi import HTTPException

from .db import APP_NAME
from .status import docker_containers

logger = logging.getLogger(__name__)

# server/migrations/versions, mounted read-only (docker-compose.yml).
MIGRATIONS_DIR = Path("/backend-migrations")
BACKEND_CONTAINER = "tigerduck-internal"
# A volume the backend mounts read-only at the same path (docker-compose.yml).
DELETIONS_LOG = Path("/var/lib/tigerduck/deletions/deletions.jsonl")
# The key of a line of that log that names an ended pen pal pairing, which the
# backend reads too (`server/pen_pals/endings.py`).
ENDED_PAIRING = "pen_pal_pairing"
JOURNAL_EVERY_S = 300
# Held by a restore from its first writer check to its last write, and by the
# timer's round, whose session the restore would count as a writer.
RESTORE_LOCK = asyncio.Lock()
# Docker's states for a container that runs no process.
_STOPPED = {"absent", "created", "exited", "dead"}
# A transaction's ts is its start: how long before a moment one that commits
# after it may have started.
_COMMIT_MARGIN = timedelta(hours=1)

_REVISION = re.compile(r"""^revision(?:\s*:\s*str)?\s*=\s*['"]([^'"]+)['"]""", re.M)
# A table or view in `pg_restore --list` output.
_TOC_OBJECT = re.compile(r"^\d+; \d+ \d+ (TABLE|VIEW) public (\S+) ", re.M)
_COPY_REVISION = re.compile(
    r"^COPY public\.alembic_version \(version_num\) FROM stdin;\n([^\n]+)\n\\\.$", re.M
)

# The portal's idle connections write nothing; the read-only monitor role
# (monitoring/postgres/monitor-role.sh) cannot write.
_OTHER_SESSIONS = """
SELECT count(*) FROM pg_stat_activity
WHERE datname = current_database() AND backend_type = 'client backend'
  AND pid <> pg_backend_pid()
  AND NOT (application_name = $1 AND state = 'idle')
  AND usename <> 'tigerduck_monitor'
"""

_AUDIT_COLUMNS = ("ts", "actor", "action", "target_user_id", "target_device_id", "detail", "ip")
# Added by later migrations, so a dump from before them lacks it: carried
# only into a restored table that has it.
_LATER_AUDIT_COLUMNS = ("reason_code",)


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


def dump_objects(toc: str) -> set[tuple[str, str]]:
    """The public tables and views in `pg_restore --list` output."""
    return set(_TOC_OBJECT.findall(toc))


def dump_revision(data: str) -> str | None:
    """The revision in `pg_restore --data-only --table=alembic_version` output."""
    match = _COPY_REVISION.search(data)
    return match.group(1) if match else None


async def live_objects(conn) -> set[tuple[str, str]]:
    """The public tables and views, named as `dump_objects` names them."""
    rows = await conn.fetch(
        "SELECT 'TABLE' AS kind, tablename AS name FROM pg_tables WHERE schemaname = 'public'"
        " UNION ALL SELECT 'VIEW', viewname FROM pg_views WHERE schemaname = 'public'"
    )
    return {(r["kind"], r["name"]) for r in rows}


async def drop_objects(conn, objects: set[tuple[str, str]]) -> None:
    """Drops live tables and views a dump lacks. `pg_restore --clean` drops only
    what the dump holds: the rest would block its drops or the `alembic upgrade`
    that recreates them from the dump's revision."""
    async with conn.transaction():
        for kind, name in sorted(objects, key=lambda o: o[0] != "VIEW"):
            quoted = name.replace('"', '""')
            await conn.execute(f'DROP {kind} IF EXISTS public."{quoted}" CASCADE')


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


async def _audit_columns(conn) -> list[str]:
    """The columns of `admin_audit_log` a restore carries, as this database has them."""
    present = {
        r["column_name"]
        for r in await conn.fetch(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = 'admin_audit_log'"
        )
    }
    return [*_AUDIT_COLUMNS, *(c for c in _LATER_AUDIT_COLUMNS if c in present)]


async def audit_since(conn, exported_at: datetime) -> list:
    """The audit rows a restore of an export from `exported_at` could lose."""
    columns = await _audit_columns(conn)
    try:
        return await conn.fetch(
            f"SELECT {', '.join(columns)} FROM admin_audit_log WHERE ts > $1 ORDER BY ts",
            exported_at - _COMMIT_MARGIN,
        )
    except asyncpg.UndefinedTableError:
        return []


async def reapply(conn, carried: list, exported_at: datetime) -> int:
    """Puts back the carried audit rows the restored dump lacks, matched by
    content rather than ts, with the columns the restored table has; returns
    how many."""
    columns = await _audit_columns(conn)
    restored = Counter(tuple(r) for r in await audit_since(conn, exported_at))
    missing = []
    for row in (tuple(r.get(c) for c in columns) for r in carried):
        if restored[row]:
            restored[row] -= 1
        else:
            missing.append(row)
    if missing:
        values = ", ".join(
            f"${i}::jsonb" if c == "detail" else f"${i}" for i, c in enumerate(columns, 1)
        )
        await conn.executemany(
            f"INSERT INTO admin_audit_log ({', '.join(columns)}) VALUES ({values})", missing
        )
    return len(missing)


async def live_flags(conn) -> list:
    """The rollout flags set now (routes/feature_flags.py), which a restore
    keeps: a dump from before one was turned off would turn it on again."""
    try:
        return await conn.fetch(
            "SELECT key, value, updated_at FROM system_settings WHERE key LIKE 'feature_flag.%'"
        )
    except asyncpg.UndefinedTableError:
        return []


async def keep_flags(conn, flags: list) -> None:
    """Puts `flags` over the restored dump's; one this database never set, as
    on a new host, stays the dump's."""
    if await conn.fetchval("SELECT to_regclass('system_settings')") is None:
        return
    await conn.executemany(
        "INSERT INTO system_settings (key, value, updated_at) VALUES ($1, $2::jsonb, $3)"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at",
        [tuple(f) for f in flags],
    )


# Pen pal rows a restore carries, by table, with their columns. The ids stay,
# as audit rows and an open portal page name them. The tables reference no
# other, so a dump that lacks them leaves the live ones in place.
_KEPT_PEN_PAL_ROWS = {
    "pen_pal_blocks": ("blocker", "blocked", "blocked_name", "created_at"),
    "pen_pal_reports": (
        "id", "reporter", "reporter_name", "reported", "reported_name", "reason", "details",
        "created_at", "handled_at", "handled_by", "outcome",
    ),
    "pen_pal_suspensions": (
        "id", "student_id", "since", "by", "reason", "lifted_at", "lifted_by", "account_deleted_at",
    ),
}


#: What a restore leaves in place when the dump lacks it.
KEPT_TABLES = {("TABLE", table) for table in _KEPT_PEN_PAL_ROWS}


async def live_moderation(conn) -> dict[str, tuple[list, int | None]]:
    """The pen pal blocks, reports and suspensions now, which a restore keeps:
    the dump lacks those made since. With each, the last id given, as a purged
    row's is never given again. Without students an empty one is left out, and
    the dump's rows stay: on a new host none was ever made, and the blocks go
    with the accounts."""
    kept = {}
    for table, columns in _KEPT_PEN_PAL_ROWS.items():
        try:
            rows = [tuple(r) for r in await conn.fetch(f"SELECT {', '.join(columns)} FROM {table}")]
            last = await conn.fetchval(f"SELECT last_value FROM {table}_id_seq") if "id" in columns else None
            kept[table] = rows, last
        except asyncpg.UndefinedTableError:
            return {}
    if await conn.fetchval("SELECT EXISTS (SELECT 1 FROM users)"):
        return kept
    return {table: held for table, held in kept.items() if held[0]}


async def keep_moderation(conn, kept: dict[str, tuple[list, int | None]]) -> None:
    """Replaces the restored dump's blocks, reports and suspensions with
    `kept`, ends the pairings of blocked pairs, and empties the links, the
    requests and the one-time codes: one reset, refused or withdrawn since
    the dump would be back. After `replay_deletions`, whose trigger removes
    the blocks of a student who has an account again."""
    for table in ("pen_pal_links", "pen_pal_sent", "pen_pal_received", "pen_pal_codes"):
        if await conn.fetchval("SELECT to_regclass($1)", table) is not None:
            await conn.execute(f"TRUNCATE {table}")
    for table, (rows, last) in kept.items():
        columns = _KEPT_PEN_PAL_ROWS[table]
        await conn.execute(f"DELETE FROM {table}")
        await conn.executemany(
            f"INSERT INTO {table} ({', '.join(columns)})"
            f" VALUES ({', '.join(f'${n}' for n in range(1, len(columns) + 1))})",
            rows,
        )
        if last is not None:
            await conn.execute(
                f"SELECT setval('{table}_id_seq', greatest($1, last_value)) FROM {table}_id_seq", last
            )
    if not kept or await conn.fetchval("SELECT to_regclass('pen_pal_pairings')") is None:
        return
    await conn.execute(
        """DELETE FROM pen_pal_pairings p USING users low, users high, pen_pal_blocks b
           WHERE low.id = p.low_user_id AND high.id = p.high_user_id
             AND (b.blocker, b.blocked) IN ((low.student_id, high.student_id), (high.student_id, low.student_id))"""
    )


def append_lines(path: Path, entries: list[dict], mode: int) -> None:
    """Appends each entry as one JSON line, on disk before it returns."""
    created = not path.exists()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, mode)
    with os.fdopen(fd, "a") as fh:
        # The newline first ends a line a killed portal left unfinished.
        fh.write("\n" + "".join(json.dumps(e, default=str) + "\n" for e in entries))
        fh.flush()
        os.fsync(fh.fileno())
    if created:
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def require_deletion_log() -> None:
    """Before an account is deleted: without the log, a restore would bring it back."""
    if not DELETIONS_LOG.parent.is_dir():
        raise HTTPException(503, "The account deletion log is not mounted")
    if not os.access(DELETIONS_LOG if DELETIONS_LOG.exists() else DELETIONS_LOG.parent, os.W_OK):
        raise HTTPException(503, "The account deletion log is not writable")


def _entries() -> list[tuple[str, datetime | None]]:
    """Each entry's account id and its time, when the time has a zone."""
    try:
        lines = DELETIONS_LOG.read_text().splitlines()
    except FileNotFoundError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
            user_id = str(uuid.UUID(entry["user_id"]))
        except (ValueError, TypeError, KeyError):
            # Blank, cut off or edited by hand: a cut-off one is written again.
            continue
        try:
            at = datetime.fromisoformat(entry["at"])
        except (ValueError, TypeError, KeyError):
            at = None
        entries.append((user_id, at if at is not None and at.tzinfo is not None else None))
    return entries


def _logged() -> tuple[set[str], datetime | None]:
    """The ids the log names, and its newest time."""
    entries = _entries()
    times = [at for _, at in entries if at is not None]
    return {user_id for user_id, _ in entries}, max(times, default=None)


def logged_since(since: datetime | None) -> tuple[int, datetime | None]:
    """How many entries with a time the log gained after `since` (all of
    them without one), and its newest time."""
    times = [at for _, at in _entries() if at is not None]
    return sum(since is None or at > since for at in times), max(times, default=None)


async def _unlogged(conn, before: datetime | None = None) -> dict[str, str]:
    """Each account a `user.deregister` audit row (before `before`) names and
    the log lacks, with the row's time."""
    ids, newest = _logged()
    try:
        rows = await conn.fetch(
            "SELECT target_user_id, ts FROM admin_audit_log"
            " WHERE action = 'user.deregister' AND target_user_id IS NOT NULL"
            " AND ($1::timestamptz IS NULL OR ts > $1)"
            " AND ($2::timestamptz IS NULL OR ts < $2) ORDER BY ts",
            newest and newest - _COMMIT_MARGIN,
            before,
        )
    except asyncpg.UndefinedTableError:
        # A new install the backend has not migrated yet has deleted no one.
        return {}
    return {
        str(r["target_user_id"]): r["ts"].isoformat()
        for r in rows
        if str(r["target_user_id"]) not in ids
    }


async def unlogged_deletions(conn, before: datetime) -> int:
    """How many deletions committed before `before` the log lacks: an append
    that failed, which a restore would undo."""
    return len(await _unlogged(conn, before))


async def reconcile_deletions(conn) -> int:
    """Appends each account a `user.deregister` audit row names and the log
    lacks, so the log holds every committed deletion; returns how many. Lines
    are 644: the backend runs as another user."""
    missing = await _unlogged(conn)
    if missing:
        append_lines(
            DELETIONS_LOG, [{"user_id": u, "at": at} for u, at in missing.items()], 0o644
        )
    return len(missing)


def _ended_pairings() -> set[uuid.UUID]:
    """The pen pal pairings the deletion log names as ended."""
    try:
        lines = DELETIONS_LOG.read_text().splitlines()
    except FileNotFoundError:
        return set()
    ended = set()
    for line in lines:
        try:
            ended.add(uuid.UUID(str(json.loads(line)[ENDED_PAIRING])))
        except (ValueError, TypeError, KeyError):
            # An account's line, or one blank, cut off or edited by hand.
            continue
    return ended


async def reconcile_endings(conn) -> int:
    """Copies the ended pen pal pairings the backend queued into the deletion
    log, so a restore can end them again; returns how many lines it wrote. A
    queued row stays a week, past several of the host's nightly copies of the
    log, so a log put back from one of them gets its newer lines again."""
    try:
        rows = await conn.fetch("SELECT id, pairing_id, ended_at FROM pen_pal_endings ORDER BY id")
    except asyncpg.UndefinedTableError:
        # A database from before pen pals has ended none.
        return 0
    logged = _ended_pairings()
    missing = {r["pairing_id"]: r["ended_at"] for r in rows if r["pairing_id"] not in logged}
    if missing:
        append_lines(
            DELETIONS_LOG,
            [{ENDED_PAIRING: pairing, "at": at.isoformat()} for pairing, at in missing.items()],
            0o644,
        )
    # Only rows read above: one committed since is not in the log yet,
    # however old the transaction that queued it.
    await conn.execute(
        "DELETE FROM pen_pal_endings WHERE id = ANY($1::bigint[]) AND ended_at < now() - interval '7 days'",
        [r["id"] for r in rows],
    )
    return len(missing)


async def replay_endings(conn) -> int:
    """After a restore, in the caller's transaction: ends every logged pairing
    the backup still holds and turns every switch of the rest off, since one
    turned off after the backup would be on again. Returns how many it ended."""
    if await conn.fetchval("SELECT to_regclass('pen_pal_pairings')") is None:
        return 0
    # The row's trigger cleans both students' pen_pals documents.
    done = await conn.execute(
        "DELETE FROM pen_pal_pairings WHERE id = ANY($1::uuid[])", list(_ended_pairings())
    )
    # The switches the dump has: the backend migrates an older one only later.
    switches = await conn.fetchval(
        """SELECT string_agg(format('%I = false', attname), ', ') FROM pg_attribute
           WHERE attrelid = 'pen_pal_pairings'::regclass AND NOT attisdropped AND attname LIKE '%\\_allows\\_%'"""
    )
    await conn.execute(f"UPDATE pen_pal_pairings SET {switches}")
    return int(done.rsplit(" ", 1)[-1])


async def journal_deletions(pool) -> None:
    """`reconcile_deletions` and `reconcile_endings`, logging a failure: the
    next round, deregister or restore tries again."""
    try:
        async with pool.acquire() as conn:
            await reconcile_deletions(conn)
            await reconcile_endings(conn)
    except Exception:
        logger.exception("account deletion log not reconciled")


async def replay_deletions(conn) -> list[str]:
    """Deletes, in the caller's transaction, every logged account the database
    holds, the way Deregister does; returns their ids. After a restore, so no
    portal page or export shows one; the backend does it again as it starts."""
    # Here, not at the top: deregister imports this module.
    from .routes.deregister import _delete_account

    ids, _ = _logged()
    present = await conn.fetch("SELECT id FROM users WHERE id = ANY($1::uuid[])", list(ids))
    for row in present:
        await _delete_account(conn, row["id"])
    return sorted(str(row["id"]) for row in present)


async def journal_on_a_timer(pool) -> None:
    """`journal_deletions` every few minutes: a student ends a pairing through
    the backend, which cannot write the log."""
    while True:
        await asyncio.sleep(JOURNAL_EVERY_S)
        # A restore journals by itself before it replaces the database.
        if not RESTORE_LOCK.locked():
            async with RESTORE_LOCK:
                await journal_deletions(pool)
