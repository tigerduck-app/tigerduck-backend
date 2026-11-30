"""What a portal restore relies on, against the real schema.

The portal's own tests run without a database; its restore SQL
(`portal/app/restore.py`) is checked here, beside the backend startup
that finishes a restore's cleanup.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import pytest
from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from portal.app import db as portal_db  # noqa: E402
from portal.app import restore as restore_db  # noqa: E402
from portal.app.status import live_revision  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_the_retention_purges_run_at_startup_before_the_scheduler(
    test_settings, db_session, monkeypatch
) -> None:
    """A restored dump brings back rows the nightly purges had removed."""
    from server import main

    await db_session.execute(
        text(
            "INSERT INTO admin_audit_log (ts, actor, action)"
            " VALUES (now() - interval '400 days', 'ops', 'user.view')"
        )
    )
    await db_session.commit()
    app = main.create_app(test_settings.model_copy(update={"skip_llm_probe": True}))
    purge = main.run_retention_purges
    scheduler_at_purge = []

    async def recorded(*args):
        scheduler_at_purge.append(getattr(app.state, "scheduler", None))
        await purge(*args)

    monkeypatch.setattr(main, "run_retention_purges", recorded)

    async with main.lifespan(app):
        remaining = await db_session.scalar(text("SELECT count(*) FROM admin_audit_log"))

    assert remaining == 0
    assert scheduler_at_purge == [None]


def _sessions(blockers: list[str]) -> int:
    prefix = "Other database sessions: "
    return next((int(b.removeprefix(prefix)) for b in blockers if b.startswith(prefix)), 0)


async def test_a_restore_counts_every_other_session_but_the_portals(
    test_settings, db_session, monkeypatch
) -> None:
    async def no_containers():
        return []

    monkeypatch.setattr(restore_db, "docker_containers", no_containers)
    portal = SimpleNamespace(state=SimpleNamespace(settings=test_settings))
    await portal_db.open_pool(portal)
    dsn = portal_db._asyncpg_dsn(test_settings.database_url)
    try:
        async with portal.state.pool.acquire() as conn:
            # The suite's own sessions on this database.
            base = _sessions(await restore_db.writers(conn))
            other_portal = await asyncpg.connect(
                dsn, server_settings={"application_name": portal_db.APP_NAME}
            )
            writer = await asyncpg.connect(dsn)
            try:
                during = _sessions(await restore_db.writers(conn))
            finally:
                await writer.close()
                await other_portal.close()
            after = _sessions(await restore_db.writers(conn))
    finally:
        await portal.state.pool.close()

    assert (during, after) == (base + 1, base)


async def test_reapply_puts_back_the_lost_audit_rows_and_deletes_their_accounts(
    test_settings, db_session
) -> None:
    conn = await asyncpg.connect(portal_db._asyncpg_dsn(test_settings.database_url))
    try:
        kept = await conn.fetchval(
            "INSERT INTO users (student_id) VALUES ('B10000001') RETURNING id"
        )
        deregistered = await conn.fetchval(
            "INSERT INTO users (student_id) VALUES ('B10000002') RETURNING id"
        )
        await conn.execute(
            "INSERT INTO admin_audit_log (ts, actor, action)"
            " VALUES (now() - interval '2 hours', 'ops', 'backup.export')"
        )
        exported_at = datetime.now(UTC) - timedelta(hours=1)
        await conn.execute(
            "INSERT INTO admin_audit_log (ts, actor, action, target_user_id, detail)"
            " VALUES (now() - interval '30 minutes', 'ops', 'user.deregister', $1,"
            " '{\"devices\": 0}')",
            deregistered,
        )
        await conn.execute(
            "INSERT INTO admin_audit_log (ts, actor, action, target_user_id)"
            " VALUES (now() - interval '10 minutes', 'ops', 'user.view', $1)",
            kept,
        )
        carried = await restore_db.audit_since(conn, exported_at)
        # Restoring the export: its audit log, and the account it still holds.
        await conn.execute("DELETE FROM admin_audit_log WHERE ts > $1", exported_at)

        async with conn.transaction():
            first = await restore_db.reapply(conn, carried)
        again = await restore_db.reapply(conn, carried)

        users = {r["id"] for r in await conn.fetch("SELECT id FROM users")}
        rows = await conn.fetch("SELECT action, detail FROM admin_audit_log ORDER BY ts")
        revision = await live_revision(conn)
    finally:
        await conn.close()

    assert (first, again) == (([deregistered], 2), ([], 0))
    assert users == {kept}
    assert [r["action"] for r in rows] == ["backup.export", "user.deregister", "user.view"]
    assert json.loads(rows[1]["detail"]) == {"devices": 0}
    # The suite builds its schema without Alembic.
    assert revision is None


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


async def test_live_tables_are_alembics(test_settings, db_session) -> None:
    conn = await asyncpg.connect(portal_db._asyncpg_dsn(test_settings.database_url))
    try:
        tables = await restore_db.live_tables(conn)
    finally:
        await conn.close()

    assert {"users", "admin_audit_log", "external_accounts"} <= tables
