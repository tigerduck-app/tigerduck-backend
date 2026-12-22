"""What the portal shows an operator about a student's pen pals: the list
through the backend's admin listener, with the view audited. In the server
suite for the reason test_portal_sync_job_retry.py gives."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from portal.app.routes import student as routes  # noqa: E402
from server.tests.test_portal_app_versions import pool  # noqa: E402, F401
from server.tests.test_portal_course_announcements import _request  # noqa: E402
from server.tests.test_portal_student import _student, _views  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_the_list_is_the_backends_and_its_view_is_audited(pool, db_session, monkeypatch):
    user, _ = await _student(db_session)
    asked = []

    async def forward(request, method, path, json=None, timeout=30):
        asked.append((method, path))
        return JSONResponse({"pen_pals": []})

    monkeypatch.setattr(routes, "forward_to_backend", forward)

    listed = await routes.pen_pals(user.id, _request(), pool=pool)

    assert json.loads(listed.body) == {"pen_pals": []}
    assert asked == [("GET", f"/admin/students/{user.id}/pen-pals")]
    assert await _views(pool) == [routes.VIEW]


async def test_the_list_of_an_unknown_student_asks_the_backend_nothing(pool, db_session, monkeypatch):
    async def forward(*_args, **_kwargs):
        raise AssertionError("the backend was asked")

    monkeypatch.setattr(routes, "forward_to_backend", forward)

    with pytest.raises(HTTPException) as refused:
        await routes.pen_pals(uuid.uuid4(), _request(), pool=pool)

    assert refused.value.status_code == 404
