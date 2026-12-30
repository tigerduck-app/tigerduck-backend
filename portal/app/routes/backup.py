"""Backup export and restore.

Export streams a freshly built .tar.gz: the dump and a manifest naming the
environment and schema revision it came from. Restore takes two steps.
Staging unpacks a portal export, or links a kept pre-restore dump, and checks
its manifest: the same environment and an Alembic revision the backend's
migrations hold, so `alembic upgrade head` can start from it, and a dump at
that revision. The restore then runs only while nothing else writes: the
backend container (with its scheduler and workers) stopped, no other database
session busy, and the portal's other requests held. It drops the live tables
the dump lacks, which the upgrade makes again. The portal never stops or
starts the backend itself; the operator does, from the host.

A restore first dumps the live database into PRE_RESTORE_DIR (a named
volume), with the dump's manifest beside it, so it can be restored the same
way. Each restore is journaled in that volume: the database it replaces holds
the audit log. Afterwards it puts back the audit rows the restored dump
predates and deletes the accounts the deletion log names, in the transaction
that writes its own audit row. The backend, as it starts, deletes them again
and starts the retention purges (`server/auth/deletions.py`,
`server/scheduler/runtime.py`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, StringConstraints
from starlette.background import BackgroundTask

from ..audit import audit
from ..db import APP_NAME, get_pool, own_transaction
from ..restore import (
    append_lines,
    audit_since,
    drop_objects,
    dump_objects,
    dump_revision,
    KEPT_TABLES,
    keep_flags,
    keep_moderation,
    known_revisions,
    live_flags,
    live_moderation,
    live_objects,
    reapply,
    RESTORE_LOCK,
    reconcile_deletions,
    reconcile_endings,
    replay_deletions,
    replay_endings,
    require_deletion_log,
    writers,
)
from ..status import live_revision

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/backup")

# 2 adds alembic_revision.
BUNDLE_VERSION = 2
STAMP = "%Y%m%dT%H%M%SZ"

PRE_RESTORE_DIR = Path("/var/lib/tigerduck-portal/pre-restore")
PRE_RESTORE_KEEP = 5
# One restore or staging at a time: two would race on the live database, the
# staged slot and the pruning.
_RESTORE_LOCK = RESTORE_LOCK
# Set while a restore runs, for `hold_requests_during_restore`.
_RESTORING = asyncio.Event()
# Restores that finished but whose "restored" line could not be journaled.
_FINISHED: set[str] = set()
# Per statement: a reapply over a year of audit rows, or the cascade through a
# large account, can outlast the pool's 15 s.
_FOLLOW_UP_TIMEOUT_S = 300.0


class RestoreRequest(BaseModel):
    id: str
    reason: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\r\n]+$"),
    ]


class RollbackRequest(BaseModel):
    dump: str


def _pg_env(database_url: str) -> tuple[list[str], dict[str, str]]:
    """Translate `postgresql+asyncpg://user:pw@host:port/db` into the
    args + env that pg_dump / pg_restore want.

    Merges PGPASSWORD into the host environment so the child keeps
    PATH/LANG/etc. — passing `{"PGPASSWORD": ...}` alone would strip
    everything else libpq / locale setup might depend on.
    """
    cleaned = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlparse(cleaned)
    if not parsed.hostname:
        raise HTTPException(500, "TIGERDUCK_DATABASE_URL is malformed")
    args = [
        "-h", parsed.hostname,
        "-p", str(parsed.port or 5432),
        "-U", parsed.username or "tigerduck",
        "-d", (parsed.path or "/tigerduck").lstrip("/"),
    ]
    env = {**os.environ, "PGPASSWORD": parsed.password or "", "PGAPPNAME": APP_NAME}
    return args, env


def _redacted(stderr: bytes, limit: int = 500) -> str:
    """A tool's errors without their DETAIL lines, which can quote a row."""
    lines = stderr.decode(errors="replace").splitlines()
    return "\n".join(line for line in lines if "DETAIL:" not in line)[:limit]


