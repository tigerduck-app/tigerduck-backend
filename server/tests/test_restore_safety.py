"""What a portal restore relies on, against the real schema.

The portal's own tests run without a database; its restore SQL
(`portal/app/restore.py`) is checked here, beside the backend startup
that finishes a restore's cleanup.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tarfile
import types
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from portal.app import db as portal_db  # noqa: E402
from portal.app import restore as restore_db  # noqa: E402
from portal.app.status import live_revision  # noqa: E402
from server.tests.test_portal_account_deregister import (  # noqa: E402
    _deregister_previewed,
    _preview,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

@asynccontextmanager
async def _pool(test_settings):
    pool = await asyncpg.create_pool(portal_db._asyncpg_dsn(test_settings.database_url))
    try:
        yield pool
    finally:
        await pool.close()


@asynccontextmanager
async def _backend(test_settings, monkeypatch, deletions_log: Path):
    """The backend's startup, recording whether its scheduler had started when
    the deletion replay ran and when the purges were started."""
    from server import main

    app = main.create_app(
        test_settings.model_copy(
            update={"skip_llm_probe": True, "account_deletions_log": deletions_log}
        )
    )
    app.state.scheduler_at = {}
    replay, purges = main.replay_account_deletions, main.run_retention_purges

    def running() -> bool:
        scheduler = getattr(app.state, "scheduler", None)
        return scheduler is not None and scheduler.running

    async def replay_recorded(*args):
        app.state.scheduler_at["replay"] = running()
        return await replay(*args)

    def purges_recorded(*args):
        app.state.scheduler_at["purges"] = running()
        return purges(*args)

    monkeypatch.setattr(main, "replay_account_deletions", replay_recorded)
    monkeypatch.setattr(main, "run_retention_purges", purges_recorded)
    async with main.lifespan(app):
        yield app


async def test_the_retention_purges_start_before_the_scheduler_without_holding_startup(
    test_settings, db_session, monkeypatch, tmp_path
) -> None:
    """A restored dump brings back rows the nightly purges had removed."""
    await db_session.execute(
        text(
            "INSERT INTO admin_audit_log (ts, actor, action)"
            " VALUES (now() - interval '1100 days', 'ops', 'user.view')"
        )
    )
    await db_session.commit()

    async with _backend(test_settings, monkeypatch, tmp_path / "deletions.jsonl") as app:
        await app.state.retention_purges
        remaining = await db_session.scalar(text("SELECT count(*) FROM admin_audit_log"))

    assert remaining == 0
    assert app.state.scheduler_at == {"replay": False, "purges": False}


async def test_a_startup_step_that_fails_starts_no_purge(
    test_settings, db_session, monkeypatch, tmp_path
) -> None:
    from server import main

    started = []

    async def seed_fails(session):
        raise RuntimeError("seed failed")

    def purges(*args):
        started.append(args)
        return asyncio.sleep(0)

    monkeypatch.setattr(main, "ensure_default_policies", seed_fails)
    monkeypatch.setattr(main, "run_retention_purges", purges)
    app = main.create_app(
        test_settings.model_copy(
            update={"skip_llm_probe": True, "account_deletions_log": tmp_path / "deletions.jsonl"}
        )
    )

    with pytest.raises(RuntimeError, match="seed failed"):
        async with main.lifespan(app):
            pass

    assert started == []


async def test_a_purge_that_never_ends_holds_no_startup(
    test_settings, db_session, monkeypatch, tmp_path
) -> None:
    from server.scheduler import runtime

    async def endless(session_factory, settings):
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime, "RETENTION_PURGES", (("endless", endless),))

    async def start() -> bool:
        async with _backend(test_settings, monkeypatch, tmp_path / "deletions.jsonl") as app:
            return not app.state.retention_purges.done()

    assert await asyncio.wait_for(start(), timeout=60)


def _sessions(blockers: list[str]) -> int:
    prefix = "Other database sessions: "
    return next((int(b.removeprefix(prefix)) for b in blockers if b.startswith(prefix)), 0)


async def test_a_restore_counts_every_session_but_the_portals_idle_ones(
    test_settings, db_session, monkeypatch
) -> None:
    async def no_containers():
        return []

    monkeypatch.setattr(restore_db, "docker_containers", no_containers)
    portal = SimpleNamespace(state=SimpleNamespace(settings=test_settings))
    await portal_db.open_pool(portal)
    dsn = portal_db._asyncpg_dsn(test_settings.database_url)
    named = {"application_name": portal_db.APP_NAME}
    try:
        async with portal.state.pool.acquire() as conn:
            # The suite's own sessions on this database.
            base = _sessions(await restore_db.writers(conn))
            idle_portal = await asyncpg.connect(dsn, server_settings=named)
            busy_portal = await asyncpg.connect(dsn, server_settings=named)
            writer = await asyncpg.connect(dsn)
            try:
                idle = _sessions(await restore_db.writers(conn))
                # A deregister in flight on another portal connection.
                deregister = busy_portal.transaction()
                await deregister.start()
                await busy_portal.execute("SELECT 1")
                in_flight = _sessions(await restore_db.writers(conn))
                await deregister.rollback()
            finally:
                await writer.close()
                await busy_portal.close()
                await idle_portal.close()
            after = _sessions(await restore_db.writers(conn))
    finally:
        await portal.state.pool.close()

    assert (idle, in_flight, after) == (base + 1, base + 2, base)


async def test_reapply_puts_back_by_content_the_audit_rows_the_restored_dump_lacks(
    test_settings, db_session
) -> None:
    exported_at = datetime.now(UTC) - timedelta(hours=1)
    insert = (
        "INSERT INTO admin_audit_log (ts, actor, action, target_user_id, detail)"
        " VALUES ($1, 'ops', $2, $3, $4::jsonb)"
    )
    user_id = uuid.uuid4()
    conn = await asyncpg.connect(portal_db._asyncpg_dsn(test_settings.database_url))
    try:
        await conn.execute(insert, exported_at - timedelta(hours=3), "backup.export", None, "{}")
        # Started before the export, committed after it: not in the export.
        await conn.execute(
            insert, exported_at - timedelta(minutes=10), "user.deregister", user_id,
            '{"devices": 0}',
        )
        await conn.execute(insert, exported_at + timedelta(minutes=30), "user.view", user_id, "{}")
        await conn.execute(
            "UPDATE admin_audit_log SET reason_code = 'support_case' WHERE action = 'user.deregister'"
        )
        carried = await restore_db.audit_since(conn, exported_at)
        # Restoring the export brings back its audit log.
        await conn.execute(
            "DELETE FROM admin_audit_log WHERE ts > $1", exported_at - timedelta(hours=2)
        )

        async with conn.transaction():
            first = await restore_db.reapply(conn, carried, exported_at)
        again = await restore_db.reapply(conn, carried, exported_at)

        rows = await conn.fetch(
            "SELECT action, detail, reason_code FROM admin_audit_log ORDER BY ts"
        )
        revision = await live_revision(conn)
    finally:
        await conn.close()

    assert (first, again) == (2, 0)
    assert [r["action"] for r in rows] == ["backup.export", "user.deregister", "user.view"]
    assert json.loads(rows[1]["detail"]) == {"devices": 0}
    assert [r["reason_code"] for r in rows] == [None, "support_case", None]
    # The suite builds its schema without Alembic.
    assert revision is None


async def test_reapply_into_a_dump_from_before_reason_code_leaves_it_out(
    test_settings, db_session
) -> None:
    exported_at = datetime.now(UTC) - timedelta(hours=1)
    conn = await asyncpg.connect(portal_db._asyncpg_dsn(test_settings.database_url))
    try:
        await conn.execute(
            "INSERT INTO admin_audit_log (ts, actor, action, reason_code)"
            " VALUES ($1, 'ops', 'student.intervene', 'test')",
            exported_at + timedelta(minutes=5),
        )
        carried = await restore_db.audit_since(conn, exported_at)
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute("DELETE FROM admin_audit_log")
            await conn.execute("ALTER TABLE admin_audit_log DROP COLUMN reason_code")
            put_back = await restore_db.reapply(conn, carried, exported_at)
            actions = await conn.fetch("SELECT action FROM admin_audit_log")
        finally:
            await tx.rollback()
    finally:
        await conn.close()

    assert put_back == 1
    assert [r["action"] for r in actions] == ["student.intervene"]


async def test_the_known_revisions_are_every_alembic_revision(monkeypatch) -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    monkeypatch.setattr(restore_db, "MIGRATIONS_DIR", REPO_ROOT / "server" / "migrations" / "versions")
    script = ScriptDirectory.from_config(Config(str(REPO_ROOT / "alembic.ini")))

    assert restore_db.known_revisions() == {s.revision for s in script.walk_revisions()}


async def test_a_purge_that_fails_at_startup_leaves_the_others_to_run(
    test_settings, monkeypatch
) -> None:
    """A crash loop on one purge would keep the whole backend down."""
    from server.scheduler import runtime

    ran = []

    async def broken(session_factory, settings):
        raise RuntimeError("canceling statement due to lock timeout")

    async def fine(session_factory, settings):
        ran.append("fine")

    monkeypatch.setattr(runtime, "RETENTION_PURGES", (("broken", broken), ("fine", fine)))

    await runtime.run_retention_purges(object(), test_settings)

    assert ran == ["fine"]


async def test_the_live_tables_and_views_a_dump_lacks_are_dropped(
    test_settings, db_session
) -> None:
    conn = await asyncpg.connect(portal_db._asyncpg_dsn(test_settings.database_url))
    try:
        await conn.execute("CREATE TABLE added_later (id int)")
        await conn.execute("CREATE VIEW added_view AS SELECT id FROM users")
        before = await restore_db.live_objects(conn)
        await restore_db.drop_objects(
            conn, {("TABLE", "added_later"), ("VIEW", "added_view")}
        )
        after = await restore_db.live_objects(conn)
    finally:
        await conn.close()

    assert {("TABLE", "users"), ("TABLE", "added_later"), ("VIEW", "added_view")} <= before
    assert before - after == {("TABLE", "added_later"), ("VIEW", "added_view")}


@pytest.mark.skipif(
    not (shutil.which("pg_dump") and shutil.which("pg_restore")),
    reason="needs pg_dump and pg_restore",
)
async def test_real_pg_restore_output_names_the_dumps_tables(
    test_settings, db_session, tmp_path
) -> None:
    dsn = portal_db._asyncpg_dsn(test_settings.database_url)
    dump = tmp_path / "suite.dump"
    made = subprocess.run(
        ["pg_dump", "--format=custom", "--no-owner", f"--file={dump}", dsn],
        capture_output=True, text=True,
    )
    if made.returncode != 0 and "version mismatch" in made.stderr:
        pytest.skip(made.stderr.strip())
    assert made.returncode == 0, made.stderr
    toc = subprocess.run(["pg_restore", "--list", str(dump)], capture_output=True, text=True)
    data = subprocess.run(
        ["pg_restore", "--data-only", "--table=alembic_version", "--file=-", str(dump)],
        capture_output=True, text=True,
    )

    assert {("TABLE", "users"), ("TABLE", "admin_audit_log")} <= restore_db.dump_objects(toc.stdout)
    # The suite builds its schema without Alembic.
    assert restore_db.dump_revision(data.stdout) is None


async def _rows(conn, table: str, user_id) -> list:
    column = "id" if table == "users" else "user_id"
    return await conn.fetch(f"SELECT * FROM {table} WHERE {column} = $1", user_id)


async def _put_back(conn, table: str, rows: list) -> None:
    for row in rows:
        columns = ", ".join(row.keys())
        values = ", ".join(f"${i}" for i in range(1, len(row) + 1))
        await conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({values})", *row.values())


async def _student(pool, student_id: str):
    async with pool.acquire() as conn:
        user_id = await conn.fetchval(
            "INSERT INTO users (student_id) VALUES ($1) RETURNING id", student_id
        )
        await conn.execute(
            "INSERT INTO external_accounts (user_id, provider, external_user_id)"
            " VALUES ($1, 'ntust_sso', $2)",
            user_id, student_id,
        )
    return user_id


async def _deregister(pool, student_id: str):
    """Deregister's preview, then the deregister it allows."""
    preview = await _preview(pool, student_id)
    return await _deregister_previewed(pool, preview["preview_id"], student_id)


