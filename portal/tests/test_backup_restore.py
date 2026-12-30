"""A restore runs only on a staged portal export from this environment, with
every writer stopped, after dumping the live database, and journals itself
outside that database.

`calls` lists the tools run, `reconcile` for the deletion log brought up to
date and `read audit` for the audit rows read just before the restore, `drop
<names>` for the live tables it drops, `reapply` for the audit rows put back
after it, `replay deletions` for the logged accounts deleted again, and
`audit:<action>` for the audit rows written. The database helpers are
faked here; server/tests/test_restore_safety.py runs their SQL.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.access import JWT_HEADER
from app.config import Settings
from app import restore as restore_db
from app.routes import backup

pytestmark = pytest.mark.anyio

LIVE = "bbbbbbbbbbbb"
OLDER = "aaaaaaaaaaaa"
MODERATION = {"pen_pal_blocks": ([{"blocker": "B11300001", "blocked": "B11300002"}], None)}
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
        self.endings: list[tuple[str, bool]] = []
        self.pg_dump_ok = True
        self.pg_restore_ok = True
        # How many reapplies fail before one succeeds; a restore tries twice.
        self.reapply_failures = 0
        self.timeouts: list[float] = []
        self.pg_restore_dies = False
        self.pg_restore_error = b"bad archive"
        # One list of blockers per writer check, the last repeating.
        self.blockers: list[list[str]] = [[]]
        self.restored: list[bytes] = []
        self.since: list[datetime] = []
        self.live_objects = {("TABLE", "admin_audit_log"), ("TABLE", "users")}
        self.dump_objects = {("TABLE", "admin_audit_log"), ("TABLE", "users")}
        self.dump_revision = OLDER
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
        (tmp_path / "deletions").mkdir()
        monkeypatch.setattr(restore_db, "DELETIONS_LOG", tmp_path / "deletions" / "deletions.jsonl")
        monkeypatch.setattr(backup.asyncio, "create_subprocess_exec", self._tool)

        async def writers(conn):
            return self.blockers.pop(0) if len(self.blockers) > 1 else self.blockers[0]

        async def live_revision(conn):
            return LIVE

        async def live_objects(conn):
            return self.live_objects

        async def drop_objects(conn, objects):
            self.calls.append("drop " + ",".join(sorted(name for _, name in objects)))

        async def reconcile_deletions(conn):
            self.calls.append("reconcile")
            return 0

        async def audit_since(conn, since):
            self.since.append(since)
            self.calls.append("read audit")
            return CARRIED

        async def reapply(conn, carried, exported_at):
            assert carried == CARRIED
            self.calls.append("reapply")
            if self.reapply_failures:
                self.reapply_failures -= 1
                raise RuntimeError("admin_audit_log is locked")
            return 1

        async def replay_deletions(conn):
            self.calls.append("replay deletions")
            return ["6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1"]

        async def reconcile_endings(conn):
            self.endings.append(("reconcile", "pg_restore" in self.calls))
            return 0

        async def live_flags(conn):
            return []

        async def keep_flags(conn, flags):
            pass

        async def live_moderation(conn):
            return {} if "pg_restore" in self.calls else MODERATION

        async def keep_moderation(conn, kept):
            assert "replay deletions" in self.calls
            self.endings.append(("keep moderation", kept))

        async def replay_endings(conn):
            self.endings.append(("replay", "pg_restore" in self.calls))
            return 2

        async def audit(conn, request, action, **detail):
            self.calls.append(f"audit:{action}")
            self.audit_detail = detail

        @asynccontextmanager
        async def own_transaction(database_url, command_timeout):
            self.timeouts.append(command_timeout)
            yield _Conn()

        monkeypatch.setattr(backup, "writers", writers)
        monkeypatch.setattr(backup, "live_revision", live_revision)
        monkeypatch.setattr(backup, "live_objects", live_objects)
        monkeypatch.setattr(backup, "drop_objects", drop_objects)
        monkeypatch.setattr(backup, "reconcile_deletions", reconcile_deletions)
        monkeypatch.setattr(backup, "audit_since", audit_since)
        monkeypatch.setattr(backup, "reapply", reapply)
        monkeypatch.setattr(backup, "replay_deletions", replay_deletions)
        monkeypatch.setattr(backup, "reconcile_endings", reconcile_endings)
        monkeypatch.setattr(backup, "replay_endings", replay_endings)
        monkeypatch.setattr(backup, "live_flags", live_flags)
        monkeypatch.setattr(backup, "keep_flags", keep_flags)
        monkeypatch.setattr(backup, "live_moderation", live_moderation)
        monkeypatch.setattr(backup, "keep_moderation", keep_moderation)
        monkeypatch.setattr(backup, "audit", audit)
        monkeypatch.setattr(backup, "own_transaction", own_transaction)
        monkeypatch.setattr(backup, "_FINISHED", set())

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
        if args[0] in ("--list", "--data-only"):
            if not self.dump_readable:
                return _Proc(1, b"input file does not appear to be a valid archive")
            if args[0] == "--list":
                toc = "".join(
                    f"{i}; 1259 {i} {kind} public {name} tigerduck\n"
                    for i, (kind, name) in enumerate(sorted(self.dump_objects))
                )
                return _Proc(0, stdout=f";\n; Archive created\n{toc}".encode())
            live = Path(args[-1]).read_bytes() == b"PGDMP live"
            rev = LIVE if live else self.dump_revision
            data = f"COPY public.alembic_version (version_num) FROM stdin;\n{rev}\n\\.\n"
            return _Proc(0, stdout=data.encode())
        self.calls.append(program)
        if program == "pg_dump":
            if not self.pg_dump_ok:
                return _Proc(1, b"connection refused")
            kwargs["stdout"].write(b"PGDMP live")
            return _Proc(0)
        self.restored.append(Path(args[-1]).read_bytes())
        if self.pg_restore_dies:
            raise OSError("pg_restore was killed")
        return _Proc(0) if self.pg_restore_ok else _Proc(1, self.pg_restore_error)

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
    assert body["dropped"] == []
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
        "pg_dump", "reconcile", "read audit", "pg_restore", "expire", "reapply",
        "replay deletions", "audit:backup.import",
    ]
    assert h.audit_detail["removed_accounts"] == 1
    # Pen pal endings: queued ones read before the restore, logged ones ended again after it.
    assert h.endings == [("reconcile", False), ("keep moderation", MODERATION), ("replay", True)]
    assert h.audit_detail["ended_pen_pal_pairings"] == 2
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
    assert restored["removed_accounts"] == ["6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1"]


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
    assert h.calls == ["pg_dump", "reconcile", "read audit", "pg_restore"]
    assert h.dumps() == []
    assert h.journal()[-1]["database_changed"] is False
    assert (await h.stage()).status_code == 200


async def test_a_restore_whose_reapply_fails_writes_no_audit_and_names_the_dump(
    h: Harness,
) -> None:
    stage_id = await _staged(h)
    h.reapply_failures = 2

    r = await h.restore(stage_id)

    assert r.status_code == 500
    assert h.calls == [
        "pg_dump", "reconcile", "read audit", "pg_restore", "expire", "reapply", "reapply",
    ]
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
        (h.dir / f"pre-restore-2026010{day}T000000Z.json").write_text("{}")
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
        (h.dir / f"pre-restore-2099010{day}T000000Z.json").write_text("{}")

    r = await h.restore(await _staged(h))

    assert r.status_code == 200
    names = h.dumps()
    assert len(names) == backup.PRE_RESTORE_KEEP
    assert r.json()["pre_restore_dump"] in names
    assert "pre-restore-20990102T000000Z.dump" not in names


async def test_dumps_taken_in_the_same_second_get_files_of_their_own(h: Harness) -> None:
    url = "postgresql+asyncpg://tigerduck:pw@tigerduck-db:5432/tigerduck"

    first = await backup._pre_restore_dump(url, "production")
    second = await backup._pre_restore_dump(url, "production")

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
    assert h.calls.count("replay deletions") == 2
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


async def test_live_tables_an_older_export_lacks_are_dropped_before_pg_restore(
    h: Harness,
) -> None:
    """An export from before a migration added them: `alembic upgrade` from the
    export's revision makes them again, and the pre-restore dump keeps them."""
    h.live_objects |= {("TABLE", "course_changes"), ("VIEW", "term_courses"), ("TABLE", "pen_pal_blocks")}

    staged = await h.stage()
    r = await h.restore(staged.json()["id"])

    assert staged.json()["dropped"] == ["course_changes", "term_courses"]
    assert r.status_code == 200, r.text
    assert h.calls[:4] == [
        "pg_dump", "reconcile", "read audit", "drop course_changes,term_courses",
    ]
    assert h.calls[4] == "pg_restore"
    assert h.audit_detail["dropped"] == ["course_changes", "term_courses"]
    assert h.journal()[-1]["dropped"] == ["course_changes", "term_courses"]


