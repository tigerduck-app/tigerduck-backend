"""deploy/backup/tigerduck-backup.sh, run against stub rclone, gpg, docker, restic and df.

No test reaches R2, a database or Docker: the stubs on PATH log how they
were called, and STUB_FAIL makes one step fail. What matters is that the
script refuses to run half configured, that no secret ever lands on a
command line, and that every outcome of a backup or drill is recorded.
"""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "backup" / "tigerduck-backup.sh"

SECRET = "s3cr3t-access-value"
PASSPHRASE = "correct horse battery staple"
SETTINGS = {
    "TIGERDUCK_BACKUP_S3_ENDPOINT": "https://r2.invalid",
    "TIGERDUCK_BACKUP_S3_BUCKET": '"tigerduck-backups"',
    "TIGERDUCK_BACKUP_S3_ACCESS_KEY_ID": "'key-id'",
    "TIGERDUCK_BACKUP_S3_SECRET_ACCESS_KEY": SECRET,
    "TIGERDUCK_BACKUP_PASSPHRASE": PASSPHRASE,
}

NEWEST = "tigerduck-20260102T000000Z.dump.gpg"

STUBS = {
    # Logs argv and whether the remote came through the environment; lists
    # two backups, newest last once sorted; a download writes the file.
    "rclone": """#!/bin/bash
echo "argv: $*" >> "$STUB_LOG"
echo "env secret: ${RCLONE_CONFIG_TIGERDUCK_R2_SECRET_ACCESS_KEY:-}" >> "$STUB_LOG.env"
case "$4" in
    lsf) printf '%s\\n' tigerduck-20260102T000000Z.dump.gpg tigerduck-20260101T000000Z.dump.gpg ;;
    copyto)
        case "$5" in tigerduck_r2:*) echo encrypted > "$6" ;; esac
        case "$6" in tigerduck_r2:*) if [ "${STUB_FAIL:-}" = upload ]; then exit 1; fi ;; esac ;;
    delete) if [ "${STUB_FAIL:-}" = prune ]; then exit 1; fi ;;
    # The bucket grows by STUB_SNAPSHOT_BYTES for each R2 database snapshot
    # taken and STUB_LOG_BYTES for each deletion log, and shrinks by 1 GB for
    # each time restic forgot; STUB_R2_OUTSIDE of it is outside the restic
    # repository, STUB_R2_FULL under full/.
    size)
        forgot=$(grep -c -- "--keep-last" "$STUB_LOG" || true)
        taken=$(grep -c '^database$' "$STUB_LOG.r2" 2>/dev/null || true)
        logs=$(grep -c '^deletions$' "$STUB_LOG.r2" 2>/dev/null || true)
        bytes=$(( ${STUB_R2_BYTES:-1000} + ${taken:-0} * ${STUB_SNAPSHOT_BYTES:-0} + ${logs:-0} * ${STUB_LOG_BYTES:-0} - forgot * 1000000000 ))
        case "$6" in
            */restic) bytes=$(( bytes - ${STUB_R2_OUTSIDE:-0} )) ;;
            */full) bytes=${STUB_R2_FULL:-0} ;;
        esac
        case "${STUB_SIZE_FORMAT:-}" in
            spaced) printf '{\\n  "count": 7,\\n  "bytes": %s ,\\n  "sizeless": 0\\n}\\n' "$bytes" ;;
            split) printf '{\\n  "count":\\n    7,\\n  "bytes":\\n    %s,\\n  "sizeless": 0\\n}\\n' "$bytes" ;;
            unit) printf '{"count":7,"bytes":"%s B","sizeless":0}\\n' "$bytes" ;;
            *) printf '{"count":7,"bytes":%s,"sizeless":0}\\n' "$bytes" ;;
        esac ;;
esac
""",
    # Logs argv, the passphrase from fd 3 and what --symmetric read on
    # stdin; writes --output, or the decrypted dump to stdout.
    "gpg": """#!/bin/bash
echo "argv: $*" >> "$STUB_LOG"
read -r passphrase <&3
echo "fd 3 passphrase: $passphrase" >> "$STUB_LOG.env"
case " $* " in
    *" --symmetric "*) echo "stdin: $(cat)" >> "$STUB_LOG.env" ;;
esac
case " $* " in
    *" --output "*)
        while [ "$#" -gt 0 ]; do
            if [ "$1" = --output ]; then echo encrypted > "$2"; fi
            shift
        done ;;
    *" --decrypt "*)
        if [ "${STUB_FAIL:-}" = decrypt ]; then exit 2; fi
        echo PGDMP-decrypted ;;
esac
""",
    # The live database and the drill container: pg_dump writes a dump,
    # pg_restore and the recording psql read stdin, drill queries answer.
    "docker": """#!/bin/bash
echo "argv: $*" >> "$STUB_LOG"
case "$*" in
    "ps -aq"*) echo orphan123 ;;
    *"df -Pk"*) printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\nvol 0 0 %s 0%% /data\\n' "${STUB_DB_FREE_KB:-104857600}" ;;
    *pg_dump*--format=plain*)
        if [ "${STUB_FAIL:-}" = pg_dump ]; then exit 1; fi
        echo PLAIN ;;
    *pg_dump*) echo PGDMP ;;
    "volume ls -q"*)
        if [ "${STUB_FAIL:-}" != volume ]; then echo tigerduck_tigerduck_account_deletions; fi ;;
    # The deletion log, read in a container of its own: its last argument
    # runs against a folder standing in for the volume. The portal starts
    # each write with a newline. STUB_DELETIONS=missing: no file yet, or
    # given: the one the test wrote.
    *":/deletions:ro"*)
        if [ "${STUB_FAIL:-}" = deletions ]; then exit 1; fi
        dir="$STUB_LOG.deletions"
        mkdir -p "$dir"
        case "${STUB_DELETIONS:-}" in
            missing | given) ;;
            # Lost after the first read: a second read would find none.
            vanishing)
                if [ ! -e "$dir/.read" ]; then
                    printf '\\n{"user_id": "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1", "at": "2026-11-30T00:00:00+00:00"}\\n{"user_id":"u1"}\\n' > "$dir/deletions.jsonl"
                    touch "$dir/.read"
                else
                    rm -f "$dir/deletions.jsonl"
                fi ;;
            # Without the entry the repository's last deletion log holds.
            lost) printf '\\n{"user_id":"u1"}\\n' > "$dir/deletions.jsonl" ;;
            *) printf '\\n{"user_id": "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1", "at": "2026-11-30T00:00:00+00:00"}\\n{"user_id":"u1"}\\n' > "$dir/deletions.jsonl" ;;
        esac
        for script; do :; done
        (cd "$dir" && sh -c "${script//\\/deletions\\//./}") ;;
    # The backend, stopped.
    *tigerduck-internal*) exit 1 ;;
    *pg_restore*)
        echo "restore stdin: $(cat)" >> "$STUB_LOG.env"
        if [ "${STUB_FAIL:-}" = pg_restore ]; then exit 1; fi ;;
    *"SELECT version_num"*) echo 516f9bad27f0 ;;
    *"FROM users"*)
        if [ "${STUB_FAIL:-}" = table ]; then exit 1; fi
        echo 3 ;;
    *"SELECT count"*) echo 3 ;;
    *"-v oldest="*) echo "${STUB_OVERDUE:-f}" ;;
    *"-i tigerduck-backup-drill-"*psql*)
        echo "psql restore stdin: $(cat)" >> "$STUB_LOG.env"
        if [ "${STUB_FAIL:-}" = psql_restore ]; then exit 1; fi ;;
    # One line per statement, with the variables psql was given.
    # STUB_FAIL=record: recording a snapshot fails.
    *psql*)
        sql="$(tr '\\n' ' ')"
        echo "psql: $* :: $sql" >> "$STUB_LOG.sql"
        # STUB_FAIL=status-KIND: recording that kind's success fails.
        case "${STUB_FAIL:-}" in
            status-*) case "$* $sql" in *"kind=${STUB_FAIL#status-} "*last_success_at*) exit 1 ;; esac ;;
        esac
        case "$sql" in *backup_snapshots*) if [ "${STUB_FAIL:-}" = record ]; then exit 1; fi ;; esac ;;
esac
""",
    "date": """#!/bin/bash
case "$1" in
    +%u) echo "${STUB_WEEKDAY:-3}" ;;
    +%H) echo "${STUB_HOUR:-22}" ;;
    +%M) echo "${STUB_MINUTE:-30}" ;;
    +%d) echo "${STUB_DAY:-15}" ;;
    *) exec /bin/date "$@" ;;
esac
""",
    "df": """#!/bin/bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\ndisk 0 0 %s 0%% /\\n' "${STUB_HOST_FREE_KB:-104857600}"
""",
    # The system's grep; STUB_FAIL=grep fails it on the repository's last
    # deletion log, as a read error would.
    "grep": """#!/bin/bash
case "$*" in *deletions.previous*) if [ "${STUB_FAIL:-}" = grep ]; then exit 2; fi ;; esac
exec /usr/bin/grep "$@"
""",
    # Logs argv and its settings, which come only through the environment;
    # runs the command a backup streams from, as restic does.
    "restic": """#!/bin/bash
echo "argv: $*" >> "$STUB_LOG"
echo "restic env: $RESTIC_REPOSITORY password=$RESTIC_PASSWORD rest=${RESTIC_REST_USERNAME:-}:${RESTIC_REST_PASSWORD:-} aws=${AWS_ACCESS_KEY_ID:-}:${AWS_SECRET_ACCESS_KEY:-} region=${AWS_DEFAULT_REGION:-} cacert=${RESTIC_CACERT:-}" >> "$STUB_LOG.env"
case "$RESTIC_REPOSITORY" in rest:*) target=offsite ;; *) target=r2 ;; esac
# STUB_FAIL=offsite-down: the off-site repository answers nothing.
if [ "${STUB_FAIL:-}" = offsite-down ] && [ "$target" = offsite ]; then exit 1; fi
case "$1" in
    backup)
        if [ "${STUB_FAIL:-}" = "snapshot-$target" ]; then exit 1; fi
        case "$*" in *"--tag database"*) database=1 ;; *) database="" ;; esac
        if [ -z "$database" ] && [ "${STUB_FAIL:-}" = "deletions-upload-$target" ]; then exit 1; fi
        case " $* " in
            *" --stdin "*) cat > "$STUB_LOG.stream" ;;
            *)
                while [ "$1" != -- ]; do shift; done
                shift
                "$@" > "$STUB_LOG.stream" || exit 1 ;;
        esac
        # As restic 0.20 does, an empty stream is refused.
        if [ ! -s "$STUB_LOG.stream" ]; then
            echo "error: failed to save: no data read" >&2
            echo "Warning: at least one source file could not be read" >&2
            exit 3
        fi
        dump="$(cat "$STUB_LOG.stream")"
        echo "restic stdin: $dump" >> "$STUB_LOG.env"
        if [ -z "$database" ]; then cp "$STUB_LOG.stream" "$STUB_LOG.deletions-$target"; fi
        if [ "$target" = r2 ]; then
            if [ -n "$database" ]; then echo database; else echo deletions; fi >> "$STUB_LOG.r2"
        fi
        echo '{"message_type":"status","percent_done":1}'
        if [ "${STUB_FAIL:-}" = summary ]; then exit 0; fi
        echo "{\\"message_type\\":\\"summary\\",\\"data_added\\":1234,\\"data_added_packed\\":567,\\"snapshot_id\\":\\"snap$target\\"}" ;;
    # Forgetting keeps the newest N of each tag.
    forget)
        n=$(printf '%s\\n' "$*" | sed -n 's/.*--keep-last \\([0-9]*\\).*/\\1/p')
        if [ -n "$n" ] && [ "$target" = r2 ]; then echo "keep $n" >> "$STUB_LOG.r2"; fi ;;
    # STUB_SNAPSHOTS database snapshots and as many deletion logs, with
    # those taken and forgotten since.
    snapshots)
        # STUB_PREVIOUS_DELETIONS=none or null: no deletion log stored yet, listed as [] or null.
        case "$*" in
            *"--tag deletions --latest 1"*)
                if [ "${STUB_FAIL:-}" = deletions-list ]; then exit 1; fi
                case "${STUB_PREVIOUS_DELETIONS:-}" in none | null) if [ ! -e "$STUB_LOG.deletions-$target" ]; then if [ "$STUB_PREVIOUS_DELETIONS" = none ]; then echo '[]'; else echo null; fi; exit 0; fi ;; esac ;;
        esac
        case "$*" in *"--tag deletions"*) tag=deletions ;; *) tag=database ;; esac
        each=${STUB_SNAPSHOTS:-3}
        if [ -e "$STUB_LOG.r2" ]; then
            while read -r event n; do
                case "$event" in
                    "$tag") each=$(( each + 1 )) ;;
                    keep) if [ "$each" -gt "$n" ]; then each=$n; fi ;;
                esac
            done < "$STUB_LOG.r2"
        fi
        case "$*" in *"--tag "*) ;; *) each=$(( each * 2 )) ;; esac
        for _ in $(seq 1 "$each"); do
            printf '{"time":"2026-01-04T06:30:00.123+08:00","short_id":"x"}'
        done ;;
    dump)
        if [ "${STUB_FAIL:-}" = "dump-$target" ]; then exit 1; fi
        case "$*" in
            *"--tag deletions"*)
                if [ -e "$STUB_LOG.deletions-$target" ]; then cat "$STUB_LOG.deletions-$target"; elif [ "${STUB_FAIL:-}" = garbled ]; then echo '{"user_id":'; elif [ "${STUB_FAIL:-}" = torn ]; then printf '\\n{"user_id": "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1", "at": "2026-11-30T00:00:00+00:00"}\\n{"user_id": "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1", "a\\n'; else printf '\\n{"user_id": "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1", "at": "2026-11-30T00:00:00+00:00"}\\n'; fi ;;
            *) echo "PLAIN-from-$target" ;;
        esac ;;
    check) if [ "${STUB_FAIL:-}" = "check-$target" ]; then exit 1; fi ;;
esac
""",
}


