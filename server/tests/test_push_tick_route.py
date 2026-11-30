"""`POST /push-tick`: the portal's "run the pipeline now".

A tick drains every due job, which after a large send outlasts the
portal's 30s wait on this call. The answer has to say what happened —
done, failed, or still sending — without cutting a long tick off.
Served on the admin listener only, never on the API port.
"""

from __future__ import annotations

import asyncio
import socket

import httpx
import pytest
from sqlalchemy import select

from server import main as main_module
from server.admin_audit import AdminAuditLog
from server.push import pipeline as pipeline_module


@pytest.fixture
def worker(client):
    client.app.state.push_worker = object()
    return client.app.state.push_worker


async def test_a_tick_that_finishes_is_reported_done(admin_client, worker, monkeypatch):
    async def tick(_worker):
        return 3

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)

    resp = await admin_client.post("/push-tick")

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "done": True, "processed": 3}


async def test_a_tick_that_fails_is_reported_failed(admin_client, worker, monkeypatch):
    async def tick(_worker):
        raise RuntimeError("database went away")

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)

    resp = await admin_client.post("/push-tick")

    assert resp.status_code == 500
    assert resp.json()["ok"] is False
    assert "database went away" in resp.json()["error"]


async def test_a_long_tick_is_reported_still_sending_and_carries_on(
    admin_client, worker, monkeypatch
):
    finished = asyncio.Event()

    async def tick(_worker):
        await asyncio.sleep(0.3)
        finished.set()
        return 500

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)
    monkeypatch.setattr(main_module, "_PUSH_TICK_WAIT_SECONDS", 0.05)

    resp = await admin_client.post("/push-tick")

    assert resp.json() == {"ok": True, "done": False}
    # Answered, not cancelled: the drain still finishes.
    await asyncio.wait_for(finished.wait(), timeout=2)