async def test_tables_only_the_export_has_are_restored_and_nothing_is_dropped(
    h: Harness,
) -> None:
    """A pre-restore dump rolled back after a later migration dropped a table."""
    h.dump_objects |= {("TABLE", "retired_table")}

    staged = await h.stage()
    r = await h.restore(staged.json()["id"])

    assert staged.json()["dropped"] == []
    assert r.status_code == 200, r.text
    assert not any(c.startswith("drop") for c in h.calls)


async def test_a_pg_restore_that_fails_after_a_drop_leaves_only_the_rollback(
    h: Harness,
) -> None:
    h.live_objects |= {("TABLE", "course_changes")}
    h.pg_restore_ok = False

    r = await h.restore(await _staged(h))

    assert r.status_code == 500
    (kept,) = h.dumps()
    assert "course_changes" in r.json()["detail"] and kept in r.json()["detail"]
    assert h.journal()[-1]["database_changed"] is True
    assert (await h.stage()).status_code == 409


async def test_a_dump_without_the_audit_log_is_refused(h: Harness) -> None:
    h.dump_objects = {("TABLE", "users")}

    r = await h.stage()

    assert r.status_code == 400
    assert "admin_audit_log" in r.json()["detail"]


async def test_a_dump_at_another_revision_than_its_manifest_is_refused(h: Harness) -> None:
    h.dump_revision = LIVE

    r = await h.stage()

    assert r.status_code == 400
    assert LIVE in r.json()["detail"] and OLDER in r.json()["detail"]