async def _pg_dump(database_url: str, out_path: Path) -> None:
    pg_args, pg_env = _pg_env(database_url)
    with out_path.open("wb") as fh:
        proc = await asyncio.create_subprocess_exec(
            "pg_dump", *pg_args, "--format=custom", "--no-owner",
            env=pg_env,
            stdout=fh,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise HTTPException(500, f"pg_dump failed: {_redacted(stderr)}")


async def _read_dump(database_url: str, dump: Path, *args: str) -> str:
    """What `pg_restore *args dump` prints; refuses a dump it cannot read."""
    _, pg_env = _pg_env(database_url)
    proc = await asyncio.create_subprocess_exec(
        "pg_restore", *args, str(dump),
        env=pg_env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise HTTPException(400, f"The dump is not readable: {_redacted(stderr, 300)}")
    return stdout.decode(errors="replace")


async def _dump_revision(database_url: str, dump: Path) -> str | None:
    """The schema revision the dump itself holds, which its manifest names."""
    data = await _read_dump(
        database_url, dump, "--data-only", "--table=alembic_version", "--file=-"
    )
    return dump_revision(data)


def _manifest(env: str, revision: str | None, stamp: str) -> dict:
    return {
        "version": BUNDLE_VERSION,
        "exported_at": stamp,
        "backend_env": env,
        "alembic_revision": revision,
    }


def _exported_at(manifest: dict) -> datetime:
    try:
        return datetime.strptime(manifest["exported_at"], STAMP).replace(tzinfo=UTC)
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "The manifest has no valid export time") from None


def _check_manifest(manifest: object, env: str) -> None:
    if not isinstance(manifest, dict):
        raise HTTPException(400, "manifest.json is not an object")
    version = manifest.get("version")
    if not isinstance(version, int):
        raise HTTPException(400, "The manifest has no bundle version")
    if version > BUNDLE_VERSION:
        raise HTTPException(
            400,
            f"bundle version {version} is newer than this portal "
            f"(supports up to {BUNDLE_VERSION}). Upgrade the portal first.",
        )
    source_env = manifest.get("backend_env")
    if source_env != env:
        raise HTTPException(400, f"The export is from {source_env}; this portal runs {env}")
    revision = manifest.get("alembic_revision")
    if not isinstance(revision, str) or not revision:
        raise HTTPException(400, "The manifest names no schema revision. Export it again.")
    if revision not in known_revisions():
        raise HTTPException(400, f"Schema revision {revision} is not in this backend's migrations")
    _exported_at(manifest)


async def _require_no_writers(conn) -> None:
    blockers = await writers(conn)
    if blockers:
        raise HTTPException(409, f"Writers still running. {'; '.join(blockers)}")


async def _extra_objects(conn, stage: dict) -> set[tuple[str, str]]:
    """The live tables and views the staged dump lacks, which the restore drops."""
    return await live_objects(conn) - {tuple(o) for o in stage["objects"]} - KEPT_TABLES


def _unfinished() -> list[dict]:
    """The restores since the last finished one that may have replaced the
    database without finishing their follow-up, newest first. A failure that
    left the database as it was changes nothing, so it is skipped. Only a
    rollback to one of their pre-restore dumps is safe: the audit rows they
    would carry are gone from the live database."""
    chain = []
    for entry in _restores():
        if entry.get("event") == "restored" or entry["id"] in _FINISHED:
            break
        if entry.get("event") == "failed" and not entry.get("database_changed"):
            continue
        chain.append(entry)
    return chain


def _offered(chain: list[dict], env: str) -> str | None:
    """The dump the Backup page offers to roll `chain` back to: the one taken
    before its first restore, or the next one when that cannot be restored."""
    dumps = (e.get("pre_restore_dump") for e in reversed(chain))
    return next((d for d in dumps if d and _can_roll_back(d, env)), None)


def _roll_back_first(chain: list[dict], env: str) -> str:
    offered = _offered(chain, env)
    if offered:
        return f"The last restore did not finish. Roll back to {offered} first."
    named = next((e["pre_restore_dump"] for e in reversed(chain) if e.get("pre_restore_dump")), None)
    return (
        f"The last restore did not finish and no kept dump can roll it back. Restore "
        f"{named or 'the newest pre-restore dump'} from the tigerduck_portal_pre_restore "
        f"volume by hand, as MIGRATE.md says."
    )


def _require_finished(source: str, env: str) -> list[dict]:
    """The unfinished restores; raises unless `source` rolls them back."""
    chain = _unfinished()
    if chain and source not in {e.get("pre_restore_dump") for e in chain}:
        raise HTTPException(409, _roll_back_first(chain, env))
    return chain


_STATUS_READ = ("GET", f"{router.prefix}/restores")
# All an unfinished restore lets through besides the status read.
_ROLLBACK_REQUESTS = frozenset({
    ("POST", f"{router.prefix}/stage-rollback"),
    ("POST", f"{router.prefix}/restore"),
})


async def hold_requests_during_restore(request: Request, call_next):
    """HTTP middleware, inside the Access check. A portal write during a
    restore, or the audit row a read writes, would land in the database being
    replaced and be lost. After a restore that may have replaced the database
    without finishing, it may hold accounts deleted since the export, so only
    the rollback runs until one succeeds."""
    key = (request.method, request.url.path)
    if not key[1].startswith("/api/") or key == _STATUS_READ:
        return await call_next(request)
    if _RESTORING.is_set():
        return JSONResponse({"detail": "A restore is running"}, status_code=503)
    if key not in _ROLLBACK_REQUESTS:
        try:
            chain = _unfinished()
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        if chain:
            env = request.app.state.settings.env
            return JSONResponse({"detail": _roll_back_first(chain, env)}, status_code=503)
    return await call_next(request)


async def _pre_restore_dump(database_url: str, env: str) -> Path:
    """Dump the live database, with its manifest, before a restore replaces it."""
    stamp = datetime.now(UTC).strftime(STAMP)
    path: Path | None = None
    try:
        PRE_RESTORE_DIR.mkdir(parents=True, exist_ok=True)
        # A new file of its own, mode 600: it holds every account's data.
        fd, name = tempfile.mkstemp(
            prefix=f"pre-restore-{stamp}-", suffix=".dump", dir=PRE_RESTORE_DIR
        )
        os.close(fd)
        path = Path(name)
        await _pg_dump(database_url, path)
        revision = await _dump_revision(database_url, path)
        path.with_suffix(".json").write_text(json.dumps(_manifest(env, revision, stamp)))
    except (HTTPException, OSError) as exc:
        if path is not None:
            path.unlink(missing_ok=True)
            path.with_suffix(".json").unlink(missing_ok=True)
        reason = exc.detail if isinstance(exc, HTTPException) else str(exc)
        raise HTTPException(
            500, f"pre-restore backup failed, nothing was restored: {reason}"
        ) from None
    return path


def _prune(kept: Path) -> None:
    """Keeps `kept` and the newest others with a manifest, PRE_RESTORE_KEEP in all.
    Names sort by time; `kept` stays whatever its name, in case the clock moved
    back. A dump without a manifest is left to the operator."""
    older = sorted(
        p for p in PRE_RESTORE_DIR.glob("pre-restore-*.dump")
        if p != kept and p.with_suffix(".json").is_file()
    )
    for old in older[: max(len(older) - PRE_RESTORE_KEEP + 1, 0)]:
        old.unlink(missing_ok=True)
        old.with_suffix(".json").unlink(missing_ok=True)


async def _pg_restore(database_url: str, dump_path: Path) -> None:
    pg_args, pg_env = _pg_env(database_url)
    # Named apart from the portal: a restore that outlives its request counts
    # as a writer to the next one.
    pg_env["PGAPPNAME"] = f"{APP_NAME} restore"
    # Positional file path (not stdin) keeps the dump out of
    # Python memory and gives pg_restore clearer error output
    # when the format is wrong.
    proc = await asyncio.create_subprocess_exec(
        # --single-transaction makes the restore all-or-nothing: a
        # failure part-way rolls back instead of leaving the live
        # schema half dropped.
        "pg_restore", *pg_args, "--clean", "--if-exists", "--no-owner",
        "--single-transaction",
        str(dump_path),
        env=pg_env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        # Earlier soft-fail logic grepped stderr for "ERROR" and
        # missed bad-format uploads (pg_restore writes lowercase
        # "error:") — treat any non-zero exit as failure.
        raise HTTPException(500, f"pg_restore failed, nothing was restored: {_redacted(stderr)}")


def _journal_path() -> Path:
    return PRE_RESTORE_DIR / "journal.jsonl"


def _journal(entry: dict) -> None:
    PRE_RESTORE_DIR.mkdir(parents=True, exist_ok=True)
    # Mode 600: it names operators.
    append_lines(_journal_path(), [{**entry, "at": datetime.now(UTC).isoformat()}], 0o600)


def _journal_restored(entry: dict) -> str | None:
    """Journals a finished restore, trying twice; says what to do when it cannot."""
    for _ in range(2):
        try:
            _journal(entry)
            return None
        except OSError as exc:
            error = exc
    logger.error("finished restore %s not journaled: %s", entry["id"], error)
    # Until the portal restarts; the line written by hand keeps it after.
    _FINISHED.add(entry["id"])
    line = json.dumps({"id": entry["id"], "event": "restored"})
    return (
        f"The restore finished, but the journal could not be written: {error}. "
        f"Add {line} to journal.jsonl in the tigerduck_portal_pre_restore volume "
        f"before the portal restarts."
    )


_LISTED = 10


def _restores() -> list[dict]:
    """Every restore in the journal, newest first."""
    try:
        lines = _journal_path().read_text().splitlines()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise HTTPException(503, f"The restore journal is not readable: {exc}") from None
    merged: dict[str, dict] = {}
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            # A blank line, or one a killed portal left unfinished.
            continue
        if isinstance(entry, dict) and "id" in entry:
            merged.setdefault(entry["id"], {}).update(entry)
    return list(merged.values())[::-1]


def _kept(name: str, env: str) -> tuple[Path, dict]:
    """A kept pre-restore dump and its manifest; raises why it cannot be restored."""
    dump = next((p for p in PRE_RESTORE_DIR.glob("pre-restore-*.dump") if p.name == name), None)
    try:
        manifest = json.loads(dump.with_suffix(".json").read_text()) if dump else None
    except (OSError, ValueError):
        manifest = None
    if manifest is None:
        raise HTTPException(404, "This pre-restore dump is no longer kept")
    try:
        _check_manifest(manifest, env)
    except HTTPException as exc:
        raise HTTPException(409, f"This pre-restore dump cannot be restored: {exc.detail}") from None
    return dump, manifest


def _can_roll_back(name: str, env: str) -> bool:
    try:
        _kept(name, env)
    except HTTPException:
        return False
    return True


def _staged_root() -> Path:
    return PRE_RESTORE_DIR / "staged"


def _new_slot() -> Path:
    """A fresh staging folder; staging again drops whatever was staged before."""
    shutil.rmtree(_staged_root(), ignore_errors=True)
    slot = _staged_root() / secrets.token_hex(16)
    slot.mkdir(parents=True, mode=0o700)
    return slot


async def _finish_stage(request: Request, slot: Path, source: str, manifest: dict) -> dict:
    """Records what `slot` holds, once its dump reads, holds the audit log a
    restore writes to, and is at the revision its manifest names."""
    database_url = request.app.state.settings.database_url
    dump = slot / "postgres.dump"
    objects = dump_objects(await _read_dump(database_url, dump, "--list"))
    if ("TABLE", "admin_audit_log") not in objects:
        raise HTTPException(400, "The dump has no admin_audit_log table")
    revision = await _dump_revision(database_url, dump)
    if revision != manifest["alembic_revision"]:
        raise HTTPException(
            400,
            f"The dump is at schema revision {revision}; "
            f"its manifest names {manifest['alembic_revision']}",
        )
    stage = {"source": source, "manifest": manifest, "objects": sorted(objects)}
    (slot / "stage.json").write_text(json.dumps(stage))
    return stage


def _read_stage(stage_id: str) -> tuple[Path, dict]:
    slot = _staged_root() / stage_id
    if not re.fullmatch(r"[0-9a-f]{32}", stage_id) or not (slot / "stage.json").is_file():
        raise HTTPException(404, "Nothing is staged under this id. Choose the file again.")
    return slot, json.loads((slot / "stage.json").read_text())


def _unpack(archive: Path, into: Path) -> Path:
    """The export's folder inside the archive."""
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            tar.extractall(into, filter="data")
    except (tarfile.TarError, EOFError) as exc:
        raise HTTPException(400, f"could not read .tar.gz: {exc}") from None
    # Sorted so the choice is deterministic, and macOS Archive Utility's
    # __MACOSX/ folder is ignored.
    roots = sorted(p for p in into.iterdir() if p.is_dir() and p.name != "__MACOSX")
    content = next((r for r in roots if (r / "postgres.dump").exists()), roots[0] if roots else None)
    if content is None:
        raise HTTPException(400, "tar contains no directory")
    return content


async def _preview(request: Request, slot: Path, stage: dict) -> dict:
    settings = request.app.state.settings
    manifest = stage["manifest"]
    async with get_pool(request).acquire() as conn:
        before = await live_revision(conn)
        blockers = await writers(conn)
        dropped = await _extra_objects(conn, stage)
    return {
        "id": slot.name,
        "source": stage["source"],
        "before": {"env": settings.env, "revision": before},
        "after": {
            "env": manifest["backend_env"],
            "revision": manifest["alembic_revision"],
            "exported_at": _exported_at(manifest).isoformat(),
        },
        "dropped": sorted(name for _, name in dropped),
        "blockers": blockers,
    }


@router.post("/export")
async def export_bundle(request: Request) -> FileResponse:
    """Build the archive on disk in a temp dir, stream it, then let a
    BackgroundTask reap the dir after the response flushes — keeps peak
    memory bounded by an OS pipe buffer rather than the dump size.
    """
    settings = request.app.state.settings
    stamp = datetime.now(UTC).strftime(STAMP)
    bundle_name = f"tigerduck-export-{stamp}"

    # mkdtemp (not TemporaryDirectory) so the directory outlives this
    # function — FileResponse streams from disk after we return.
    workdir = Path(tempfile.mkdtemp(prefix="tigerduck-export-"))
    cleanup = BackgroundTask(shutil.rmtree, str(workdir), ignore_errors=True)
    try:
        staging = workdir / bundle_name
        staging.mkdir()

        await _pg_dump(settings.database_url, staging / "postgres.dump")
        revision = await _dump_revision(settings.database_url, staging / "postgres.dump")
        manifest = _manifest(settings.env, revision, stamp)
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2))

        tar_path = workdir / f"{bundle_name}.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tar:
            tar.add(staging, arcname=bundle_name)
        async with get_pool(request).acquire() as conn:
            await audit(conn, request, "backup.export")
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        raise

    return FileResponse(
        tar_path,
        media_type="application/gzip",
        filename=f"{bundle_name}.tar.gz",
        background=cleanup,
    )


