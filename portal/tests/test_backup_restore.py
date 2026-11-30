"""A restore runs only on a staged portal export from this environment, with
every writer stopped, after dumping the live database, and journals itself
outside that database.

`calls` lists the tools run, `read audit` for the audit rows read just before
the restore, `reapply` for the audit rows put back after it,
and `audit:<action>` for the audit rows written. The database helpers are
faked here; server/tests/test_restore_safety.py runs their SQL.
"""
from __future__ import annotations

import io
import json
import tarfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app import restore as restore_db
from app.routes import backup

pytestmark = pytest.mark.anyio

LIVE = "bbbbbbbbbbbb"
OLDER = "aaaaaaaaaaaa"
CARRIED = [{"action": "user.deregister", "target_user_id": "u-1"}]


class _Proc:
    def __init__(self, returncode: int, stderr: bytes = b"", stdout: bytes = b"") -> None:
        self.returncode = returncode
        self._stderr = stderr
        self._stdout = stdout

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr


class _Conn:
    @asynccontextmanager
    async def transaction(self):
        yield


class _Pool:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    @asynccontextmanager
    async def acquire(self):
        yield _Conn()

    async def expire_connections(self) -> None:
        self.calls.append("expire")


def _manifest(**fields) -> dict:
    return {
        "version": 2,
        "exported_at": "20261101T000000Z",
        "backend_env": "production",
        "alembic_revision": OLDER,
        **fields,
    }


