"""The restic half of deploy/backup/tigerduck-backup.sh: a snapshot into each
repository three times a day, the week's full file with its drills, the
monthly check and the disk check, against the stubs of test_backup_script."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from server.tests.test_backup_script import PASSPHRASE, SECRET, SETTINGS, _run

RESTIC_PASSWORD = "restic-key-value"
REST_PASSWORD = "rest-server-value"
OFFSITE = "rest:https://backup.invalid:8000/tigerduck/"
FULL_OFFSITE = ":sftp,host=backup.invalid:/srv/tigerduck/full"
HOST = {
    "TIGERDUCK_BACKUP_RESTIC_PASSWORD": RESTIC_PASSWORD,
    "TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY": OFFSITE,
    "TIGERDUCK_BACKUP_RESTIC_OFFSITE_USER": "tigerduck",
    "TIGERDUCK_BACKUP_RESTIC_OFFSITE_PASSWORD": REST_PASSWORD,
    "TIGERDUCK_BACKUP_FULL_OFFSITE_REMOTE": FULL_OFFSITE,
}
R2_ONLY = {"TIGERDUCK_BACKUP_RESTIC_PASSWORD": RESTIC_PASSWORD}
SUNDAY_MORNING = {"STUB_WEEKDAY": "7", "STUB_HOUR": "06"}
SNAPSHOT = (
    "backup --json --host tigerduck --tag database --stdin-filename tigerduck.sql"
    " --stdin-from-command --"
    " docker exec tigerduck-db pg_dump -U tigerduck -d tigerduck"
    " --format=plain --no-owner --no-privileges"
)
DELETIONS = (
    "backup --quiet --host tigerduck --tag deletions --stdin-filename deletions.jsonl"
    " --stdin-from-command -- docker exec tigerduck-internal cat"
    " /var/lib/tigerduck/deletions/deletions.jsonl"
)
FORGET_OLDEST = "forget --group-by  --keep-last"
OK, FAILED = "last_success_at", "last_failure_at"


def _snapshot(tmp_path, *args: str, host=HOST, **stub_env):
    return _run(tmp_path, *(args or ("snapshot",)), host_settings=host, **stub_env)


def _outcomes(log: Path) -> dict[str, str]:
    """Each kind's last ops.backup_status write."""
    sql = Path(f"{log}.sql")
    lines = sql.read_text().splitlines() if sql.exists() else []
    pattern = r"kind=(\S+) :: INSERT INTO ops.backup_status \(kind, (\w+)\)"
    return dict(m.groups() for line in lines if (m := re.search(pattern, line)))


def test_each_repository_takes_a_plain_dump_with_its_secrets_off_argv(tmp_path):
    result, calls, log = _snapshot(tmp_path)

    assert result.returncode == 0, result.stderr
    assert calls.count(SNAPSHOT) == 2
    # The deletion log, after the dump of the same repository.
    assert calls.count(DELETIONS) == 2
    assert calls.index(SNAPSHOT) < calls.index(DELETIONS)
    env = Path(f"{log}.env").read_text()
    assert env.count("restic stdin: PLAIN") == 2
    assert env.count('restic stdin: {"user_id":"u1"}') == 2
    assert f"restic env: {OFFSITE} password={RESTIC_PASSWORD} rest=tigerduck:{REST_PASSWORD}" in env
    assert (
        "restic env: s3:https://r2.invalid/tigerduck-backups/restic"
        f" password={RESTIC_PASSWORD} rest=: aws=key-id:{SECRET} region=auto"
    ) in env
    for secret in (RESTIC_PASSWORD, REST_PASSWORD, SECRET, PASSPHRASE):
        assert secret not in calls
        assert secret not in result.stdout + result.stderr
    assert "snapshot snapr2 in r2: added to the repository 1234 bytes (567 stored)" in result.stdout
    assert "R2 holds 7 objects, 1000 bytes" in result.stdout
    sql = Path(f"{log}.sql").read_text()
    assert "-v target=r2 -v id=snapr2 -v added=1234 -v stored=567 -v objects=7 -v bytes=1000" in sql
    assert "-v target=offsite -v id=snapoffsite -v added=1234 -v stored=567 -v objects= -v bytes=" in sql
    assert "INSERT INTO ops.backup_snapshots" in sql
    assert _outcomes(log) == {
        "disk": OK, "snapshot_offsite": OK, "snapshot_r2": OK, "snapshot": OK,
    }
    # An evening run: no pruning, full file, drill or check.
    for step in ("forget", "--format=custom", "dump latest", "check --read"):
        assert step not in calls