def _run(
    tmp_path: Path,
    *args: str,
    settings: dict[str, str] = SETTINGS,
    host_settings: dict[str, str] | None = None,
    missing: tuple[str, ...] = (),
    **stub_env: str,
):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    lines = ["POSTGRES_PASSWORD=unrelated"]
    lines += [f"{key}={value}" for key, value in settings.items()]
    (repo / ".env").write_text("\n".join(lines) + "\n")
    if host_settings is not None:
        host = tmp_path / ".config" / "tigerduck"
        host.mkdir(parents=True, exist_ok=True)
        (host / "backup.env").write_text("".join(f"{k}={v}\n" for k, v in host_settings.items()))
    stubs = tmp_path / "bin"
    stubs.mkdir(exist_ok=True)
    for name, body in STUBS.items():
        if name in missing:
            continue
        path = stubs / name
        path.write_text(body)
        path.chmod(0o755)
    log = tmp_path / "calls.log"
    env = {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "TIGERDUCK_REPO_DIR": str(repo),
        "STUB_LOG": str(log),
        **stub_env,
    }
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    calls = log.read_text() if log.exists() else ""
    return result, calls, log


def test_the_script_parses():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_an_unknown_command_prints_usage(tmp_path):
    result, calls, _ = _run(tmp_path, "restore-live")

    assert result.returncode == 2
    assert "usage: tigerduck-backup.sh backup" in result.stderr
    assert calls == ""