async def test_a_rollback_refused_for_its_revision_says_so(h: Harness) -> None:
    """After the code moved to migrations that no longer hold the dump's revision."""
    kept = (await h.restore(await _staged(h))).json()["pre_restore_dump"]
    (restore_db.MIGRATIONS_DIR / f"{LIVE}_x.py").unlink()

    r = await h.post("/api/backup/stage-rollback", json={"dump": kept})
    restores = (await h.get("/api/backup/restores")).json()["restores"]

    assert r.status_code == 409
    assert "cannot be restored" in r.json()["detail"] and LIVE in r.json()["detail"]
    assert restores[0]["rollback"] is False


async def test_pg_restore_errors_reach_no_one_with_their_row(h: Harness) -> None:
    h.pg_restore_ok = False
    h.pg_restore_error = (
        b"pg_restore: error: could not execute query: ERROR:  duplicate key value\n"
        b"DETAIL:  Key (student_id)=(B10000001) already exists.\n"
    )

    r = await h.restore(await _staged(h))

    assert r.status_code == 500
    assert "duplicate key" in r.json()["detail"]
    assert "B10000001" not in r.json()["detail"]
    assert "B10000001" not in (h.dir / "journal.jsonl").read_text()


async def test_a_restore_whose_pruning_fails_still_succeeds(h: Harness, monkeypatch) -> None:
    def broken(kept):
        raise OSError("read-only file system")

    monkeypatch.setattr(backup, "_prune", broken)

    r = await h.restore(await _staged(h))

    assert r.status_code == 200, r.text


async def test_a_dump_without_a_manifest_is_never_pruned(h: Harness) -> None:
    h.dir.mkdir()
    for day in range(1, 7):
        (h.dir / f"pre-restore-2026010{day}T000000Z.dump").write_bytes(b"old")

    r = await h.restore(await _staged(h))

    assert r.status_code == 200
    assert len(h.dumps()) == 7


# What pg_restore 17 printed for a dump of a table, a view and a function.
REAL_TOC = """;
; Archive created at 2026-11-30 13:53:26 UTC
;     dbname: toc_probe
;     Format: CUSTOM
;
; Selected TOC Entries:
;
220; 1255 23363403 FUNCTION public f() postgres
218; 1259 23363394 TABLE public alembic_version postgres
217; 1259 23363387 TABLE public users postgres
219; 1259 23363399 VIEW public term_courses postgres
3467; 0 23363394 TABLE DATA public alembic_version postgres
3466; 0 23363387 TABLE DATA public users postgres
3319; 2606 23363398 CONSTRAINT public alembic_version alembic_version_pkey postgres
"""
REAL_DATA = """SET row_security = off;

--
-- Data for Name: alembic_version; Type: TABLE DATA; Schema: public; Owner: postgres
--

COPY public.alembic_version (version_num) FROM stdin;
d07bc39dde6c
\\.


--
-- PostgreSQL database dump complete
--
"""