def test_without_an_off_site_repository_r2_alone_takes_one(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY)

    assert result.returncode == 0, result.stderr
    assert calls.count(SNAPSHOT) == 1
    assert "rest:" not in Path(f"{log}.env").read_text()
    assert _outcomes(log) == {"disk": OK, "snapshot_r2": OK, "snapshot": OK}


@pytest.mark.skipif(
    any(Path(d, "restic").exists() for d in ("/opt/homebrew/bin", "/usr/local/bin")),
    reason="the script also looks for restic in Homebrew's folders, where it is installed",
)
def test_without_restic_the_run_fails_clearly_and_is_recorded(tmp_path):
    result, calls, log = _snapshot(tmp_path, missing=("restic",))

    assert result.returncode == 1
    assert "not on PATH: restic" in result.stderr
    assert "pg_dump" not in calls
    assert _outcomes(log) == {"snapshot": FAILED}


def test_restic_settings_in_the_env_file_the_containers_read_are_refused(tmp_path):
    settings = {**SETTINGS, "TIGERDUCK_BACKUP_RESTIC_PASSWORD": RESTIC_PASSWORD}

    result, calls, log = _run(tmp_path, "snapshot", settings=settings, host_settings=HOST)

    assert result.returncode == 1
    assert "move them to" in result.stderr
    assert "restic" not in calls
    assert RESTIC_PASSWORD not in result.stdout + result.stderr
    assert _outcomes(log) == {"snapshot": FAILED}


def test_a_missing_restic_password_is_named(tmp_path):
    result, calls, _ = _snapshot(tmp_path, host={})

    assert result.returncode == 1
    assert "TIGERDUCK_BACKUP_RESTIC_PASSWORD" in result.stderr
    assert "pg_dump" not in calls


def test_a_failed_snapshot_leaves_the_other_repository_running(tmp_path):
    result, _, log = _snapshot(tmp_path, STUB_FAIL="snapshot-offsite")

    assert result.returncode == 1
    assert "failed: snapshot_offsite" in result.stderr
    assert _outcomes(log) == {
        "disk": OK, "snapshot_offsite": FAILED, "snapshot_r2": OK, "snapshot": FAILED,
    }


def test_a_deletion_log_that_cannot_be_read_fails_the_snapshot(tmp_path):
    result, _, log = _snapshot(tmp_path, host=R2_ONLY, STUB_FAIL="deletions")

    assert result.returncode == 1
    assert "/var/lib/tigerduck/deletions/deletions.jsonl into r2 failed" in result.stderr
    assert _outcomes(log)["snapshot_r2"] == FAILED


def test_a_dump_that_fails_leaves_no_snapshot(tmp_path):
    result, _, log = _snapshot(tmp_path, STUB_FAIL="pg_dump")

    assert result.returncode == 1
    assert "restic stdin" not in Path(f"{log}.env").read_text()
    assert "ops.backup_snapshots" not in Path(f"{log}.sql").read_text()
    assert _outcomes(log) == {
        "disk": OK, "snapshot_offsite": FAILED, "snapshot_r2": FAILED, "snapshot": FAILED,
    }