@router.post("/stage")
async def stage_upload(request: Request, file: UploadFile) -> JSONResponse:
    """Unpack a portal export and check its manifest; restores nothing."""
    settings = request.app.state.settings
    source = file.filename or ""
    if not source.lower().endswith((".tar.gz", ".tgz")):
        raise HTTPException(400, "Choose a portal export (.tar.gz). A bare dump has no manifest.")
    if _RESTORE_LOCK.locked():
        raise HTTPException(409, "another restore is running")
    async with _RESTORE_LOCK:
        _require_finished(source, settings.env)
        slot = _new_slot()
        archive = slot / "upload.tar.gz"
        try:
            # Streamed to disk so a multi-GB dump doesn't have to fit in the heap.
            with archive.open("wb") as fh:
                shutil.copyfileobj(file.file, fh)
            if archive.stat().st_size == 0:
                raise HTTPException(400, "empty upload")
            content = _unpack(archive, slot / "unpacked")
            try:
                manifest = json.loads((content / "manifest.json").read_text())
            except FileNotFoundError:
                raise HTTPException(400, "The export has no manifest.json") from None
            except ValueError:
                raise HTTPException(400, "manifest.json is not valid JSON") from None
            _check_manifest(manifest, settings.env)
            if not (content / "postgres.dump").is_file():
                raise HTTPException(400, "no postgres.dump in upload")
            (content / "postgres.dump").rename(slot / "postgres.dump")
            stage = await _finish_stage(request, slot, source, manifest)
        except BaseException:
            shutil.rmtree(slot, ignore_errors=True)
            raise
        archive.unlink(missing_ok=True)
        shutil.rmtree(slot / "unpacked", ignore_errors=True)
    return JSONResponse(await _preview(request, slot, stage))


