"""However a pen pal pairing ends, both students' documents lose it, and a
restore from a backup can end it again."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select, text, update

from portal.app import restore
from portal.app.routes.deregister import _delete_account
from server.auth.models import User
from server.auth.deletions import logged_deletions
from server.pen_pals.endings import LINE_KEY
from server.pen_pals.models import PenPalEnding, PenPalPairing
from server.tests.test_pen_pal_codes import db, pair, three
from server.tests.test_pen_pal_pairings import PEN_PALS, document, listed, stored, write
from server.tests.test_restore_safety import _backend, _pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

NONE = dict.fromkeys(
    ("live_class_table", "latest_class_table", "past_class_tables", "clubs", "assignments"), False
)


def ids(*students: dict) -> list[uuid.UUID]:
    return sorted(uuid.UUID(s["x-user"]) for s in students)


async def taken_out_of_the_database(client, pairing: str) -> None:
    """Leaves the pairing the way a backup from before it was made does: its
    row is gone, with no ending queued or cleaned up after."""
    async with db(client) as session:
        await session.execute(text("ALTER TABLE pen_pal_pairings DISABLE TRIGGER trg_pen_pal_pairing_ended"))
        await session.execute(delete(PenPalPairing).where(PenPalPairing.id == uuid.UUID(pairing)))
        await session.execute(text("ALTER TABLE pen_pal_pairings ENABLE TRIGGER trg_pen_pal_pairing_ended"))
        await session.commit()


async def put_back(client, one: dict, other: dict, pairing: str) -> None:
    """Puts an ended pairing back under its id, as restoring a backup from
    before the ending does."""
    low, high = ids(one, other)
    async with db(client) as session:
        session.add(PenPalPairing(id=uuid.UUID(pairing), low_user_id=low, high_user_id=high))
        await session.commit()


def logged(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


async def test_deleting_an_account_takes_its_pairings_out_of_the_other_students_document(client) -> None:
    a, b, c = await three(client)
    gone, kept = await pair(client, a, b), await pair(client, a, c)
    await write(client, a, document(gone, kept))

    async with db(client) as session:
        await session.execute(delete(User).where(User.id == uuid.UUID(b["x-user"])))
        await session.commit()

    mine = await stored(client, a)
    assert (mine["document"], mine["revision"]) == (document(kept), 2)
    changes = (await client.get("/v4/sync", headers=a, params={"since_revision": 0})).json()["changes"]
    assert [c["entity_id"] for c in changes if c["entity_type"] == "settings_document"] == ["pen_pals"] * 2
    assert [p["id"] for p in await listed(client, a)] == [kept]


@pytest.mark.parametrize("shape", [{"pen_pals": [1], "order": {"ids": "x"}}, {"order": []}, {}])
async def test_an_ending_leaves_a_document_of_another_shape_as_it_is(client, shape) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)
    await write(client, a, shape)

    ended = await client.delete(f"{PEN_PALS}/{pairing}", headers=b)

    mine = await stored(client, a)
    assert ended.status_code == 204
    assert (mine["document"], mine["revision"]) == (shape, 1)


async def test_two_pen_pals_deleted_at_once_leave_the_third_students_document_clean(client) -> None:
    a, b, c = await three(client)
    first, second = await pair(client, a, b), await pair(client, a, c)
    await pair(client, b, c)
    await write(client, a, document(first, second))

    async with db(client) as session:
        await session.execute(delete(User).where(User.id.in_(ids(b, c))))
        await session.commit()

    assert (await stored(client, a))["document"] == document()
    assert await listed(client, a) == []


async def test_an_ending_queues_one_line_naming_the_pairing(client) -> None:
    a, b, _ = await three(client)
    pairing = await pair(client, a, b)

    await client.delete(f"{PEN_PALS}/{pairing}", headers=b)
    await client.delete(f"{PEN_PALS}/{pairing}", headers=a)

    async with db(client) as session:
        queued = (await session.scalars(select(PenPalEnding.pairing_id))).all()
    assert queued == [uuid.UUID(pairing)]


async def test_the_backend_ends_the_logged_pairings_again_as_it_starts(
    client, test_settings, monkeypatch, tmp_path
) -> None:
    a, b, c = await three(client)
    ended = await pair(client, a, b)
    await client.delete(f"{PEN_PALS}/{ended}", headers=a)
    # The two paired again after the ending: an id of its own, which stays.
    anew, other = await pair(client, a, b), await pair(client, a, c)
    await put_back(client, b, c, ended_elsewhere := str(uuid.uuid4()))
    await write(client, b, document(anew, ended_elsewhere))
    log = tmp_path / "deletions.jsonl"
    account = uuid.uuid4()
    lines = [
        {LINE_KEY: ended, "at": datetime.now(UTC).isoformat()},
        {LINE_KEY: ended_elsewhere.upper()},
        {LINE_KEY: 123},
        {"user_id": str(account)},
    ]
    log.write_text("{\n" + "".join(json.dumps(line) + "\n" for line in lines))

    async with _backend(test_settings, monkeypatch, log):
        pass

    assert {p["id"] for p in await listed(client, a)} == {anew, other}
    assert [p["id"] for p in await listed(client, b)] == [anew]
    assert (await stored(client, b))["document"] == document(anew)
    assert logged_deletions(log) == {account}


async def test_the_portal_copies_queued_endings_to_the_deletion_log_once_and_keeps_them_a_week(
    client, test_settings, portal_deletions_log
) -> None:
    a, b, c = await three(client)
    pairing, older = await pair(client, a, b), await pair(client, a, c)
    await client.delete(f"{PEN_PALS}/{older}", headers=a)
    async with db(client) as session:
        await session.execute(update(PenPalEnding).values(ended_at=datetime.now(UTC) - timedelta(days=8)))
        await session.commit()
    await client.delete(f"{PEN_PALS}/{pairing}", headers=a)

    async with _pool(test_settings) as pool, pool.acquire() as conn:
        first = await restore.reconcile_endings(conn)
        again = await restore.reconcile_endings(conn)
        # A log put back from an older copy gets its newer lines again.
        portal_deletions_log.write_text("")
        after_a_put_back = await restore.reconcile_endings(conn)
        queued = await conn.fetch("SELECT pairing_id FROM pen_pal_endings")

    (line,) = logged(portal_deletions_log)
    assert (first, again, after_a_put_back) == (2, 0, 1)
    assert [str(row["pairing_id"]) for row in queued] == [pairing]
    assert (set(line), line[LINE_KEY]) == ({LINE_KEY, "at"}, pairing)
    assert datetime.fromisoformat(line["at"]) > datetime.now(UTC) - timedelta(minutes=1)
    assert portal_deletions_log.stat().st_mode & 0o777 == 0o644
    assert restore._logged() == (set(), None)


async def test_an_old_ending_queued_while_the_portal_copies_is_kept_for_the_next_round(
    client, test_settings, portal_deletions_log
) -> None:
    a, b, _ = await three(client)
    await client.delete(f"{PEN_PALS}/{await pair(client, a, b)}", headers=a)
    late = uuid.uuid4()

    class CommittedBetweenTheReadAndThePrune:
        def __init__(self, conn, other) -> None:
            self.fetch, self._execute, self._other = conn.fetch, conn.execute, other

        async def execute(self, *args):
            await self._other.execute(
                "INSERT INTO pen_pal_endings (pairing_id, ended_at) VALUES ($1, now() - interval '8 days')", late
            )
            return await self._execute(*args)

    async with _pool(test_settings) as pool, pool.acquire() as conn, pool.acquire() as other:
        first = await restore.reconcile_endings(CommittedBetweenTheReadAndThePrune(conn, other))
        second = await restore.reconcile_endings(conn)

    assert (first, second) == (1, 1)
    assert str(late) in {line[LINE_KEY] for line in logged(portal_deletions_log)}


async def test_a_restore_ends_the_logged_pairings_and_turns_every_switch_off(
    client, test_settings, portal_deletions_log
) -> None:
    a, b, c = await three(client)
    ended = await pair(client, a, b)
    await client.delete(f"{PEN_PALS}/{ended}", headers=a)
    async with _pool(test_settings) as pool, pool.acquire() as conn:
        await restore.reconcile_endings(conn)
    # The backup: from before the ending, and before the two paired again.
    anew, kept = await pair(client, a, b), await pair(client, a, c)
    await taken_out_of_the_database(client, anew)
    await put_back(client, a, b, ended)
    async with db(client) as session:
        await session.execute(update(PenPalPairing).values(low_allows_clubs=True, high_allows_assignments=True))
        await session.commit()
    await write(client, a, document(ended, kept))

    async with _pool(test_settings) as pool, pool.acquire() as conn, conn.transaction():
        replayed = [await restore.replay_endings(conn), await restore.replay_endings(conn)]

    (left,) = await listed(client, a)
    assert replayed == [1, 0]
    assert (left["id"], left["i_allow"], left["allows_me"]) == (kept, NONE, NONE)
    assert (await stored(client, a))["document"] == document(kept)


async def test_a_restore_keeps_todays_blocks_and_suspensions_and_no_request(client, test_settings) -> None:
    a, b, c = await three(client)
    await pair(client, a, b)
    kept = await pair(client, a, c)
    asked = {"student_id": "B11234567"}
    await client.post(f"{PEN_PALS}/requests", headers=b, json={"student_id": "B99999999"})
    await client.get(f"{PEN_PALS}/link", headers=a)
    async with _pool(test_settings) as pool, pool.acquire() as conn:
        # Now: B is blocked, C suspended. The dump: from before both, with a block since removed.
        await conn.execute("INSERT INTO pen_pal_blocks (blocker, blocked, blocked_name) VALUES ('B11234568', 'B11234567', '王小明')")
        await conn.execute("INSERT INTO pen_pal_suspensions (student_id, by, reason) VALUES ('B11234569', 'op', 'x')")
        number = await conn.fetchval("SELECT id FROM pen_pal_suspensions")
        # One purged since took the last id.
        await conn.execute("INSERT INTO pen_pal_suspensions (student_id, by, reason) VALUES ('B1', 'op', 'x')")
        await conn.execute("DELETE FROM pen_pal_suspensions WHERE student_id = 'B1'")
        now = await restore.live_moderation(conn)
        await conn.execute("DELETE FROM pen_pal_suspensions")
        await conn.execute("ALTER SEQUENCE pen_pal_suspensions_id_seq RESTART")
        await conn.execute("UPDATE pen_pal_blocks SET blocker = 'B11234569', blocked = 'B11234567'")

        async with conn.transaction():
            await restore.keep_moderation(conn, now)

        assert await conn.fetchval("SELECT blocked_name FROM pen_pal_blocks") == "王小明"
        kept_row = await conn.fetchrow("SELECT id, student_id FROM pen_pal_suspensions")
        assert tuple(kept_row) == (number, "B11234569")
        assert await conn.fetchval("SELECT nextval('pen_pal_suspensions_id_seq')") == number + 2
        for table in ("links", "sent", "received", "codes"):
            assert await conn.fetchval(f"SELECT count(*) FROM pen_pal_{table}") == 0
        # Every account may be gone, and the blocks with them, while the
        # suspensions stand: the dump's blocks stay then.
        clearing = conn.transaction()
        await clearing.start()
        await conn.execute("DELETE FROM users")
        await conn.execute("DELETE FROM pen_pal_blocks")
        left = await restore.live_moderation(conn)
        assert list(left) == ["pen_pal_suspensions"]
        assert [row[1] for row in left["pen_pal_suspensions"][0]] == ["B11234569"]
        # A new host has neither.
        await conn.execute("DELETE FROM pen_pal_suspensions")
        assert await restore.live_moderation(conn) == {}
        await clearing.rollback()
        # A dump from before the requests: their tables and the lock are gone,
        # and the kept tables were left in place.
        older = conn.transaction()
        await older.start()
        await conn.execute("DROP TABLE pen_pal_links, pen_pal_sent, pen_pal_received")
        await conn.execute("DROP FUNCTION pen_pal_lock(text[])")
        await conn.execute("DROP TRIGGER trg_pen_pal_account_deleted ON users")
        await restore.keep_moderation(conn, now)
        assert await conn.fetchval("SELECT count(*) FROM pen_pal_blocks") == 1
        assert await _delete_account(conn, uuid.UUID(c["x-user"])) is not None
        await older.rollback()

    assert [p["id"] for p in await listed(client, a)] == [kept]
    refused = await client.post(f"{PEN_PALS}/requests", headers=b, json=asked)
    assert (refused.status_code, refused.json()["error"]) == (409, "blocked_by_me")


async def test_a_backup_from_before_the_past_class_tables_switch_turns_every_switch_off(
    client, test_settings, portal_deletions_log
) -> None:
    a, b, _ = await three(client)
    await pair(client, a, b)

    async with _pool(test_settings) as pool, pool.acquire() as conn:
        restoring = conn.transaction()
        await restoring.start()
        await conn.execute(
            "ALTER TABLE pen_pal_pairings"
            " DROP COLUMN low_allows_past_class_tables, DROP COLUMN high_allows_past_class_tables"
        )
        await restore.replay_endings(conn)
        left = await conn.fetchrow("SELECT low_allows_live_class_table, high_allows_live_class_table FROM pen_pal_pairings")
        await restoring.rollback()

    assert tuple(left) == (False, False)