def test_extra_arguments_print_usage(tmp_path):
    result, calls, _ = _run(tmp_path, "backup", "now")

    assert result.returncode == 2
    assert calls == ""


def test_missing_settings_are_named_and_recorded_and_nothing_else_runs(tmp_path):
    partial = {
        "TIGERDUCK_BACKUP_S3_ENDPOINT": "https://r2.invalid",
        "TIGERDUCK_BACKUP_S3_SECRET_ACCESS_KEY": SECRET,
        "TIGERDUCK_BACKUP_PASSPHRASE": "",
    }

    result, calls, log = _run(tmp_path, "backup", settings=partial)

    assert result.returncode == 1
    for name in (
        "TIGERDUCK_BACKUP_S3_BUCKET",
        "TIGERDUCK_BACKUP_S3_ACCESS_KEY_ID",
        "TIGERDUCK_BACKUP_PASSPHRASE",
    ):
        assert name in result.stderr
    assert "TIGERDUCK_BACKUP_S3_ENDPOINT" not in result.stderr
    assert SECRET not in result.stdout + result.stderr
    assert "rclone" not in calls and "pg_dump" not in calls
    assert "last_failure_at" in Path(f"{log}.sql").read_text()


def test_backup_keeps_secrets_off_every_command_line(tmp_path):
    result, calls, log = _run(tmp_path, "backup")

    assert result.returncode == 0, result.stderr
    assert SECRET not in calls
    assert PASSPHRASE not in calls
    assert SECRET not in result.stdout + result.stderr
    assert PASSPHRASE not in result.stdout + result.stderr
    secrets_seen = Path(f"{log}.env").read_text()
    assert f"env secret: {SECRET}" in secrets_seen
    assert f"fd 3 passphrase: {PASSPHRASE}" in secrets_seen
    # The dump reaches gpg on a pipe; no unencrypted file is written.
    assert "stdin: PGDMP" in secrets_seen
    assert ".dump\n" not in calls

    # Quotes around .env values are not part of the bucket name.
    upload = re.search(
        r"argv: .*copyto \S+ tigerduck_r2:tigerduck-backups/postgres/"
        r"(tigerduck-\d{8}T\d{6}Z\.dump\.gpg)\n",
        calls,
    )
    assert upload, calls
    assert "delete --min-age 30d --max-depth 1 --include tigerduck-*.dump.gpg" in calls
    assert "kind=backup" in calls
    assert "INSERT INTO ops.backup_status" in Path(f"{log}.sql").read_text()


