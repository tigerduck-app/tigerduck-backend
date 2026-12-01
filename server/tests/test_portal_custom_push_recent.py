"""The portal's recent custom pushes (`portal/app/routes/custom_push.py`):
each send's jobs counted by outcome once none is left to run. In the server
suite for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import _asyncpg_dsn  # noqa: E402
from portal.app.routes.custom_push import _RECENT_SQL, recent  # noqa: E402
from server.auth.models import PushJob, User  # noqa: E402
from server.models import CustomPushSend  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime.now(UTC)


@pytest_asyncio.fixture(loop_scope="session")
async def pool(test_settings, db_session):
    p = await asyncpg.create_pool(_asyncpg_dsn(test_settings.database_url), min_size=1, max_size=2)
    yield p
    await p.close()


def _send(user: User, request_id: str, age: int, *jobs: tuple[str, str | None]) -> list:
    """A send `age` minutes old and its jobs, each a (status, last_error)."""
    return [
        CustomPushSend(request_id=request_id, title=request_id, kind="popup", target_classes="iphone",
                       total=len(jobs), created_at=NOW - timedelta(minutes=age)),
        *(
            PushJob(user_id=user.id, dedupe_key=f"custom:{request_id}:{n}", channel="custom",
                    scenario="custom", fire_at=NOW, payload={}, status=status, last_error=error)
            for n, (status, error) in enumerate(jobs)
        ),
    ]


async def test_a_send_counts_its_jobs_once_none_is_left_to_run(pool, db_session) -> None:
    user = User(student_id="b1")
    db_session.add(user)
    await db_session.flush()
    db_session.add_all([
        *_send(user, "done", 4,
               ("sent", None), ("sent", None), ("partial_failed", None),
               ("failed", "all_deliveries_failed"), ("failed", "all_tokens_skipped"),
               ("cancelled", None)),
        # A finished job that let go of its dedupe key still counts.
        PushJob(user_id=user.id, dedupe_key="custom:done:9:finished:1", channel="custom",
                scenario="custom", fire_at=NOW, payload={}, status="sent"),
        *_send(user, "queued", 3, ("pending", None), ("sent", None)),
        *_send(user, "sending", 2, ("processing", None), ("sent", None)),
        *_send(user, "nobody", 1),
    ])
    await db_session.commit()

    sends = json.loads((await recent(pool=pool, limit=30)).body)
    assert [(s["id"], s["is_queueing"], s["accepted"], s["failed"]) for s in sends] == [
        ("nobody", False, 0, 0),
        ("sending", False, None, None),
        ("queued", True, None, None),
        ("done", False, 4, 1),
    ]


async def test_recent_sends_read_their_jobs_by_index(db_session) -> None:
    # The page asks every 2 seconds while a send queues, and push_jobs keeps
    # a year of every channel's jobs.
    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    plan = (await db_session.execute(text("EXPLAIN " + _RECENT_SQL.replace("$1", "30")))).scalars().all()
    assert "idx_push_jobs_custom_request" in "\n".join(plan)