def _logged(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line]


async def test_an_account_deleted_after_a_dump_is_deleted_again_before_writers_start(
    test_settings, db_session, monkeypatch, portal_deletions_log
) -> None:
    """Deleted with the portal, then brought back by restoring a dump taken
    before the deletion: the backend deletes it again before its scheduler."""

    async with _pool(test_settings) as pool:
        user_id = await _student(pool, "B10000003")
        async with pool.acquire() as conn:
            dumped = {t: await _rows(conn, t, user_id) for t in ("users", "external_accounts")}

        deleted = await _deregister(pool, "B10000003")
        assert deleted.status_code == 200

        async with pool.acquire() as conn:
            for table, rows in dumped.items():
                await _put_back(conn, table, rows)

        async with _backend(test_settings, monkeypatch, portal_deletions_log) as app:
            left = await pool.fetchval(
                "SELECT count(*) FROM external_accounts WHERE user_id = $1", user_id
            ) + await pool.fetchval("SELECT count(*) FROM users WHERE id = $1", user_id)

    assert left == 0
    assert app.state.scheduler_at["replay"] is False
    (record,) = _logged(portal_deletions_log)
    assert set(record) == {"user_id", "at"}
    assert record["user_id"] == str(user_id)
    assert portal_deletions_log.stat().st_mode & 0o777 == 0o644


