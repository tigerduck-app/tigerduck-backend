"""The portal's Bulletins page (`portal/app/routes/announcement.py`). In the
server suite for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.db import _asyncpg_dsn  # noqa: E402
from portal.app.routes.announcement import _ORG_IDS, _CreateSubmission, create_bulletin  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(loop_scope="session")
async def pool(test_settings, db_session):
    p = await asyncpg.create_pool(
        _asyncpg_dsn(test_settings.database_url), min_size=1, max_size=2
    )
    yield p
    await p.close()


async def test_a_broadcast_sent_again_after_a_lost_answer_goes_out_once(pool):
    request = SimpleNamespace(
        state=SimpleNamespace(actor="ops@example.com"), url=SimpleNamespace(path="/api/x")
    )
    first = _CreateSubmission(title="停水通知", canonical_org=min(_ORG_IDS), request_id=uuid4())

    responses = [await create_bulletin(first, request, pool=pool) for _ in range(2)]
    await create_bulletin(first.model_copy(update={"request_id": uuid4()}), request, pool=pool)

    with pytest.raises(HTTPException) as changed:
        await create_bulletin(first.model_copy(update={"summary": "改期"}), request, pool=pool)

    assert responses[0].body == responses[1].body
    assert changed.value.status_code == 409
    assert await pool.fetchval("SELECT count(*) FROM bulletins") == 2
    assert await pool.fetchval("SELECT count(*) FROM admin_audit_log") == 2