def test_sunday_morning_stores_the_full_file_and_restores_each_copy(tmp_path):
    result, calls, log = _snapshot(tmp_path, **SUNDAY_MORNING)

    assert result.returncode == 0, result.stderr
    assert "forget --keep-within 30d --prune" in calls
    # The full file: a compressed dump, encrypted on its way from pg_dump.
    assert "pg_dump -U tigerduck -d tigerduck --format=custom --no-owner" in calls
    env = Path(f"{log}.env").read_text()
    assert "stdin: PGDMP" in env
    name = re.search(r"copyto \S+ tigerduck_r2:tigerduck-backups/full/(tigerduck-\d{8}T\d{6}Z\.dump\.gpg)\n", calls)
    assert name, calls
    assert f"copyto {tmp_path}" in calls
    assert f"{FULL_OFFSITE}/{name.group(1)}\n" in calls
    # R2 keeps the newest full file only.
    for old in ("tigerduck-20260101T000000Z.dump.gpg", "tigerduck-20260102T000000Z.dump.gpg"):
        assert f"deletefile tigerduck_r2:tigerduck-backups/full/{old}" in calls
    # The newest full file in R2, and the latest snapshot of each repository.
    assert "drill restored full file tigerduck-20260102T000000Z.dump.gpg: alembic=516f9bad27f0" in result.stdout
    assert "restore stdin: PGDMP-decrypted" in env
    for target in ("offsite", "r2"):
        assert f"psql restore stdin: PLAIN-from-{target}" in env
        assert f"drill restored latest snapshot in {target}: alembic=516f9bad27f0" in result.stdout
    assert calls.count("dump --tag database latest /tigerduck.sql") == 2
    assert calls.count("dump --tag deletions latest /deletions.jsonl") == 2
    assert "the latest deletion log in r2 names 1 accounts" in result.stdout
    drills = re.findall(r"run -d --rm --name (tigerduck-backup-drill-\d+) --network none", calls)
    assert len(drills) == 3
    assert calls.count(f"rm -f {drills[0]}") >= 3
    assert "check --read" not in calls
    assert _outcomes(log) == {
        "disk": OK, "snapshot_offsite": OK, "snapshot_r2": OK, "full": OK,
        "drill_full": OK, "drill_snapshot_offsite": OK, "drill_snapshot_r2": OK, "snapshot": OK,
    }


def test_the_first_sunday_also_checks_each_repository(tmp_path):
    result, calls, log = _snapshot(tmp_path, STUB_DAY="03", **SUNDAY_MORNING)

    assert result.returncode == 0, result.stderr
    assert calls.count("check --read-data-subset=10%") == 2
    assert {_outcomes(log)[f"check_{target}"] for target in ("offsite", "r2")} == {OK}


def test_a_weekday_morning_prunes_r2_and_stores_no_full_file(tmp_path):
    result, calls, _ = _snapshot(tmp_path, STUB_HOUR="06")

    assert result.returncode == 0, result.stderr
    assert "forget --keep-within 30d --prune" in calls
    assert "--format=custom" not in calls


def test_a_failed_drill_is_recorded_and_its_container_removed(tmp_path):
    result, calls, log = _snapshot(tmp_path, "drill-restic", STUB_FAIL="psql_restore")

    assert result.returncode == 1
    assert "restoring the latest snapshot in r2 failed" in result.stderr
    drill = re.search(r"--name (tigerduck-backup-drill-\d+)", calls)
    assert drill, calls
    assert calls.count(f"rm -f {drill.group(1)}") >= 3
    assert _outcomes(log) == {
        "drill_full": OK, "drill_snapshot_offsite": FAILED, "drill_snapshot_r2": FAILED,
        "drill-restic": FAILED,
    }


def test_full_files_stay_in_r2_without_an_off_site_target(tmp_path):
    result, calls, log = _snapshot(tmp_path, "full", host=R2_ONLY)

    assert result.returncode == 0, result.stderr
    assert "no off-site target for full files" in result.stdout
    assert "tigerduck_r2:tigerduck-backups/full/tigerduck-" in calls
    assert _outcomes(log) == {"full": OK}


def test_r2_forgets_its_oldest_snapshots_to_stay_under_9_gb(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_R2_BYTES="10500000000")

    assert result.returncode == 0, result.stderr
    assert f"{FORGET_OLDEST} 2 --prune\n" in calls
    assert f"{FORGET_OLDEST} 1 --prune\n" in calls
    assert calls.rindex(FORGET_OLDEST) < calls.index(SNAPSHOT)
    assert _outcomes(log)["snapshot_r2"] == OK


