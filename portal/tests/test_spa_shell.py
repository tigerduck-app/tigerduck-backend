"""The SPA shell is revalidated on every load, so a tab opened after a
deploy never asks for page chunks the deploy removed."""
from __future__ import annotations

import httpx
import pytest

import app.main
from app.main import app as portal

pytestmark = pytest.mark.anyio


async def test_the_shell_is_revalidated_on_every_load(tmp_path, monkeypatch) -> None:
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    monkeypatch.setattr(app.main, "_WEB_DIST", tmp_path)
    transport = httpx.ASGITransport(app=portal)
    async with httpx.AsyncClient(transport=transport, base_url="http://portal") as c:
        r = await c.get("/students")

    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