async def test_a_deregister_that_rolls_back_leaves_no_line_and_the_account_stays(
    test_settings, db_session, monkeypatch, portal_deletions_log
) -> None:
    from portal.app.routes import deregister as route

    async def failing_audit(*args, **kwargs):
        raise RuntimeError("admin_audit_log is locked")

    async with _pool(test_settings) as pool:
        user_id = await _student(pool, "B10000004")
        preview = await _preview(pool, "B10000004")
        monkeypatch.setattr(route, "audit", failing_audit)
        with pytest.raises(RuntimeError):
            await _deregister_previewed(pool, preview["preview_id"], "B10000004")
        async with _backend(test_settings, monkeypatch, portal_deletions_log):
            left = await pool.fetchval("SELECT count(*) FROM users WHERE id = $1", user_id)

    assert _logged(portal_deletions_log) == []
    assert left == 1


async def test_a_committed_deregister_whose_line_was_not_written_is_journaled_at_the_next_start(
    test_settings, db_session, monkeypatch, portal_deletions_log
) -> None:

    append = restore_db.append_lines

    def disk_full(*args, **kwargs):
        raise OSError("No space left on device")

    async with _pool(test_settings) as pool:
        user_id = await _student(pool, "B10000005")
        monkeypatch.setattr(restore_db, "append_lines", disk_full)
        deleted = await _deregister(pool, "B10000005")
        unjournaled = _logged(portal_deletions_log)
        monkeypatch.setattr(restore_db, "append_lines", append)
        # What the portal runs as it starts.
        await restore_db.journal_deletions(pool)

    assert deleted.status_code == 200
    assert unjournaled == []
    assert [r["user_id"] for r in _logged(portal_deletions_log)] == [str(user_id)]


