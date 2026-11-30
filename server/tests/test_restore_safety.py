"""What a portal restore relies on, against the real schema.

The portal's own tests run without a database; its restore SQL is checked
here, beside the backend startup that finishes a restore's cleanup.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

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