def test_r2_over_budget_with_one_snapshot_left_fails(tmp_path):
    result, calls, log = _snapshot(tmp_path, STUB_R2_BYTES="10500000000", STUB_SNAPSHOTS="1")

    assert result.returncode == 1
    assert "with 1 snapshot left" in result.stderr
    assert "forget" not in calls
    assert calls.count(SNAPSHOT) == 1
    assert _outcomes(log) == {
        "disk": OK, "snapshot_offsite": OK, "snapshot_r2": FAILED, "snapshot": FAILED,
    }


def test_r2_forgets_nothing_when_the_rest_of_the_bucket_is_over_budget(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_R2_BYTES="10500000000",
                                   STUB_R2_OUTSIDE="9500000000")

    assert result.returncode == 1
    assert "9500000000 bytes outside the restic repository" in result.stderr
    assert "forget" not in calls
    assert _outcomes(log)["snapshot_r2"] == FAILED


@pytest.mark.parametrize("where", ["STUB_HOST_FREE_KB", "STUB_DB_FREE_KB"])
def test_under_20_gib_free_is_reported_and_the_snapshots_still_run(tmp_path, where):
    result, calls, log = _snapshot(tmp_path, **{where: "1048576"})

    assert result.returncode == 1
    assert "under 20 GiB free for a restore" in result.stderr
    assert calls.count(SNAPSHOT) == 2
    assert _outcomes(log) == {
        "disk": FAILED, "snapshot_offsite": OK, "snapshot_r2": OK, "snapshot": FAILED,
    }


def test_the_nightly_backup_checks_the_disk_too(tmp_path):
    result, calls, log = _run(tmp_path, "nightly")

    assert result.returncode == 0, result.stderr
    assert "free for a restore: host 100 GiB, database volume 100 GiB" in result.stdout
    assert "restic" not in calls
    assert _outcomes(log) == {"disk": OK, "backup": OK}


def test_restic_runs_by_hand_on_a_target_with_its_settings(tmp_path):
    result, calls, log = _snapshot(tmp_path, "restic", "r2", "snapshots")

    assert result.returncode == 0, result.stderr
    assert "argv: snapshots\n" in calls
    assert "restic env: s3:https://r2.invalid/" in Path(f"{log}.env").read_text()
    assert _outcomes(log) == {}


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [(("restic", "nas", "snapshots"), 1, "not a restic target"), (("restic", "r2"), 2, "usage")],
)
def test_restic_by_hand_needs_a_known_target_and_a_command(tmp_path, args, code, message):
    result, calls, _ = _snapshot(tmp_path, *args)

    assert result.returncode == code
    assert message in result.stderr
    assert "argv: snapshots" not in calls


def test_the_full_files_drill_fails_when_this_weeks_file_was_not_stored(tmp_path):
    result, calls, log = _snapshot(tmp_path, STUB_FAIL="upload", **SUNDAY_MORNING)

    assert result.returncode == 1
    assert "this week's full file was not stored" in result.stderr
    assert "pg_restore" not in calls
    outcomes = _outcomes(log)
    assert (outcomes["full"], outcomes["drill_full"]) == (FAILED, FAILED)
    assert outcomes["drill_snapshot_r2"] == OK


def test_a_snapshot_restic_cannot_read_fails_its_drill(tmp_path):
    result, _, log = _snapshot(tmp_path, "drill-restic", STUB_FAIL="dump-r2")

    assert result.returncode == 1
    assert "restoring the latest snapshot in r2 failed" in result.stderr
    outcomes = _outcomes(log)
    assert (outcomes["drill_snapshot_offsite"], outcomes["drill_snapshot_r2"]) == (OK, FAILED)


@pytest.mark.parametrize(("hour", "weekly"), [("13", True), ("14", False), ("22", False)])
def test_only_a_sunday_run_before_14_stores_the_full_file(tmp_path, hour, weekly):
    result, calls, _ = _snapshot(tmp_path, STUB_WEEKDAY="7", STUB_HOUR=hour)

    assert result.returncode == 0, result.stderr
    assert ("--format=custom" in calls) is weekly
    assert ("forget --keep-within 30d --prune" in calls) is weekly