def test_real_pg_restore_output_parses() -> None:
    assert restore_db.dump_objects(REAL_TOC) == {
        ("TABLE", "alembic_version"), ("TABLE", "users"), ("VIEW", "term_courses"),
    }
    assert restore_db.dump_revision(REAL_DATA) == "d07bc39dde6c"
    assert restore_db.dump_revision("") is None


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
    h.reapply_failures = 2
    failed = await h.restore(await _staged(h))
    assert failed.status_code == 500
    (kept,) = h.dumps()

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
    dump = await backup._pre_restore_dump("postgresql://u:p@db/tigerduck", "production")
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


async def test_the_portal_holds_its_requests_while_a_restore_runs_after_access(
    monkeypatch, tmp_path: Path
) -> None:
    """On the portal app itself: staging holds nothing, a restore holds every
    request but the Backup page's, and only after the Access check."""
    from app.main import app as portal

    settings = Settings.model_construct(env="development", database_url="")
    monkeypatch.setattr(portal.state, "settings", settings, raising=False)
    monkeypatch.setattr(portal.state, "access_verifier", None, raising=False)
    monkeypatch.setattr(backup, "PRE_RESTORE_DIR", tmp_path)

    def held(r: httpx.Response) -> bool:
        return r.status_code == 503 and r.json() == {"detail": "A restore is running"}

    transport = httpx.ASGITransport(app=portal)
    async with httpx.AsyncClient(transport=transport, base_url="http://portal") as client:
        async with backup._RESTORE_LOCK:
            staging = await client.post("/api/deregister", json={"student_id": "B1"})
        backup._RESTORING.set()
        try:
            write = await client.post("/api/deregister", json={"student_id": "B1"})
            read = await client.post("/api/deregister/lookup", json={"q": "B1"})
            export = await client.post("/api/backup/export")
            stage = await client.post("/api/backup/stage-rollback", json={"dump": "x"})
            backup_page = await client.get("/api/backup/restores")
            monkeypatch.setattr(settings, "env", "production")
            unauthenticated = await client.post("/api/deregister/lookup", json={"q": "B1"})
        finally:
            backup._RESTORING.clear()

    assert not held(staging)
    assert held(write) and held(read) and held(export) and held(stage)
    assert backup_page.status_code == 200
    assert unauthenticated.status_code == 403


class _Verifier:
    def verify(self, token: str) -> str:
        return "ops@example.com"


@asynccontextmanager
async def _portal(h: Harness, monkeypatch):
    """A client of the portal app itself, Access check and gate included, on
    the harness's fakes."""
    from app.main import app as portal

    monkeypatch.setattr(portal.state, "settings", h.app.state.settings, raising=False)
    monkeypatch.setattr(portal.state, "pool", h.app.state.pool, raising=False)
    monkeypatch.setattr(portal.state, "access_verifier", _Verifier(), raising=False)
    transport = httpx.ASGITransport(app=portal)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://portal", headers={JWT_HEADER: "token"}
    ) as client:
        yield client


async def _read(client: httpx.AsyncClient) -> httpx.Response:
    """A student read; a blank term answers without the database."""
    return await client.post("/api/deregister/lookup", json={"q": " "})


async def _roll_back(client: httpx.AsyncClient, dump: str) -> httpx.Response:
    staged = await client.post("/api/backup/stage-rollback", json={"dump": dump})
    assert staged.status_code == 200, staged.text
    return await client.post(
        "/api/backup/restore", json={"id": staged.json()["id"], "reason": "Undo it"}
    )


