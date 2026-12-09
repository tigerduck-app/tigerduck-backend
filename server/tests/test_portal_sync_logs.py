"""The portal's live sync log of one student (`/api/moodle/sync-logs`)."""

from __future__ import annotations

import pytest

from server.auth.models import User
from server.syncjobs.models import SyncLogEntry
from server.tests.test_portal_student_id_input import _request, pool  # noqa: F401

from portal.app.routes.moodle.logs import sync_logs

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_the_first_poll_shows_the_newest_entries_and_later_ones_follow_on(pool, db_session) -> None:
    user = User(student_id="B99900001")
    db_session.add(user)
    await db_session.flush()
    db_session.add_all(SyncLogEntry(user_id=user.id, source="s", message=str(n)) for n in range(5))
    await db_session.commit()

    async def poll(after_id: int) -> tuple[list[str], int]:
        answer = await sync_logs(_request(), student_id="b99900001", after_id=after_id, limit=2, pool=pool)
        return [entry["message"] for entry in answer["entries"]], answer["latest_id"]

    newest, latest = await poll(0)
    assert newest == ["3", "4"]
    assert await poll(latest) == ([], latest)

    db_session.add_all(SyncLogEntry(user_id=user.id, source="s", message=str(n)) for n in range(5, 8))
    await db_session.commit()
    following, seen = await poll(latest)
    assert following == ["5", "6"]
    assert (await poll(seen))[0] == ["7"]