@router.post("/stage-rollback")
async def stage_rollback(body: RollbackRequest, request: Request) -> JSONResponse:
    """Stage a kept pre-restore dump, to restore what a restore replaced."""
    if _RESTORE_LOCK.locked():
        raise HTTPException(409, "another restore is running")
    async with _RESTORE_LOCK:
        _require_finished(body.dump, request.app.state.settings.env)
        # Under the lock: a restore prunes the kept dumps.
        dump, manifest = _kept(body.dump, request.app.state.settings.env)
        slot = _new_slot()
        try:
            # A hard link: pruning the kept dump cannot take the staged copy with it.
            os.link(dump, slot / "postgres.dump")
            stage = await _finish_stage(request, slot, dump.name, manifest)
        except BaseException:
            shutil.rmtree(slot, ignore_errors=True)
            raise
    return JSONResponse(await _preview(request, slot, stage))


@router.post("/restore")
async def restore(body: RestoreRequest, request: Request) -> JSONResponse:
    """Restore what is staged under `id` over the live database.

    The backend is left stopped; the response asks the operator to start it.
    """
    settings = request.app.state.settings
    pool = get_pool(request)
    require_deletion_log()
    if _RESTORE_LOCK.locked():
        raise HTTPException(409, "another restore is running")
    async with _RESTORE_LOCK:
        _RESTORING.set()
        try:
            slot, stage = _read_stage(body.id)
            manifest = stage["manifest"]
            exported_at = _exported_at(manifest)
            _check_manifest(manifest, settings.env)
            chain = _require_finished(stage["source"], settings.env)
            async with pool.acquire() as conn:
                await _require_no_writers(conn)
                before = await live_revision(conn)
            pre_restore = await _pre_restore_dump(settings.database_url, settings.env)
            restore_id = secrets.token_hex(8)
            _journal({
                "id": restore_id,
                "event": "started",
                "actor": request.state.actor,
                "reason": body.reason,
                "source": stage["source"],
                "env": settings.env,
                "revision_before": before,
                "revision_after": manifest["alembic_revision"],
                "exported_at": manifest["exported_at"],
                "pre_restore_dump": pre_restore.name,
            })
            # A rollback inside a chain of unfinished restores goes back past all of them.
            back_to = (_offered(chain, settings.env) if chain else None) or pre_restore.name
            changed = False
            dropped: list[str] = []
            try:
                # Again: a writer may have started during the dump. Read last, so
                # nothing the portal audits or deletes meanwhile is lost.
                async with pool.acquire() as conn:
                    await _require_no_writers(conn)
                    await reconcile_deletions(conn)
                    await reconcile_endings(conn)
                    carried = await audit_since(conn, exported_at)
                    # After a restore that did not finish, the live flags are its dump's.
                    flags = [] if chain else await live_flags(conn)
                    moderation = {} if chain else await live_moderation(conn)
                    extra = await _extra_objects(conn, stage)
                    if extra:
                        changed = True
                        await drop_objects(conn, extra)
                        dropped = sorted(name for _, name in extra)
                changed = True
                try:
                    await _pg_restore(settings.database_url, slot / "postgres.dump")
                except HTTPException:
                    if dropped:
                        raise HTTPException(
                            500,
                            f"pg_restore failed after dropping {', '.join(dropped)}. "
                            f"Keep the backend stopped and roll back to {back_to}.",
                        ) from None
                    # A non-zero exit: its single transaction rolled back.
                    changed = False
                    raise
                # Their prepared statements name the tables the restore replaced.
                await pool.expire_connections()
                # One transaction, tried twice: a failed attempt leaves nothing behind.
                for attempt in (1, 2):
                    try:
                        async with own_transaction(settings.database_url, _FOLLOW_UP_TIMEOUT_S) as conn:
                            rows = await reapply(conn, carried, exported_at)
                            await keep_flags(conn, flags)
                            removed = await replay_deletions(conn)
                            await keep_moderation(conn, moderation)
                            ended = await replay_endings(conn)
                            await audit(
                                conn, request, "backup.import",
                                reason=body.reason,
                                source=stage["source"],
                                revision_before=before,
                                revision_after=manifest["alembic_revision"],
                                pre_restore_dump=pre_restore.name,
                                carried_audit_rows=rows,
                                dropped=dropped,
                                removed_accounts=len(removed),
                                ended_pen_pal_pairings=ended,
                            )
                        break
                    except Exception as exc:
                        logger.exception("restore follow-up attempt %d failed", attempt)
                        if attempt == 2:
                            raise HTTPException(
                                500,
                                f"Restored, but the audit rows and deleted accounts were not "
                                f"reapplied: {exc}. "
                                f"Keep the backend stopped and roll back to {back_to}.",
                            ) from None
            except BaseException as exc:
                if not changed:
                    # The database is as the dump left it; keep the older rollback points.
                    pre_restore.unlink(missing_ok=True)
                    pre_restore.with_suffix(".json").unlink(missing_ok=True)
                error = exc.detail if isinstance(exc, HTTPException) else repr(exc)
                _journal({
                    "id": restore_id, "event": "failed", "error": error,
                    "database_changed": changed, "dropped": dropped,
                })
                raise
            journal_error = _journal_restored({
                "id": restore_id,
                "event": "restored",
                "carried_audit_rows": rows,
                "removed_accounts": removed,
                "dropped": dropped,
            })
            try:
                # Only now: a failed attempt costs no older rollback point.
                _prune(pre_restore)
            except OSError:
                logger.exception("pre-restore dumps not pruned")
            shutil.rmtree(slot, ignore_errors=True)
            return JSONResponse(
                {
                    "ok": True,
                    "imported_at": datetime.now(UTC).isoformat(),
                    "pre_restore_dump": pre_restore.name,
                    "journal_error": journal_error,
                }
            )
        finally:
            _RESTORING.clear()


@router.get("/restores")
async def list_restores(request: Request) -> JSONResponse:
    """The journal's latest restores, newest first."""
    env = request.app.state.settings.env
    chain = _unfinished()
    offered = _offered(chain, env)

    def rollback(dump: str | None) -> bool:
        # While a restore is unfinished, only the dump the hold names.
        if chain:
            return offered is not None and dump == offered
        return _can_roll_back(dump or "", env)

    entries = _restores()
    shown = entries[:_LISTED]
    # The only way out of a hold stays listed however many entries came after it.
    if offered and all(e.get("pre_restore_dump") != offered for e in shown):
        shown += [next(e for e in entries if e.get("pre_restore_dump") == offered)]
    restores = [{**r, "rollback": rollback(r.get("pre_restore_dump"))} for r in shown]
    return JSONResponse({"restores": restores})