async def test_a_deregister_without_the_deletion_log_deletes_nothing(
    test_settings, db_session, monkeypatch, tmp_path
) -> None:

    monkeypatch.setattr(restore_db, "DELETIONS_LOG", tmp_path / "gone" / "deletions.jsonl")
    async with _pool(test_settings) as pool:
        user_id = await _student(pool, "B10000006")
        with pytest.raises(HTTPException) as refused:
            await _deregister(pool, "B10000006")
        left = await pool.fetchval("SELECT count(*) FROM users WHERE id = $1", user_id)

    assert refused.value.status_code == 503
    assert left == 1


async def test_the_log_takes_every_deregistration_it_lacks_from_the_audit_log(
    test_settings, db_session, portal_deletions_log
) -> None:
    """From before the log existed, or committed out of order after a later one."""
    earlier, late, newest = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    insert = (
        "INSERT INTO admin_audit_log (ts, actor, action, target_user_id)"
        " VALUES (now() - $1::interval, 'ops', $2, $3)"
    )
    async with _pool(test_settings) as pool:
        await pool.execute(insert, timedelta(days=40), "user.deregister", earlier)
        await pool.execute(insert, timedelta(days=30), "user.view", uuid.uuid4())
        async with pool.acquire() as conn:
            first = await restore_db.reconcile_deletions(conn)
            again = await restore_db.reconcile_deletions(conn)
            await pool.execute(insert, timedelta(minutes=5), "user.deregister", newest)
            await restore_db.reconcile_deletions(conn)
            # Its transaction started before the newest line's and committed after.
            await pool.execute(insert, timedelta(minutes=20), "user.deregister", late)
            out_of_order = await restore_db.reconcile_deletions(conn)

    assert (first, again, out_of_order) == (1, 0, 1)
    assert [r["user_id"] for r in _logged(portal_deletions_log)] == [
        str(earlier), str(newest), str(late),
    ]