async def test_calls_while_a_tick_runs_join_it_rather_than_start_another(
    admin_client, worker, monkeypatch
):
    started = 0
    release = asyncio.Event()

    async def tick(_worker):
        nonlocal started
        started += 1
        await release.wait()
        return 1

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)
    monkeypatch.setattr(main_module, "_PUSH_TICK_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(main_module, "_running_ticks", set())
    monkeypatch.setattr(main_module, "_joinable_tick", None)

    first = await admin_client.post("/push-tick")
    second = await admin_client.post("/push-tick")
    assert first.json() == second.json() == {"ok": True, "done": False}
    assert started == 1

    (running,) = main_module._running_ticks
    release.set()
    await running
    third = await admin_client.post("/push-tick")
    assert third.json() == {"ok": True, "done": True, "processed": 1}
    assert started == 2


async def test_a_tick_running_past_the_join_limit_is_not_joined(
    admin_client, worker, monkeypatch
):
    started = 0
    release = asyncio.Event()

    async def hung_tick(_worker):
        nonlocal started
        started += 1
        await release.wait()
        return 0

    monkeypatch.setattr(pipeline_module, "run_push_tick", hung_tick)
    monkeypatch.setattr(main_module, "_PUSH_TICK_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(main_module, "_FORCED_TICK_JOIN_LIMIT_SECONDS", 0.1)
    monkeypatch.setattr(main_module, "_running_ticks", set())
    monkeypatch.setattr(main_module, "_joinable_tick", None)

    await admin_client.post("/push-tick")
    await asyncio.sleep(0.15)
    await admin_client.post("/push-tick")

    assert started == 2
    release.set()
    await asyncio.wait(set(main_module._running_ticks), timeout=1)


async def test_the_api_port_does_not_serve_it(client, worker):
    resp = await client.post("/push-tick")

    assert resp.status_code == 404


async def test_shutdown_lets_a_tick_still_sending_finish(monkeypatch):
    # Shutdown closes the push router and the database a tick sends
    # through; one cut off mid-delivery leaves its job in `processing`
    # until stale recovery, minutes later.
    finished = asyncio.Event()

    async def tick():
        await asyncio.sleep(0.2)
        finished.set()

    task = asyncio.create_task(tick())
    monkeypatch.setattr(main_module, "_running_ticks", {task})

    await main_module._finish_running_ticks(timeout=2)

    assert finished.is_set()


async def test_shutdown_waits_for_a_tick_only_so_long(monkeypatch):
    stuck = asyncio.create_task(asyncio.Event().wait())
    monkeypatch.setattr(main_module, "_running_ticks", {stuck})

    await asyncio.wait_for(main_module._finish_running_ticks(timeout=0.05), timeout=1)

    stuck.cancel()


@pytest.mark.asyncio(loop_scope="session")
async def test_the_admin_listener_serves_it_while_the_app_runs(
    test_settings, db_session
):
    from server.main import create_app, lifespan

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = create_app(
        test_settings.model_copy(update={"skip_llm_probe": True, "admin_port": port})
    )
    url = f"http://127.0.0.1:{port}/push-tick"

    async with lifespan(app):
        async with httpx.AsyncClient() as http:
            resp = await http.post(url)
        assert resp.json() == {"ok": True, "done": True, "processed": 0}

    with pytest.raises(httpx.ConnectError):
        async with httpx.AsyncClient() as http:
            await http.post(url)


async def _audit_rows(client) -> list[tuple[str, str, dict]]:
    async with client.app.state.session_factory() as session:
        rows = await session.execute(
            select(AdminAuditLog.actor, AdminAuditLog.action, AdminAuditLog.detail)
            .order_by(AdminAuditLog.id)
        )
        return [tuple(row) for row in rows]


async def _settle() -> None:
    """Waits for the forced ticks and the writes of their results."""
    pending = {*main_module._running_ticks, *main_module._tick_recorders}
    if pending:
        await asyncio.wait(pending, timeout=2)


@pytest.mark.asyncio(loop_scope="session")
async def test_an_operators_tick_is_journaled_before_it_runs(
    admin_client, client, worker, monkeypatch
):
    """The tick can outlast the answer, so its audit row cannot wait for it."""
    seen_before_running: list = []

    async def tick(_worker):
        seen_before_running.extend(await _audit_rows(client))
        return 4

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)
    monkeypatch.setattr(main_module, "_running_ticks", set())
    monkeypatch.setattr(main_module, "_tick_recorders", {})
    monkeypatch.setattr(main_module, "_joinable_tick", None)

    resp = await admin_client.post("/push-tick", headers={"X-Admin-Actor": "ops@example.com"})
    await _settle()

    assert resp.json() == {"ok": True, "done": True, "processed": 4}
    [(actor, action, journal)] = seen_before_running
    assert (actor, action) == ("ops@example.com", "push.tick")
    assert await _audit_rows(client) == [
        ("ops@example.com", "push.tick", journal),
        (
            "ops@example.com",
            "push.tick_result",
            {"operation_id": journal["operation_id"], "processed": 4},
        ),
    ]


@pytest.mark.asyncio(loop_scope="session")
async def test_a_tick_still_sending_records_its_result_when_it_ends(
    admin_client, client, worker, monkeypatch
):
    release = asyncio.Event()

    async def tick(_worker):
        await release.wait()
        raise RuntimeError("database went away")

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)
    monkeypatch.setattr(main_module, "_PUSH_TICK_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(main_module, "_running_ticks", set())
    monkeypatch.setattr(main_module, "_tick_recorders", {})
    monkeypatch.setattr(main_module, "_joinable_tick", None)

    resp = await admin_client.post("/push-tick", headers={"X-Admin-Actor": "ops@example.com"})
    assert resp.json() == {"ok": True, "done": False}
    assert [action for _, action, _ in await _audit_rows(client)] == ["push.tick"]

    release.set()
    await _settle()
    [_, (_, action, result)] = await _audit_rows(client)
    assert (action, result["error"]) == ("push.tick_result", "RuntimeError")


@pytest.mark.asyncio(loop_scope="session")
async def test_a_tick_that_cannot_be_journaled_does_not_run(
    admin_client, client, worker, monkeypatch
):
    started = 0

    async def tick(_worker):
        nonlocal started
        started += 1
        return 0

    def unreachable():
        raise ConnectionRefusedError("database unreachable")

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)
    monkeypatch.setattr(main_module, "_joinable_tick", None)
    monkeypatch.setattr(client.app.state, "session_factory", unreachable)

    with pytest.raises(ConnectionRefusedError):
        await admin_client.post("/push-tick", headers={"X-Admin-Actor": "ops@example.com"})

    assert started == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_a_follow_up_tick_writes_no_row(admin_client, client, worker, monkeypatch):
    """The portal's own action already wrote its row; the tick it asks for
    after it names no operator."""
    async def tick(_worker):
        return 1

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)
    monkeypatch.setattr(main_module, "_joinable_tick", None)

    await admin_client.post("/push-tick")

    assert await _audit_rows(client) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_shutdown_records_a_tick_it_stops_waiting_for_as_interrupted(
    admin_client, client, worker, monkeypatch
):
    release = asyncio.Event()

    async def tick(_worker):
        await release.wait()
        return 0

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)
    monkeypatch.setattr(main_module, "_PUSH_TICK_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(main_module, "_running_ticks", set())
    monkeypatch.setattr(main_module, "_tick_recorders", {})
    monkeypatch.setattr(main_module, "_joinable_tick", None)

    await admin_client.post("/push-tick", headers={"X-Admin-Actor": "ops@example.com"})
    await main_module._finish_running_ticks(timeout=0.05)

    [_, (_, action, result)] = await _audit_rows(client)
    assert (action, result["error"]) == ("push.tick_result", "interrupted")
    release.set()


@pytest.mark.asyncio(loop_scope="session")
async def test_a_result_row_that_cannot_be_written_is_logged_as_such(
    admin_client, worker, monkeypatch
):
    """The tick itself ended well; a log naming it failed would mislead."""
    record = main_module._audit_tick

    async def audit_tick(session_factory, actor, action, detail):
        if action == "push.tick_result":
            raise RuntimeError("database went away")
        await record(session_factory, actor, action, detail)

    async def tick(_worker):
        return 0

    monkeypatch.setattr(pipeline_module, "run_push_tick", tick)
    monkeypatch.setattr(main_module, "_audit_tick", audit_tick)
    monkeypatch.setattr(main_module, "_running_ticks", set())
    monkeypatch.setattr(main_module, "_tick_recorders", {})
    monkeypatch.setattr(main_module, "_joinable_tick", None)

    log = _Log()
    monkeypatch.setattr(main_module, "logger", log)

    await admin_client.post("/push-tick", headers={"X-Admin-Actor": "ops@example.com"})
    await _settle()

    errors = [event for level, event in log.events if level == "error"]
    assert errors == ["push.tick_result_failed"]


class _Log:
    """Records each call of a structlog logger by level and event."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def __getattr__(self, level: str):
        return lambda event, *_, **__: self.events.append((level, event))