@pytest.mark.parametrize("restarted", [False, True], ids=["same portal", "restarted portal"])
async def test_after_a_half_restore_the_portal_answers_only_the_rollback(
    h: Harness, monkeypatch, restarted: bool
) -> None:
    """The restored database may hold accounts deleted since the export, so no
    student read runs until the rollback succeeds. The journal keeps that state,
    so a portal restarted after the failure holds the same."""
    stage_id = await _staged(h)
    h.reapply_failures = 2
    async with _portal(h, monkeypatch) as client:
        # The harness app stands in for the portal process that failed.
        post = h.post if restarted else client.post
        failed = await post("/api/backup/restore", json={"id": stage_id, "reason": "Deploy"})
        assert failed.status_code == 500
        assert not backup._RESTORING.is_set()
        (kept,) = h.dumps()

        read = await _read(client)
        upload = await client.post(
            "/api/backup/stage", files={"file": ("x.tar.gz", _bundle(_manifest()))}
        )
        export = await client.post("/api/backup/export")
        journal = await client.get("/api/backup/restores")
        rolled_back = await _roll_back(client, kept)
        reopened = await _read(client)

    def held(r: httpx.Response) -> bool:
        return r.status_code == 503 and kept in r.json()["detail"]

    assert held(read) and held(upload) and held(export)
    assert journal.status_code == 200
    assert rolled_back.status_code == 200, rolled_back.text
    assert h.journal()[-1]["event"] == "restored"
    assert reopened.json() == {"students": [], "deregistered": []}


async def test_a_rollback_that_fails_before_changing_the_database_keeps_the_hold(
    h: Harness, monkeypatch
) -> None:
    """The database is still the half restore the failed rollback found."""
    h.reapply_failures = 2
    assert (await h.restore(await _staged(h))).status_code == 500
    (kept,) = h.dumps()
    async with _portal(h, monkeypatch) as client:
        # A non-zero exit: pg_restore's single transaction rolled back.
        h.pg_restore_ok = False
        failed = await _roll_back(client, kept)
        failed_line = h.journal()[-1]
        read = await _read(client)
        h.pg_restore_ok = True
        rolled_back = await _roll_back(client, kept)
        reopened = await _read(client)

    assert failed.status_code == 500
    assert failed_line["event"] == "failed" and failed_line["database_changed"] is False
    assert read.status_code == 503 and kept in read.json()["detail"]
    assert rolled_back.status_code == 200, rolled_back.text
    assert reopened.status_code == 200


async def test_after_a_failed_rollback_the_dump_from_before_the_first_restore_is_offered(
    h: Harness, monkeypatch
) -> None:
    """The failed rollback's own dump holds the half restore."""
    h.reapply_failures = 2
    assert (await h.restore(await _staged(h))).status_code == 500
    (first,) = h.dumps()
    async with _portal(h, monkeypatch) as client:
        h.reapply_failures = 2
        failed = await _roll_back(client, first)
        (second,) = set(h.dumps()) - {first}
        read = await _read(client)
        listed = (await client.get("/api/backup/restores")).json()["restores"]
        rolled_back = await _roll_back(client, first)

    assert failed.status_code == 500 and first in failed.json()["detail"]
    assert read.status_code == 503 and first in read.json()["detail"]
    assert [(e["pre_restore_dump"], e["rollback"]) for e in listed] == [
        (second, False), (first, True),
    ]
    assert rolled_back.status_code == 200, rolled_back.text


async def test_the_dump_to_roll_back_to_stays_listed_after_ten_later_entries(
    h: Harness, monkeypatch
) -> None:
    h.reapply_failures = 2
    assert (await h.restore(await _staged(h))).status_code == 500
    (first,) = h.dumps()
    for n in range(10):
        backup._journal({"id": f"later-{n}", "event": "failed", "database_changed": True})
    async with _portal(h, monkeypatch) as client:
        listed = (await client.get("/api/backup/restores")).json()["restores"]

    assert len(listed) == 11
    assert (listed[-1]["pre_restore_dump"], listed[-1]["rollback"]) == (first, True)


@pytest.mark.parametrize(
    ("entry", "named"),
    [({}, "the newest pre-restore dump"), ({"pre_restore_dump": "pre-restore-gone.dump"}, "pre-restore-gone.dump")],
    ids=["no dump named", "dump gone"],
)
async def test_with_no_kept_dump_to_roll_back_to_the_hold_names_the_one_to_restore_by_hand(
    h: Harness, monkeypatch, entry: dict, named: str
) -> None:
    backup._journal({"id": "cut", "event": "started", **entry})
    async with _portal(h, monkeypatch) as client:
        read = await _read(client)
        listed = (await client.get("/api/backup/restores")).json()["restores"]

    assert read.status_code == 503
    assert f"Restore {named} from the tigerduck_portal_pre_restore volume by hand" in read.json()["detail"]
    assert [e["rollback"] for e in listed] == [False]