async def test_the_backend_does_not_start_in_production_without_the_deletion_log(
    test_settings, monkeypatch, tmp_path
) -> None:
    from server import main

    # Production also refuses without APNs and FCM, which this suite has not.
    monkeypatch.setattr(main, "build_router", lambda settings: None)

    app = FastAPI()
    app.state.settings = test_settings.model_copy(
        update={
            "env": "production",
            "skip_llm_probe": True,
            "account_deletions_log": tmp_path / "gone" / "deletions.jsonl",
        }
    )

    with pytest.raises(RuntimeError, match="not mounted"):
        async with main.lifespan(app):
            pass


async def test_a_logged_account_that_fails_to_delete_stops_the_start_after_the_others(
    test_settings, db_session, monkeypatch, tmp_path
) -> None:
    from server.auth import deletions
    from server.db import build_engine, build_session_factory

    async with _pool(test_settings) as pool:
        stuck = await _student(pool, "B10000007")
        gone = await _student(pool, "B10000008")
    log = tmp_path / "deletions.jsonl"
    log.write_text("".join(json.dumps({"user_id": str(u)}) + "\n" for u in (stuck, gone)))
    lock = deletions.lock_accounts
    timeouts = []

    async def lock_or_fail(session, *user_ids):
        if stuck in user_ids:
            raise RuntimeError("canceling statement due to lock timeout")
        timeouts.append((await session.execute(text("SHOW statement_timeout"))).scalar())
        await lock(session, *user_ids)

    monkeypatch.setattr(deletions, "lock_accounts", lock_or_fail)
    engine = build_engine(test_settings)
    try:
        with pytest.raises(RuntimeError, match="1 logged account deletions failed"):
            await deletions.replay_account_deletions(
                build_session_factory(engine),
                test_settings.model_copy(update={"account_deletions_log": log}),
            )
    finally:
        await engine.dispose()
    async with _pool(test_settings) as pool:
        left = {r["id"] for r in await pool.fetch("SELECT id FROM users")}

    assert stuck in left and gone not in left
    assert timeouts == ["0"]


async def test_a_line_that_names_no_account_is_skipped(tmp_path) -> None:
    from server.auth.deletions import logged_deletions

    log = tmp_path / "deletions.jsonl"
    log.write_text(
        '\n{"user_id": "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1", "at": "2026-11-30T00:00:00+00:00"}\n'
        '{"at": "edited by hand"}\n'
        '\n{"user_id": "0b'
    )

    assert {str(u) for u in logged_deletions(log)} == {"6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1"}


def _backup_routes(monkeypatch):
    """portal/app/routes/backup.py, imported without python-multipart, which
    only its upload route needs; these tests parse no form."""
    stub = types.ModuleType("python_multipart")
    stub.__version__ = "0.0.20"
    monkeypatch.setitem(sys.modules, "python_multipart", stub)
    from portal.app.routes import backup

    return backup


_REVISION = "d07bc39dde6c"


async def _dump(pool, user_id) -> tuple[dict, list]:
    """What a dump taken now holds: `user_id`'s rows, and the tables."""
    async with pool.acquire() as conn:
        rows = {t: await _rows(conn, t, user_id) for t in ("users", "external_accounts")}
        return rows, sorted(await restore_db.live_objects(conn))