def test_backup_removes_its_temporary_files(tmp_path):
    result, _, _ = _run(tmp_path, "backup")

    assert result.returncode == 0, result.stderr
    assert not [p for p in tmp_path.glob("tigerduck-backup.*") if p.is_dir()]


def test_a_run_while_another_holds_the_lock_is_skipped_and_recorded(tmp_path):
    with open(tmp_path / "tigerduck-backup.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

        result, calls, log = _run(tmp_path, "nightly")

    assert result.returncode == 1
    assert "another run is still going; this one is skipped" in result.stderr
    assert "pg_dump" not in calls
    sql = Path(f"{log}.sql").read_text()
    assert "kind=backup :: INSERT INTO ops.backup_status (kind, last_failure_at)" in sql


def test_a_lock_file_nobody_holds_does_not_block(tmp_path):
    # What a killed run leaves: the file, but no lock on it.
    (tmp_path / "tigerduck-backup.lock").touch()

    result, calls, _ = _run(tmp_path, "backup")

    assert result.returncode == 0, result.stderr
    assert "copyto" in calls


@pytest.mark.parametrize(
    ("step", "message"), [("upload", "upload of"), ("prune", "pruning backups")]
)
def test_a_failed_backup_is_recorded_as_a_failure(tmp_path, step, message):
    result, calls, log = _run(tmp_path, "backup", STUB_FAIL=step)

    assert result.returncode == 1
    assert message in result.stderr
    assert "kind=backup" in calls
    recorded = Path(f"{log}.sql").read_text()
    assert "last_failure_at" in recorded
    assert "last_success_at" not in recorded


def test_drill_restores_the_newest_backup_and_records_success(tmp_path):
    result, calls, log = _run(tmp_path, "drill")

    assert result.returncode == 0, result.stderr
    assert f"drill restored {NEWEST}: alembic=516f9bad27f0 users=3" in result.stdout
    assert f"copyto tigerduck_r2:tigerduck-backups/postgres/{NEWEST}" in calls
    assert "rm -f orphan123" in calls
    drill = re.search(r"run -d --rm --name (tigerduck-backup-drill-\d+) --network none", calls)
    assert drill, calls
    assert f"rm -f {drill.group(1)}" in calls
    # Decrypted on a pipe straight into pg_restore.
    assert "restore stdin: PGDMP-decrypted" in Path(f"{log}.env").read_text()
    assert "--output" not in calls.split("--decrypt")[0].splitlines()[-1]
    assert "kind=drill" in calls
    assert "last_success_at" in Path(f"{log}.sql").read_text()


@pytest.mark.parametrize(
    ("step", "message"),
    [
        ("decrypt", "decrypting or restoring"),
        ("pg_restore", "decrypting or restoring"),
        ("table", "has no users table"),
    ],
)
def test_a_failed_drill_is_recorded_and_cleaned_up(tmp_path, step, message):
    result, calls, log = _run(tmp_path, "drill", STUB_FAIL=step)

    assert result.returncode == 1
    assert message in result.stderr
    drill = re.search(r"--name (tigerduck-backup-drill-\d+)", calls)
    assert drill, calls
    assert f"rm -f {drill.group(1)}" in calls
    recorded = Path(f"{log}.sql").read_text()
    assert "last_failure_at" in recorded
    assert "last_success_at" not in recorded


@pytest.mark.parametrize(("weekday", "drills"), [("7", True), ("3", False)])
def test_nightly_drills_on_sundays_only(tmp_path, weekday, drills):
    result, calls, _ = _run(tmp_path, "nightly", STUB_WEEKDAY=weekday)

    assert result.returncode == 0, result.stderr
    assert "pg_dump" in calls
    assert ("pg_restore" in calls) is drills


def test_work_dirs_older_than_a_day_are_removed(tmp_path):
    stale = tmp_path / "tigerduck-backup.stale1"
    stale.mkdir()
    (stale / "tigerduck.dump").write_text("PGDMP")
    two_days_ago = time.time() - 2 * 86400
    os.utime(stale, (two_days_ago, two_days_ago))
    fresh = tmp_path / "tigerduck-backup.fresh1"
    fresh.mkdir()

    result, _, _ = _run(tmp_path, "backup")

    assert result.returncode == 0, result.stderr
    assert not stale.exists()
    assert fresh.exists()


def test_fetch_refuses_a_path_as_the_backup_name(tmp_path):
    result, calls, _ = _run(tmp_path, "fetch", "../etc/passwd")

    assert result.returncode == 1
    assert "not a backup name" in result.stderr
    assert "copyto" not in calls


def test_the_script_is_executable():
    assert os.access(SCRIPT, os.X_OK)
