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
from server.bulletins.models import Bulletin, BulletinDispatch, BulletinProcessingState  # noqa: E402
from server.models import CustomPushSend, DeviceRegistration  # noqa: E402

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
        ("nobody", False, None, None),
        ("sending", False, None, None),
        ("queued", True, None, None),
        ("done", False, 4, 1),
    ]


async def test_a_record_push_counts_the_apps_with_no_account(pool, db_session) -> None:
    user = User(student_id="b1")
    bulletin = Bulletin(source="custom_push", external_id="custom-record", source_url="", title="t",
                        canonical_org="server", processing_state=BulletinProcessingState.processed.value)
    apps = [
        DeviceRegistration(device_id=f"app-{n}", user_id=f"anon-app-{n}", platform="android",
                           pts_token_hex=f"fcm-{n}", bundle_id="", attrs_type="", apns_env="")
        for n in range(3)
    ]
    db_session.add_all([user, bulletin, *apps])
    await db_session.flush()
    db_session.add_all([
        *_send(user, "record", 2, ("sent", None)),
        *(BulletinDispatch(bulletin_id=bulletin.id, device_id=f"app-{n}", status=status)
          for n, status in enumerate(("sent", "failed", "pending"))),
        # Only apps with no account, before the dispatcher takes the bulletin up.
        *_send(user, "apps-only", 1),
        Bulletin(source="custom_push", external_id="custom-apps-only", source_url="", title="t",
                 canonical_org="server", processing_state=BulletinProcessingState.processed.value),
    ])
    await db_session.commit()

    def outcomes(sends: list) -> list:
        return [(s["id"], s["is_queueing"], s["accepted"], s["failed"]) for s in sends]

    assert outcomes(json.loads((await recent(pool=pool, limit=30)).body)) == [
        ("apps-only", False, None, None),
        ("record", True, None, None),
    ]
    await pool.execute("UPDATE bulletin_dispatches SET status = 'sent' WHERE status = 'pending'")
    assert outcomes(json.loads((await recent(pool=pool, limit=30)).body))[1] == ("record", False, 3, 1)


async def test_recent_sends_read_their_jobs_by_index(db_session) -> None:
    # The page asks every 2 seconds while a send queues, and push_jobs keeps
    # a year of every channel's jobs.
    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    plan = (await db_session.execute(text("EXPLAIN " + _RECENT_SQL.replace("$1", "30")))).scalars().all()
    # An index condition on the send's request id, not a full read of the index.
    scan = next(n for n, line in enumerate(plan) if "idx_push_jobs_custom_request" in line)
    assert "split_part" in plan[scan + 1] and "request_id" in plan[scan + 1]