async def _staged_restore(
    backup, monkeypatch, tmp_path, test_settings, pool, dump, *, wipe_audit=False
):
    """The restore's request and the slot `dump` is staged in. Without
    pg_dump and pg_restore here, the tools are faked: a restore puts back the
    dumped rows (and with `wipe_audit` empties the audit log, which the dump
    predates), and an export writes the ids of the students the database
    then holds."""
    dumped, objects = dump

    async def pg_dump(database_url, path):
        students = await pool.fetch("SELECT id FROM users")
        path.write_text(json.dumps(sorted(str(r["id"]) for r in students)))

    async def pg_restore(database_url, dump):
        async with pool.acquire() as conn:
            if wipe_audit:
                await conn.execute("DELETE FROM admin_audit_log")
            for table, rows in dumped.items():
                await _put_back(conn, table, rows)

    async def read_dump(database_url, dump, *args):
        return "".join(f"1; 1259 1 {kind} public {name} x\n" for kind, name in objects)

    async def dump_revision(database_url, dump):
        return _REVISION

    async def no_writers(conn):
        return []

    monkeypatch.setattr(backup, "_pg_dump", pg_dump)
    monkeypatch.setattr(backup, "_pg_restore", pg_restore)
    monkeypatch.setattr(backup, "_read_dump", read_dump)
    monkeypatch.setattr(backup, "_dump_revision", dump_revision)
    monkeypatch.setattr(backup, "writers", no_writers)
    monkeypatch.setattr(backup, "PRE_RESTORE_DIR", tmp_path / "pre-restore")
    monkeypatch.setattr(
        restore_db, "MIGRATIONS_DIR", REPO_ROOT / "server" / "migrations" / "versions"
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=test_settings, pool=pool)),
        state=SimpleNamespace(actor="ops@example.com"),
        url=SimpleNamespace(path="/api/backup/restore"),
    )
    slot = backup._new_slot()
    (slot / "postgres.dump").write_bytes(b"taken before the deregister")
    manifest = backup._manifest(test_settings.env, _REVISION, "20261101T000000Z")
    await backup._finish_stage(request, slot, "x.tar.gz", manifest)
    return request, slot


async def _accounts(pool, user_id) -> int:
    return await pool.fetchval(
        "SELECT count(*) FROM external_accounts WHERE user_id = $1", user_id
    ) + await pool.fetchval("SELECT count(*) FROM users WHERE id = $1", user_id)


async def test_a_portal_restore_and_its_rollback_delete_the_logged_accounts_before_returning(
    test_settings, db_session, monkeypatch, tmp_path, portal_deletions_log
) -> None:
    """A dump taken before a Deregister, restored through the portal and then
    exported, with no backend start."""

    backup = _backup_routes(monkeypatch)
    async with _pool(test_settings) as pool:
        user_id = await _student(pool, "B10000009")
        dump = await _dump(pool, user_id)
        await _deregister(pool, "B10000009")
        request, slot = await _staged_restore(
            backup, monkeypatch, tmp_path, test_settings, pool, dump
        )

        restored = await backup.restore(
            backup.RestoreRequest(id=slot.name, reason="Undo a bad deploy"), request
        )
        after_restore = await _accounts(pool, user_id)
        export = await backup.export_bundle(request)
        with tarfile.open(export.path, mode="r:gz") as tar:
            (member,) = [m for m in tar.getmembers() if m.name.endswith("postgres.dump")]
            exported = json.loads(tar.extractfile(member).read())
        shutil.rmtree(Path(export.path).parent, ignore_errors=True)

        kept = json.loads(restored.body)["pre_restore_dump"]
        staged = await backup.stage_rollback(backup.RollbackRequest(dump=kept), request)
        await backup.restore(
            backup.RestoreRequest(id=json.loads(staged.body)["id"], reason="Undo the restore"),
            request,
        )
        after_rollback = await _accounts(pool, user_id)

    assert (after_restore, after_rollback) == (0, 0)
    assert str(user_id) not in exported
    journal = backup._restores()
    assert [e["event"] for e in journal] == ["restored", "restored"]
    assert [e["removed_accounts"] for e in journal] == [[str(user_id)], [str(user_id)]]