async def test_an_unreadable_journal_holds_every_request_but_the_status_read_with_its_reason(
    h: Harness, monkeypatch
) -> None:
    (h.dir / "journal.jsonl").mkdir(parents=True)
    async with _portal(h, monkeypatch) as client:
        read = await _read(client)
        status = await client.get("/api/backup/restores")

    for r in (read, status):
        assert r.status_code == 503
        assert r.json()["detail"].startswith("The restore journal is not readable: ")


async def test_a_follow_up_that_fails_once_is_tried_again_outside_the_pools_timeout(
    h: Harness,
) -> None:
    h.reapply_failures = 1

    r = await h.restore(await _staged(h))

    assert r.status_code == 200, r.text
    assert h.calls[-4:] == ["reapply", "reapply", "replay deletions", "audit:backup.import"]
    assert h.journal()[-1]["event"] == "restored"
    # The pool's is 15 s.
    assert len(h.timeouts) == 2 and min(h.timeouts) > 15


@pytest.mark.parametrize("failures", [1, 2])
async def test_a_finished_restore_whose_line_cannot_be_written_asks_for_no_rollback(
    h: Harness, monkeypatch, failures: int
) -> None:
    append = backup.append_lines
    left = failures

    def append_failing(path, entries, mode):
        nonlocal left
        if entries[0]["event"] == "restored" and left:
            left -= 1
            raise OSError("No space left on device")
        append(path, entries, mode)

    monkeypatch.setattr(backup, "append_lines", append_failing)

    r = await h.restore(await _staged(h))

    assert r.status_code == 200
    assert backup._unfinished() == []
    if failures == 1:
        assert r.json()["journal_error"] is None
        assert h.journal()[-1]["event"] == "restored"
    else:
        assert "No space left on device" in r.json()["journal_error"]
        assert '"event": "restored"' in r.json()["journal_error"]
        assert h.journal()[-1]["event"] == "started"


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


async def test_the_portal_starts_when_its_deletion_log_cannot_be_brought_up_to_date(
    monkeypatch, caplog
) -> None:
    from app import main

    class Unreachable:
        def acquire(self):
            raise OSError("database unreachable")

    async def open_pool(app):
        app.state.pool = Unreachable()

    async def close_pool(app):
        pass

    monkeypatch.setattr(main, "open_pool", open_pool)
    monkeypatch.setattr(main, "close_pool", close_pool)

    async with main.lifespan(FastAPI()):
        pass

    assert "account deletion log not reconciled" in caplog.text


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes a read-only folder")
async def test_a_restore_needs_a_deletion_log_it_can_write(h: Harness) -> None:
    stage_id = await _staged(h)
    restore_db.DELETIONS_LOG.parent.chmod(0o500)
    try:
        r = await h.restore(stage_id)
    finally:
        restore_db.DELETIONS_LOG.parent.chmod(0o700)

    assert r.status_code == 503
    assert r.json()["detail"] == "The account deletion log is not writable"
    assert h.calls == []


async def test_a_restore_needs_the_deletion_log(h: Harness) -> None:
    stage_id = await _staged(h)
    restore_db.DELETIONS_LOG.parent.rmdir()

    r = await h.restore(stage_id)

    assert r.status_code == 503
    assert h.calls == []


async def test_the_journal_timer_waits_out_a_restore_and_holds_its_lock_for_a_round(monkeypatch) -> None:
    rounds: list[bool] = []

    async def journal(pool) -> None:
        rounds.append(restore_db.RESTORE_LOCK.locked())

    monkeypatch.setattr(restore_db, "journal_deletions", journal)
    monkeypatch.setattr(restore_db, "JOURNAL_EVERY_S", 0)

    async with backup._RESTORE_LOCK:
        timer = asyncio.create_task(restore_db.journal_on_a_timer(None))
        for _ in range(20):
            await asyncio.sleep(0)
        during_the_restore = list(rounds)
    while not rounds:
        await asyncio.sleep(0)
    timer.cancel()

    assert during_the_restore == []
    assert all(rounds)