def _bundle(manifest: dict | None, dump: bytes = b"PGDMP upload") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        files = {"postgres.dump": dump}
        if manifest is not None:
            files["manifest.json"] = json.dumps(manifest).encode()
        for name, data in files.items():
            info = tarfile.TarInfo(f"tigerduck-export-x/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class Harness:
    """The backup router on a fake database, tools and Docker."""

    def __init__(self, monkeypatch, tmp_path: Path) -> None:
        self.calls: list[str] = []
        self.pg_dump_ok = True
        self.pg_restore_ok = True
        self.reapply_fails = False
        self.pg_restore_dies = False
        # One list of blockers per writer check, the last repeating.
        self.blockers: list[list[str]] = [[]]
        self.restored: list[bytes] = []
        self.since: list[datetime] = []
        self.live_tables = {"admin_audit_log", "users"}
        self.dump_tables = ["admin_audit_log", "users"]
        self.dump_readable = True
        self.dir = tmp_path / "pre-restore"
        migrations = tmp_path / "migrations"
        migrations.mkdir()
        for rev in (OLDER, LIVE):
            (migrations / f"{rev}_x.py").write_text(
                f'revision: str = "{rev}"\ndown_revision = None\n'
            )
        monkeypatch.setattr(backup, "PRE_RESTORE_DIR", self.dir)
        monkeypatch.setattr(restore_db, "MIGRATIONS_DIR", migrations)
        monkeypatch.setattr(backup.asyncio, "create_subprocess_exec", self._tool)

        async def writers(conn):
            return self.blockers.pop(0) if len(self.blockers) > 1 else self.blockers[0]

        async def live_revision(conn):
            return LIVE

        async def live_tables(conn):
            return self.live_tables

        async def audit_since(conn, since):
            self.since.append(since)
            self.calls.append("read audit")
            return CARRIED

        async def reapply(conn, carried):
            assert carried == CARRIED
            self.calls.append("reapply")
            if self.reapply_fails:
                raise RuntimeError("admin_audit_log is locked")
            return 1

        async def audit(conn, request, action, **detail):
            self.calls.append(f"audit:{action}")
            self.audit_detail = detail

        monkeypatch.setattr(backup, "writers", writers)
        monkeypatch.setattr(backup, "live_revision", live_revision)
        monkeypatch.setattr(backup, "live_tables", live_tables)
        monkeypatch.setattr(backup, "audit_since", audit_since)
        monkeypatch.setattr(backup, "reapply", reapply)
        monkeypatch.setattr(backup, "audit", audit)

        self.app = FastAPI()
        self.app.state.settings = Settings.model_construct(
            env="production",
            database_url="postgresql+asyncpg://tigerduck:pw@tigerduck-db:5432/tigerduck",
        )
        self.app.state.pool = _Pool(self.calls)
        self.app.include_router(backup.router)

        @self.app.middleware("http")
        async def actor(request, call_next):
            request.state.actor = "ops@example.com"
            return await call_next(request)

    async def _tool(self, program, *args, **kwargs):
        if args[0] == "--list":
            if not self.dump_readable:
                return _Proc(1, b"input file does not appear to be a valid archive")
            toc = "".join(
                f"{i}; 1259 {i} TABLE public {t} tigerduck\n" for i, t in enumerate(self.dump_tables)
            )
            return _Proc(0, stdout=f";\n; Archive created\n{toc}".encode())
        self.calls.append(program)
        if program == "pg_dump":
            if not self.pg_dump_ok:
                return _Proc(1, b"connection refused")
            kwargs["stdout"].write(b"PGDMP live")
            return _Proc(0)
        self.restored.append(Path(args[-1]).read_bytes())
        if self.pg_restore_dies:
            raise OSError("pg_restore was killed")
        return _Proc(0) if self.pg_restore_ok else _Proc(1, b"bad archive")

    async def post(self, path: str, **kwargs) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://portal") as client:
            return await client.post(path, **kwargs)

    async def get(self, path: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://portal") as client:
            return await client.get(path)

    async def stage(self, manifest: dict | None = None, name: str = "x.tar.gz") -> httpx.Response:
        body = _bundle(_manifest() if manifest is None else manifest)
        return await self.post("/api/backup/stage", files={"file": (name, body)})

    async def restore(self, stage_id: str, reason: str = "Roll back the bad deploy") -> httpx.Response:
        return await self.post("/api/backup/restore", json={"id": stage_id, "reason": reason})

    def journal(self) -> list[dict]:
        lines = (self.dir / "journal.jsonl").read_text().splitlines()
        return [json.loads(line) for line in lines if line]

    def dumps(self) -> list[str]:
        return sorted(p.name for p in self.dir.glob("pre-restore-*.dump"))


@pytest.fixture
def h(monkeypatch, tmp_path: Path) -> Harness:
    return Harness(monkeypatch, tmp_path)


async def _staged(h: Harness) -> str:
    r = await h.stage()
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def test_staging_shows_the_change_and_restores_nothing(h: Harness) -> None:
    r = await h.stage()

    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "x.tar.gz"
    assert body["before"] == {"env": "production", "revision": LIVE}
    assert body["after"] == {
        "env": "production",
        "revision": OLDER,
        "exported_at": "2026-11-01T00:00:00+00:00",
    }
    assert body["blockers"] == []
    assert h.calls == []


async def test_a_bare_dump_is_refused(h: Harness) -> None:
    r = await h.post("/api/backup/stage", files={"file": ("x.dump", b"PGDMP upload")})

    assert r.status_code == 400
    assert "manifest" in r.json()["detail"]
    assert not (h.dir / "staged").exists() or not any((h.dir / "staged").iterdir())


@pytest.mark.parametrize(
    ("manifest", "word"),
    [
        (None, "manifest"),
        (_manifest(backend_env="development"), "development"),
        ({k: v for k, v in _manifest().items() if k != "alembic_revision"}, "revision"),
        (_manifest(alembic_revision="cccccccccccc"), "cccccccccccc"),
        (_manifest(version=3), "version 3"),
        (_manifest(exported_at="yesterday"), "export time"),
    ],
)
async def test_an_export_this_backend_cannot_take_is_refused(
    h: Harness, manifest, word: str
) -> None:
    body = _bundle(manifest)
    r = await h.post("/api/backup/stage", files={"file": ("x.tar.gz", body)})

    assert r.status_code == 400
    assert word in r.json()["detail"]
    assert h.calls == []


async def test_restore_dumps_first_then_restores_reapplies_and_audits_once(
    h: Harness,
) -> None:
    stage_id = await _staged(h)

    r = await h.restore(stage_id)

    assert r.status_code == 200, r.text
    assert h.calls == [
        "pg_dump", "read audit", "pg_restore", "expire", "reapply", "audit:backup.import",
    ]
    assert h.audit_detail["reason"] == "Roll back the bad deploy"
    assert h.audit_detail["carried_audit_rows"] == 1
    saved = h.dir / r.json()["pre_restore_dump"]
    assert saved.read_bytes() == b"PGDMP live"
    assert saved.stat().st_mode & 0o777 == 0o600
    sidecar = json.loads(saved.with_suffix(".json").read_text())
    assert (sidecar["backend_env"], sidecar["alembic_revision"]) == ("production", LIVE)
    assert h.restored == [b"PGDMP upload"]
    assert h.since == [datetime(2026, 11, 1, tzinfo=UTC)]
    assert not (h.dir / "staged" / stage_id).exists()
    started, restored = h.journal()
    assert started["event"] == "started"
    assert started["actor"] == "ops@example.com"
    assert started["pre_restore_dump"] == saved.name
    assert started["revision_before"] == LIVE
    assert restored["event"] == "restored"
    assert restored["id"] == started["id"]
    assert restored["carried_audit_rows"] == 1


async def test_a_restore_is_refused_while_a_writer_runs(h: Harness) -> None:
    stage_id = await _staged(h)
    h.blockers = [["Backend container: running"]]

    r = await h.restore(stage_id)

    assert r.status_code == 409
    assert "Backend container: running" in r.json()["detail"]
    assert h.calls == []
    assert (h.dir / "staged" / stage_id).exists()


async def test_a_writer_that_starts_during_the_pre_restore_dump_stops_the_restore(
    h: Harness,
) -> None:
    stage_id = await _staged(h)
    h.blockers = [[], ["Other database sessions: 1"]]

    r = await h.restore(stage_id)

    assert r.status_code == 409
    assert h.calls == ["pg_dump"]
    assert [e["event"] for e in h.journal()] == ["started", "failed"]
    assert h.dumps() == []


async def test_a_failed_pg_restore_changes_nothing_and_keeps_no_new_dump(h: Harness) -> None:
    """Its single transaction rolled back, so the older rollback points stay."""
    stage_id = await _staged(h)
    h.pg_restore_ok = False

    r = await h.restore(stage_id)

    assert r.status_code == 500
    assert "nothing was restored" in r.json()["detail"]
    assert h.calls == ["pg_dump", "read audit", "pg_restore"]
    assert h.dumps() == []
    assert h.journal()[-1]["database_changed"] is False
    assert (await h.stage()).status_code == 200


async def test_a_restore_whose_reapply_fails_writes_no_audit_and_names_the_dump(
    h: Harness,
) -> None:
    stage_id = await _staged(h)
    h.reapply_fails = True

    r = await h.restore(stage_id)

    assert r.status_code == 500
    assert h.calls == ["pg_dump", "read audit", "pg_restore", "expire", "reapply"]
    (saved,) = h.dumps()
    assert saved in r.json()["detail"]
    assert "admin_audit_log is locked" in h.journal()[-1]["error"]


async def test_restore_is_refused_when_the_pre_restore_dump_fails(h: Harness) -> None:
    stage_id = await _staged(h)
    h.pg_dump_ok = False

    r = await h.restore(stage_id)

    assert r.status_code == 500
    assert "nothing was restored" in r.json()["detail"]
    assert h.calls == ["pg_dump"]
    assert h.dumps() == []


async def test_the_reason_is_one_line(h: Harness) -> None:
    stage_id = await _staged(h)

    for reason in ("", "   ", "two\nlines"):
        r = await h.restore(stage_id, reason=reason)
        assert r.status_code == 422
    assert h.calls == []


async def test_an_unknown_stage_id_restores_nothing(h: Harness) -> None:
    r = await h.restore("0" * 32)

    assert r.status_code == 404
    assert h.calls == []


async def test_only_the_newest_pre_restore_dumps_are_kept(h: Harness) -> None:
    h.dir.mkdir()
    for day in range(1, 7):
        (h.dir / f"pre-restore-2026010{day}T000000Z.dump").write_bytes(b"old")
        (h.dir / f"pre-restore-2026010{day}T000000Z.json").write_text("{}")

    r = await h.restore(await _staged(h))

    assert r.status_code == 200
    names = h.dumps()
    assert len(names) == backup.PRE_RESTORE_KEEP
    assert names[-1] == r.json()["pre_restore_dump"]
    assert "pre-restore-20260102T000000Z.dump" not in names
    assert not (h.dir / "pre-restore-20260102T000000Z.json").exists()


async def test_a_failed_restore_prunes_no_older_dump(h: Harness) -> None:
    h.dir.mkdir()
    for day in range(1, backup.PRE_RESTORE_KEEP + 1):
        (h.dir / f"pre-restore-2026010{day}T000000Z.dump").write_bytes(b"old")
    before = h.dumps()
    h.pg_restore_ok = False

    r = await h.restore(await _staged(h))

    assert r.status_code == 500
    assert h.dumps() == before


async def test_the_new_pre_restore_dump_is_kept_when_its_name_sorts_first(
    h: Harness,
) -> None:
    h.dir.mkdir()
    for day in range(1, 7):
        (h.dir / f"pre-restore-2099010{day}T000000Z.dump").write_bytes(b"old")

    r = await h.restore(await _staged(h))

    assert r.status_code == 200
    names = h.dumps()
    assert len(names) == backup.PRE_RESTORE_KEEP
    assert r.json()["pre_restore_dump"] in names
    assert "pre-restore-20990102T000000Z.dump" not in names


async def test_dumps_taken_in_the_same_second_get_files_of_their_own(h: Harness) -> None:
    url = "postgresql+asyncpg://tigerduck:pw@tigerduck-db:5432/tigerduck"

    first = await backup._pre_restore_dump(url, "production", LIVE)
    second = await backup._pre_restore_dump(url, "production", LIVE)

    assert first != second
    assert first.read_bytes() == second.read_bytes() == b"PGDMP live"


async def test_a_second_restore_is_refused_while_one_runs(h: Harness) -> None:
    stage_id = await _staged(h)

    async with backup._RESTORE_LOCK:
        restore = await h.restore(stage_id)
        stage = await h.stage()

    assert (restore.status_code, stage.status_code) == (409, 409)
    assert h.calls == []


async def test_a_kept_pre_restore_dump_rolls_back_through_the_same_checks(
    h: Harness,
) -> None:
    first = await h.restore(await _staged(h))
    kept = first.json()["pre_restore_dump"]

    staged = await h.post("/api/backup/stage-rollback", json={"dump": kept})
    assert staged.status_code == 200, staged.text
    assert staged.json()["source"] == kept
    assert staged.json()["after"]["revision"] == LIVE
    rolled_back = await h.restore(staged.json()["id"], reason="Undo the restore")

    assert rolled_back.status_code == 200, rolled_back.text
    assert h.restored[-1] == b"PGDMP live"
    restores = (await h.get("/api/backup/restores")).json()["restores"]
    assert [r["source"] for r in restores] == [kept, "x.tar.gz"]
    assert [r["event"] for r in restores] == ["restored", "restored"]
    assert restores[1]["rollback"] is True


@pytest.mark.parametrize("name", ["../journal.jsonl", "pre-restore-nope.dump", ""])
async def test_only_a_kept_pre_restore_dump_can_be_staged(h: Harness, name: str) -> None:
    await h.restore(await _staged(h))

    r = await h.post("/api/backup/stage-rollback", json={"dump": name})

    assert r.status_code == 404


async def test_export_names_the_environment_and_schema_revision(h: Harness) -> None:
    r = await h.post("/api/backup/export")

    assert r.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz") as tar:
        (member,) = [m for m in tar.getmembers() if m.name.endswith("manifest.json")]
        manifest = json.loads(tar.extractfile(member).read())
    assert manifest["version"] == backup.BUNDLE_VERSION
    assert (manifest["backend_env"], manifest["alembic_revision"]) == ("production", LIVE)


class _WriterConn:
    def __init__(self, sessions: int) -> None:
        self.sessions = sessions

    async def fetchval(self, sql, *args):
        assert args == (restore_db.APP_NAME,)
        return self.sessions


@pytest.mark.parametrize(
    ("containers", "sessions", "blockers"),
    [
        ([{"name": "tigerduck-internal", "state": "exited"}], 0, []),
        ([], 0, []),
        (
            [{"name": "tigerduck-internal", "state": "running"}],
            0,
            ["Backend container: running"],
        ),
        (
            [{"name": "(docker socket)", "state": "unreachable"}],
            0,
            ["Backend container: unknown"],
        ),
        ([{"name": "tigerduck-internal", "state": "exited"}], 2, ["Other database sessions: 2"]),
    ],
)
async def test_writers_are_the_backend_container_and_other_sessions(
    monkeypatch, containers, sessions: int, blockers: list[str]
) -> None:
    async def docker_containers():
        return containers

    monkeypatch.setattr(restore_db, "docker_containers", docker_containers)

    assert await restore_db.writers(_WriterConn(sessions)) == blockers


@pytest.mark.parametrize(
    "live", [{"admin_audit_log", "users", "course_changes"}, {"admin_audit_log"}]
)
async def test_an_export_whose_tables_differ_is_refused(h: Harness, live: set[str]) -> None:
    """pg_restore --clean would leave a table the dump lacks for alembic to trip
    on, and a table only the dump has would stop its pre-restore dump restoring."""
    h.live_tables = live

    r = await h.stage()

    assert r.status_code == 400
    assert ("course_changes" if "course_changes" in live else "extra: users") in r.json()["detail"]
    assert not any((h.dir / "staged").iterdir())


async def test_a_dump_pg_restore_cannot_read_is_refused(h: Harness) -> None:
    h.dump_readable = False

    r = await h.stage()

    assert r.status_code == 400
    assert "not readable" in r.json()["detail"]


async def test_staging_again_drops_the_first_staged_file(h: Harness) -> None:
    first = await _staged(h)
    await _staged(h)

    r = await h.restore(first)

    assert r.status_code == 404
    assert h.calls == []


async def test_after_a_restore_whose_follow_up_failed_only_its_rollback_runs(
    h: Harness,
) -> None:
    """A second restore would read the audit rows from the restored database,
    which no longer has the ones to carry."""
    h.reapply_fails = True
    failed = await h.restore(await _staged(h))
    assert failed.status_code == 500
    (kept,) = h.dumps()
    h.reapply_fails = False

    refused = await h.stage()
    assert refused.status_code == 409
    assert kept in refused.json()["detail"]

    staged = await h.post("/api/backup/stage-rollback", json={"dump": kept})
    rolled_back = await h.restore(staged.json()["id"], reason="Undo the half restore")
    assert rolled_back.status_code == 200, rolled_back.text
    assert (await h.stage()).status_code == 200


async def test_a_restore_cut_off_after_it_started_requires_its_rollback(
    h: Harness,
) -> None:
    dump = await backup._pre_restore_dump("postgresql://u:p@db/tigerduck", "production", LIVE)
    backup._journal({"id": "cut", "event": "started", "pre_restore_dump": dump.name})

    refused = await h.stage()
    staged = await h.post("/api/backup/stage-rollback", json={"dump": dump.name})

    assert refused.status_code == 409
    assert staged.status_code == 200, staged.text


async def test_a_failure_before_pg_restore_leaves_restores_open(h: Harness) -> None:
    stage_id = await _staged(h)
    h.blockers = [[], ["Other database sessions: 1"]]
    assert (await h.restore(stage_id)).status_code == 409

    h.blockers = [[]]
    assert (await h.restore(stage_id)).status_code == 200


async def test_a_line_a_killed_portal_left_unfinished_costs_only_itself(
    h: Harness,
) -> None:
    h.dir.mkdir()
    (h.dir / "journal.jsonl").write_text('{"id": "cut", "event": "sta')

    r = await h.restore(await _staged(h))

    assert r.status_code == 200
    restores = (await h.get("/api/backup/restores")).json()["restores"]
    assert [e["event"] for e in restores] == ["restored"]


async def test_other_portal_writes_wait_while_a_restore_runs() -> None:
    app = FastAPI()
    app.middleware("http")(backup.hold_writes_during_restore)

    @app.post("/api/deregister")
    async def write():
        return {"ok": True}

    @app.get("/api/status")
    async def read():
        return {"ok": True}

    @app.post("/api/backup/restore")
    async def restore():
        return {"ok": True}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://portal") as client:
        async with backup._RESTORE_LOCK:
            held = [
                (await client.post("/api/deregister")).status_code,
                (await client.get("/api/status")).status_code,
                (await client.post("/api/backup/restore")).status_code,
            ]
        after = (await client.post("/api/deregister")).status_code

    assert held == [503, 200, 200]
    assert after == 200


async def test_a_restore_cut_off_inside_pg_restore_counts_as_changed(h: Harness) -> None:
    """Its child may still commit, so only the rollback may follow."""
    h.pg_restore_dies = True

    r = await h.restore(await _staged(h))

    assert r.status_code == 500
    (kept,) = h.dumps()
    assert h.journal()[-1]["database_changed"] is True
    refused = await h.stage()
    assert refused.status_code == 409
    assert kept in refused.json()["detail"]