async def test_a_restore_keeps_the_rollout_flags_as_they_were_before_it(
    test_settings, db_session, monkeypatch, tmp_path, portal_deletions_log
) -> None:
    """The dump predates one flag's switch-off and another's first change, and
    holds a third this database never set."""

    backup = _backup_routes(monkeypatch)
    off = '{"enabled": false, "percent": 100}'
    part = '{"enabled": true, "percent": 20}'
    async with _pool(test_settings) as pool:
        insert = "INSERT INTO system_settings (key, value) VALUES ($1, $2::jsonb)"
        await pool.execute(insert, "feature_flag.moodle_prefetch", off)
        await pool.execute(insert, "feature_flag.moodle_reports", part)
        dump = await _dump(pool, await _student(pool, "B10000011"))
        request, slot = await _staged_restore(
            backup, monkeypatch, tmp_path, test_settings, pool, dump
        )

        async def pg_restore(database_url, dump):
            await pool.execute("DELETE FROM system_settings")
            await pool.execute(
                insert, "feature_flag.moodle_prefetch", '{"enabled": true, "percent": 100}'
            )
            await pool.execute(insert, "feature_flag.moodle_usage", part)
            await pool.execute(insert, "feeds_require_session", '{"on": true}')

        monkeypatch.setattr(backup, "_pg_restore", pg_restore)
        await backup.restore(
            backup.RestoreRequest(id=slot.name, reason="Undo a bad deploy"), request
        )
        kept = await pool.fetch("SELECT key, value FROM system_settings ORDER BY key")

    assert {r["key"]: json.loads(r["value"]) for r in kept} == {
        "feature_flag.moodle_prefetch": json.loads(off),
        "feature_flag.moodle_reports": json.loads(part),
        "feature_flag.moodle_usage": json.loads(part),
        "feeds_require_session": {"on": True},
    }


async def test_rolling_back_a_failed_restore_brings_back_the_flags_of_before_it(
    test_settings, db_session, monkeypatch, tmp_path, portal_deletions_log
) -> None:
    """The failed restore left the flags of its dump, from before the switch-off."""

    backup = _backup_routes(monkeypatch)
    key, on, off = "feature_flag.moodle_prefetch", '{"enabled": true, "percent": 100}', '{"enabled": false, "percent": 100}'
    dumps = iter([on, off])
    async with _pool(test_settings) as pool:
        await pool.execute("INSERT INTO system_settings (key, value) VALUES ($1, $2::jsonb)", key, off)
        dump = await _dump(pool, await _student(pool, "B10000012"))
        request, slot = await _staged_restore(
            backup, monkeypatch, tmp_path, test_settings, pool, dump
        )

        async def pg_restore(database_url, dump):
            await pool.execute("UPDATE system_settings SET value = $1::jsonb", next(dumps))

        async def audit_fails(conn, request, action, **detail):
            raise RuntimeError("admin_audit_log is locked")

        monkeypatch.setattr(backup, "_pg_restore", pg_restore)
        with monkeypatch.context() as failing:
            failing.setattr(backup, "audit", audit_fails)
            with pytest.raises(HTTPException):
                await backup.restore(
                    backup.RestoreRequest(id=slot.name, reason="Undo a bad deploy"), request
                )
        failed = await pool.fetchval("SELECT value FROM system_settings WHERE key = $1", key)
        kept = backup._restores()[0]["pre_restore_dump"]
        staged = await backup.stage_rollback(backup.RollbackRequest(dump=kept), request)
        await backup.restore(
            backup.RestoreRequest(id=json.loads(staged.body)["id"], reason="Undo the restore"),
            request,
        )
        rolled_back = await pool.fetchval("SELECT value FROM system_settings WHERE key = $1", key)

    assert (json.loads(failed)["enabled"], json.loads(rolled_back)["enabled"]) == (True, False)


async def test_a_restore_whose_audit_row_fails_commits_none_of_its_follow_up(
    test_settings, db_session, monkeypatch, tmp_path, portal_deletions_log
) -> None:
    """The carried audit rows, the deletion replay and the restore's own audit
    row share one transaction: when the last fails, the others roll back."""

    backup = _backup_routes(monkeypatch)
    async with _pool(test_settings) as pool:
        user_id = await _student(pool, "B10000010")
        dump = await _dump(pool, user_id)
        await _deregister(pool, "B10000010")
        request, slot = await _staged_restore(
            backup, monkeypatch, tmp_path, test_settings, pool, dump, wipe_audit=True
        )

        async def audit_fails(conn, request, action, **detail):
            raise RuntimeError("admin_audit_log is locked")

        monkeypatch.setattr(backup, "audit", audit_fails)
        with pytest.raises(HTTPException) as failed:
            await backup.restore(
                backup.RestoreRequest(id=slot.name, reason="Undo a bad deploy"), request
            )
        audit_rows = await pool.fetchval("SELECT count(*) FROM admin_audit_log")
        left = await _accounts(pool, user_id)

    assert failed.value.status_code == 500
    assert "not reapplied" in failed.value.detail
    assert (audit_rows, left) == (0, 2)
    assert backup._restores()[0]["database_changed"] is True
