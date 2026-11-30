"""The custom push page asks the backend's admin listener whether a request
went out, by its id, before it holds another audience."""
from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import FastAPI

from app.access import require_access
from app.config import Settings
from app.db import get_pool
from app.routes import custom_push

pytestmark = pytest.mark.anyio

# Taken before the fixture swaps httpx.AsyncClient for the stand-in backend.
RealAsyncClient = httpx.AsyncClient


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"sent": False})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: RealAsyncClient(transport=httpx.MockTransport(answer), **kw),
    )
    return sent


class _NoSends:
    """A pool whose custom_push_sends table is empty."""

    def acquire(self) -> _NoSends:
        return self

    async def __aenter__(self) -> _NoSends:
        return self

    async def __aexit__(self, *_exc) -> None:
        return None

    async def fetch(self, *_args) -> list:
        return []


async def _get(path: str) -> httpx.Response:
    app = FastAPI()
    app.state.settings = Settings.model_construct(env="development", api_shared_secret="s3cret")
    app.middleware("http")(require_access)
    app.include_router(custom_push.router)
    app.dependency_overrides[get_pool] = _NoSends
    transport = httpx.ASGITransport(app=app)
    async with RealAsyncClient(transport=transport, base_url="http://portal") as c:
        return await c.get(path, headers={"Sec-Fetch-Site": "same-origin"})


async def test_a_requests_state_comes_from_the_admin_listener(backend) -> None:
    request_id = uuid.uuid4()

    resp = await _get(f"/api/custom-push/{request_id}")

    assert resp.json() == {"sent": False}
    [sent] = backend
    assert sent.method == "GET"
    assert str(sent.url) == (
        f"http://tigerduck-internal-admin:9001/admin/custom-push/{request_id.hex}"
    )
    assert sent.headers["X-Admin-Actor"] == "dev"


async def test_only_a_request_id_reaches_the_admin_listener(backend) -> None:
    refused = await _get("/api/custom-push/push-tick")
    recent = await _get("/api/custom-push/recent")

    assert refused.status_code == 422
    assert (recent.status_code, recent.json()) == (200, [])
    assert backend == []
