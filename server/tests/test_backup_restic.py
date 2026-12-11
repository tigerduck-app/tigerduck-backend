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
DELETIONS = "backup --quiet --host tigerduck --tag deletions --stdin --stdin-filename deletions.jsonl"
READ_DELETIONS = (
    "run --rm --network none -v tigerduck_tigerduck_account_deletions:/deletions:ro"
    " --entrypoint sh postgres:17-alpine"
    " -c test ! -e /deletions/deletions.jsonl || cat /deletions/deletions.jsonl"
)
FORGET_OLDEST = "forget --tag database --tag deletions --group-by tags --keep-last"
PRUNE = "--prune --max-unused 0"
AGE_PRUNE = f"forget --keep-within 30d {PRUNE}"
LOG_LINE = '{"user_id":"u1"}'
# The account the stubs' last deletion log names, and one it does not.
LOGGED_ID = "6f1c1a52-6f43-4a39-9d8e-6a0f3bd3a7a1"
OTHER_ID = "0b7e4c1d-2f3a-4b5c-8d9e-0f1a2b3c4d5e"
LOGGED_LINE = f'{{"user_id": "{LOGGED_ID}", "at": "2026-11-30T00:00:00+00:00"}}'
OK, FAILED = "last_success_at", "last_failure_at"


def _snapshot(tmp_path, *args: str, host=HOST, **stub_env):
    return _run(tmp_path, *(args or ("snapshot",)), host_settings=host, **stub_env)


def _outcomes(log: Path) -> dict[str, str]:
    """Each kind's last ops.backup_status write."""
    sql = Path(f"{log}.sql")
    lines = sql.read_text().splitlines() if sql.exists() else []
    pattern = r"kind=(\S+) :: INSERT INTO ops.backup_status \(kind, (\w+)\)"
    return dict(m.groups() for line in lines if (m := re.search(pattern, line)))


def _parts(log: Path) -> dict[str, tuple[int, str]]:
    """Each part's last ops.backup_parts row: its exit status and numbers."""
    pattern = r"kind=(\S+) -v started=\S+ -v status=(\d+) -v detail=(.*?) :: INSERT INTO ops.backup_parts"
    found = re.findall(pattern, Path(f"{log}.sql").read_text())
    return {kind: (int(status), detail) for kind, status, detail in found}


def test_each_part_is_logged_with_its_exit_status_and_numbers(tmp_path):
    result, _, log = _snapshot(tmp_path, STUB_FAIL="offsite-down", **SUNDAY_MORNING)

    assert result.returncode != 0
    parts = _parts(log)
    assert parts["disk"] == (0, '{"host_free_kb": 104857600, "db_free_kb": 104857600}')
    assert parts["snapshot_r2"] == (0, "")
    assert parts["snapshot_offsite"][0] != 0
    assert parts["full"][0] == 0 and parts["full"][1].startswith('{"bytes": ')
    assert "DELETE FROM ops.backup_parts WHERE started_at < now() - interval '3 years'" in Path(f"{log}.sql").read_text()


def test_each_repository_takes_a_plain_dump_with_its_secrets_off_argv(tmp_path):
    result, calls, log = _snapshot(tmp_path)

    assert result.returncode == 0, result.stderr
    assert calls.count(SNAPSHOT) == 2
    # The deletion log, read after each dump, so it names every account
    # deleted before the dump ended, then stored beside it.
    assert calls.count(DELETIONS) == 2
    assert calls.count(READ_DELETIONS) == 2
    assert (
        calls.index(SNAPSHOT) < calls.index(READ_DELETIONS) < calls.index(DELETIONS)
        < calls.rindex(SNAPSHOT) < calls.rindex(READ_DELETIONS) < calls.rindex(DELETIONS)
    )
    # R2's budget, checked again with its deletion log in.
    assert calls.rindex(DELETIONS) < calls.rindex("size --json")
    env = Path(f"{log}.env").read_text()
    assert env.count("restic stdin: PLAIN") == 2
    assert env.count(LOG_LINE) == 2
    # Read with the backend stopped, as for a portal restore.
    assert "tigerduck-internal" not in calls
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
        "disk": OK, "snapshot_offsite": OK, "snapshot_r2": OK, "r2_budget": OK, "snapshot": OK,
        "deletions_offsite": OK, "deletions_r2": OK,
    }
    # An evening run: no pruning, full file, drill or check.
    for step in ("forget", "--format=custom", "dump latest", "check --read"):
        assert step not in calls


def test_without_an_off_site_repository_r2_alone_takes_one(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY)

    assert result.returncode == 0, result.stderr
    assert calls.count(SNAPSHOT) == 1
    assert "rest:" not in Path(f"{log}.env").read_text()
    assert _outcomes(log) == {
        "disk": OK, "snapshot_r2": OK, "deletions_r2": OK, "r2_budget": OK, "snapshot": OK,
    }




def test_r2_refuses_a_size_that_is_not_a_number(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_SIZE_FORMAT="unit")

    assert result.returncode == 1
    assert "rclone size gave no byte count" in result.stderr
    assert SNAPSHOT not in calls
    assert _outcomes(log)["snapshot_r2"] == FAILED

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


@pytest.mark.parametrize(
    "line",
    ["TIGERDUCK_BACKUP_RESTIC_PASSWORD", "export TIGERDUCK_BACKUP_RESTIC_PASSWORD",
     "  TIGERDUCK_BACKUP_RESTIC_PASSWORD"],
)
def test_restic_settings_in_the_env_file_the_containers_read_are_refused(tmp_path, line):
    settings = {**SETTINGS, line: RESTIC_PASSWORD}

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
    result, calls, log = _snapshot(tmp_path, STUB_FAIL="snapshot-offsite")

    assert result.returncode == 1
    assert "failed: snapshot_offsite" in result.stderr
    # The deletion log goes only where its dump went.
    assert calls.count(DELETIONS) == 1
    assert not Path(f"{log}.deletions-offsite").exists()
    assert _outcomes(log) == {
        "disk": OK, "snapshot_offsite": FAILED, "snapshot_r2": OK, "r2_budget": OK,
        "deletions_r2": OK, "snapshot": FAILED,
    }


# The repository's first deletion log, with no earlier one listed.
@pytest.mark.parametrize("listed", ["none", "null"])
def test_a_volume_without_the_log_yet_is_an_empty_log(tmp_path, listed):
    result, _, log = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="missing",
                               STUB_PREVIOUS_DELETIONS=listed)

    assert result.returncode == 0, result.stderr
    assert LOG_LINE not in Path(f"{log}.env").read_text()
    assert _outcomes(log)["snapshot_r2"] == OK
    assert _outcomes(log)["deletions_r2"] == OK


def test_without_the_deletion_volume_the_snapshot_fails(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_FAIL="volume")

    assert result.returncode == 1
    assert "no tigerduck_account_deletions volume" in result.stderr
    assert "--tag deletions" not in calls
    assert _outcomes(log)["deletions_r2"] == FAILED


def test_a_deletion_log_that_cannot_be_read_still_lets_r2_prune(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_FAIL="deletions", STUB_HOUR="06")

    assert result.returncode == 1
    assert "the snapshot of the account deletion log into r2 failed" in result.stderr
    # The database snapshot is recorded, and R2 forgets past 30 days all the same.
    assert "-v target=r2 -v id=snapr2" in Path(f"{log}.sql").read_text()
    assert AGE_PRUNE in calls
    assert _outcomes(log)["deletions_r2"] == FAILED


def test_a_snapshot_restic_reports_no_summary_of_fails(tmp_path):
    result, _, log = _snapshot(tmp_path, host=R2_ONLY, STUB_FAIL="summary")

    assert result.returncode == 1
    assert "restic reported no summary of the snapshot into r2" in result.stderr
    assert _outcomes(log)["snapshot_r2"] == FAILED


def test_a_dump_that_fails_leaves_no_snapshot(tmp_path):
    result, _, log = _snapshot(tmp_path, STUB_FAIL="pg_dump")

    assert result.returncode == 1
    assert "restic stdin" not in Path(f"{log}.env").read_text()
    assert "ops.backup_snapshots" not in Path(f"{log}.sql").read_text()
    assert _outcomes(log) == {
        "disk": OK, "snapshot_offsite": FAILED, "snapshot_r2": FAILED, "r2_budget": OK,
        "snapshot": FAILED,
    }


def test_sunday_morning_stores_the_full_file_and_restores_each_copy(tmp_path):
    result, calls, log = _snapshot(tmp_path, **SUNDAY_MORNING)

    assert result.returncode == 0, result.stderr
    assert AGE_PRUNE in calls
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
    # Each repository: the check before its snapshot, then its drill.
    assert calls.count("dump --tag deletions latest /deletions.jsonl") == 4
    assert "the latest deletion log in r2 names 1 accounts" in result.stdout
    drills = re.findall(r"run -d --rm --name (tigerduck-backup-drill-\d+) --network none", calls)
    assert len(drills) == 3
    assert calls.count(f"rm -f {drills[0]}") >= 3
    assert "check --read" not in calls
    assert "the off-site repository's oldest snapshot is from 2026-01-04T06:30:00.123+08:00" in result.stdout
    assert _outcomes(log) == {
        "disk": OK, "snapshot_offsite": OK, "snapshot_r2": OK, "full": OK,
        "deletions_offsite": OK, "deletions_r2": OK,
        "drill_full": OK, "drill_snapshot_offsite": OK, "drill_snapshot_r2": OK,
        "drill-restic": OK, "offsite_prune": OK, "r2_budget": OK, "snapshot": OK,
    }


def test_the_first_sunday_also_checks_each_repository(tmp_path):
    result, calls, log = _snapshot(tmp_path, STUB_DAY="03", **SUNDAY_MORNING)

    assert result.returncode == 0, result.stderr
    assert calls.count("check --read-data-subset=10%") == 2
    assert {_outcomes(log)[kind] for kind in ("check_offsite", "check_r2", "check")} == {OK}


def test_a_failed_monthly_check_is_recorded_for_the_check_alert(tmp_path):
    result, _, log = _snapshot(tmp_path, STUB_DAY="03", STUB_FAIL="check-r2", **SUNDAY_MORNING)

    assert result.returncode == 1
    outcomes = _outcomes(log)
    assert (outcomes["check_r2"], outcomes["check"], outcomes["drill-restic"]) == (FAILED, FAILED, OK)


def test_an_off_site_repository_not_pruned_for_3_years_is_reported(tmp_path):
    result, _, log = _snapshot(tmp_path, STUB_OVERDUE="t", **SUNDAY_MORNING)

    assert result.returncode == 1
    assert "is over 3 years old: prune it" in result.stderr
    assert _outcomes(log)["offsite_prune"] == FAILED


def test_a_weekday_morning_prunes_r2_and_stores_no_full_file(tmp_path):
    result, calls, _ = _snapshot(tmp_path, STUB_HOUR="06")

    assert result.returncode == 0, result.stderr
    assert AGE_PRUNE in calls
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
    assert _outcomes(log) == {"full": OK, "r2_budget": OK}


def test_the_full_files_guard_counts_last_weeks_file_out(tmp_path):
    # Over the budget with this week's file added, under it once it replaces
    # last week's.
    result, calls, log = _snapshot(tmp_path, "full", host=R2_ONLY,
                                   STUB_R2_BYTES="9499999995", STUB_R2_FULL="1000")

    assert result.returncode == 0, result.stderr
    assert "forget" not in calls
    assert _outcomes(log) == {"full": OK, "r2_budget": OK}


# rclone's size answer compact, indented, or with each value on its own line.
@pytest.mark.parametrize("size_format", ["compact", "spaced", "split"])
def test_r2_forgets_its_oldest_database_snapshots_to_stay_under_9_5_gb(tmp_path, size_format):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_R2_BYTES="11000000000",
                                   STUB_SIZE_FORMAT=size_format)

    assert result.returncode == 0, result.stderr
    # Each with as many deletion logs, and nothing left unused in a pack.
    assert f"{FORGET_OLDEST} 2 {PRUNE}\n" in calls
    assert f"{FORGET_OLDEST} 1 {PRUNE}\n" in calls
    assert calls.rindex(FORGET_OLDEST) < calls.index(SNAPSHOT)
    assert "forgetting its oldest database snapshot and deletion log" in result.stdout
    # Inside R2's 30 days, which the alert on r2_budget reports.
    outcomes = _outcomes(log)
    assert (outcomes["snapshot_r2"], outcomes["r2_budget"]) == (OK, FAILED)


def test_r2_checks_the_bucket_again_with_the_new_snapshot_in(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_R2_BYTES="9000000000",
                                   STUB_SNAPSHOT_BYTES="1000000000")

    assert result.returncode == 0, result.stderr
    assert f"{FORGET_OLDEST} 3 {PRUNE}\n" in calls
    assert calls.index(SNAPSHOT) < calls.index(FORGET_OLDEST)
    assert _outcomes(log)["r2_budget"] == FAILED


def test_r2_over_budget_with_one_database_snapshot_left_fails(tmp_path):
    # Its deletion log is no second snapshot to fall back on.
    result, calls, log = _snapshot(tmp_path, STUB_R2_BYTES="11000000000", STUB_SNAPSHOTS="1")

    assert result.returncode == 1
    assert "with 1 database snapshot left" in result.stderr
    assert "forget" not in calls
    assert calls.count(SNAPSHOT) == 1
    outcomes = _outcomes(log)
    assert (outcomes["snapshot_offsite"], outcomes["snapshot_r2"]) == (OK, FAILED)
    assert outcomes["r2_budget"] == FAILED


def test_r2_forgets_nothing_when_the_rest_of_the_bucket_is_over_budget(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_R2_BYTES="11000000000",
                                   STUB_R2_OUTSIDE="10000000000")

    assert result.returncode == 1
    assert "10000000000 bytes outside the restic repository" in result.stderr
    assert "forget" not in calls
    assert (_outcomes(log)["snapshot_r2"], _outcomes(log)["r2_budget"]) == (FAILED, FAILED)


@pytest.mark.parametrize("where", ["STUB_HOST_FREE_KB", "STUB_DB_FREE_KB"])
def test_under_20_gib_free_is_reported_and_the_snapshots_still_run(tmp_path, where):
    result, calls, log = _snapshot(tmp_path, **{where: "1048576"})

    assert result.returncode == 1
    assert "under 20 GiB free for a restore" in result.stderr
    assert calls.count(SNAPSHOT) == 2
    assert _outcomes(log) == {
        "disk": FAILED, "snapshot_offsite": OK, "snapshot_r2": OK, "r2_budget": OK,
        "deletions_offsite": OK, "deletions_r2": OK, "snapshot": FAILED,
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


def test_a_drill_after_this_runs_snapshot_failed_fails(tmp_path):
    result, calls, log = _snapshot(tmp_path, STUB_FAIL="snapshot-r2", **SUNDAY_MORNING)

    assert result.returncode == 1
    assert "this run's snapshot or deletion log into r2 failed" in result.stderr
    assert "dump --tag database latest /tigerduck.sql" in calls
    outcomes = _outcomes(log)
    assert (outcomes["drill_snapshot_offsite"], outcomes["drill_snapshot_r2"]) == (OK, FAILED)
    assert outcomes["drill-restic"] == FAILED


def test_a_drill_after_this_runs_deletion_log_failed_fails(tmp_path):
    result, _, log = _snapshot(tmp_path, STUB_FAIL="deletions", **SUNDAY_MORNING)

    assert result.returncode == 1
    assert "this run's snapshot or deletion log into r2 failed" in result.stderr
    outcomes = _outcomes(log)
    assert (outcomes["drill_snapshot_offsite"], outcomes["drill_snapshot_r2"]) == (FAILED, FAILED)


def test_a_deletion_log_that_names_no_account_fails_its_drill(tmp_path):
    result, _, log = _snapshot(tmp_path, "drill-restic", STUB_FAIL="garbled")

    assert result.returncode == 1
    assert "the latest deletion log in r2 names no account or pairing in its 1 lines" in result.stderr
    assert _outcomes(log)["drill_snapshot_r2"] == FAILED


def test_a_deletion_log_that_names_only_ended_pen_pal_pairings_passes_the_drill(tmp_path):
    ended = f'{{"pen_pal_pairing": "{OTHER_ID}", "at": "2026-11-30T00:00:00+00:00"}}'
    (tmp_path / "calls.log.deletions-r2").write_text(f"\n{ended}\n")

    result, _, log = _snapshot(tmp_path, "drill-restic", host=R2_ONLY)

    assert result.returncode == 0, result.stderr
    assert "the latest deletion log in r2 names 1 accounts and pairings, 0 lines none" in result.stdout
    assert _outcomes(log)["drill_snapshot_r2"] == OK


def test_a_deletion_log_that_lost_an_ended_pen_pal_pairing_is_not_snapshotted(tmp_path):
    ended = f'{{"pen_pal_pairing": "{OTHER_ID}", "at": "2026-11-30T00:00:00+00:00"}}'
    (tmp_path / "calls.log.deletions-r2").write_text(f"\n{LOGGED_LINE}\n{ended}\n")
    volume = tmp_path / "calls.log.deletions"
    volume.mkdir()
    (volume / "deletions.jsonl").write_text(f"\n{LOGGED_LINE}\n")

    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="given")

    assert DELETIONS not in calls
    assert _outcomes(log)["deletions_r2"] == FAILED


def test_an_empty_deletion_log_snapshotted_passes_the_drill(tmp_path):
    _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="missing", STUB_PREVIOUS_DELETIONS="none")
    result, _, log = _snapshot(tmp_path, "drill-restic", host=R2_ONLY)

    assert result.returncode == 0, result.stderr
    assert "the latest deletion log in r2 names 0 accounts and pairings, 0 lines none" in result.stdout
    assert _outcomes(log)["drill_snapshot_r2"] == OK


# The log only grows: one missing a line of the last snapshot's is a lost or
# recreated volume, which must not become the latest the runbook restores.
def test_the_deletion_log_stored_is_the_one_read_and_compared(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="vanishing")

    assert result.returncode == 0, result.stderr
    assert calls.count(READ_DELETIONS) == 1
    assert Path(f"{log}.deletions-r2").read_text() == f"\n\n{LOGGED_LINE}\n{LOG_LINE}\n"


def test_an_account_brought_back_lets_its_lines_go(tmp_path):
    result, _, log = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="lost",
                                   TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID=LOGGED_ID)

    assert result.returncode == 0, result.stderr
    assert LOGGED_ID not in Path(f"{log}.deletions-r2").read_text()
    assert _outcomes(log)["snapshot_r2"] == OK


# The volume, recreated before the run that names the account, lost another.
def test_an_account_brought_back_lets_no_other_line_go(tmp_path):
    previous = tmp_path / "calls.log.deletions-r2"
    previous.write_text(f'\n{{"user_id": "{LOGGED_ID}"}}\n{{"user_id": "{OTHER_ID}"}}\n')

    result, calls, _ = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="lost",
                                   TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID=LOGGED_ID)

    assert result.returncode == 1
    assert "the account deletion log lacks 1 entries of the last one in r2" in result.stderr
    assert DELETIONS not in calls
    assert OTHER_ID in previous.read_text()


@pytest.mark.parametrize("value", [".*", f'{LOGGED_ID}"}}\n{{"user_id": "{OTHER_ID}'])
def test_an_account_brought_back_is_named_by_one_user_id(tmp_path, value):
    result, calls, _ = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="lost",
                                   TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID=value)

    assert result.returncode == 1
    assert "TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID is not a user id" in result.stderr
    assert DELETIONS not in calls


def test_a_failed_comparison_stores_no_deletion_log(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="lost",
                                   STUB_FAIL="grep")

    assert result.returncode == 1
    assert DELETIONS not in calls
    assert _outcomes(log)["deletions_r2"] == FAILED


# One repository's log holds a deletion the other's missed, its store having
# failed; the volume, recreated since, has the other's alone. That repository
# keeps its own; the other never had the deletion, and a restore merges both.
@pytest.mark.parametrize(("target", "other"), [("offsite", "r2"), ("r2", "offsite")])
def test_a_log_a_repository_has_more_of_is_not_stored_there(tmp_path, target, other):
    (tmp_path / f"calls.log.deletions-{target}").write_text(
        f'\n{LOGGED_LINE}\n{{"user_id": "{OTHER_ID}"}}\n'
    )

    result, calls, log = _snapshot(tmp_path)

    assert result.returncode == 1
    assert f"the account deletion log lacks 1 entries of the last one in {target}" in result.stderr
    assert calls.count(DELETIONS) == 1
    outcomes = _outcomes(log)
    assert (outcomes[f"deletions_{target}"], outcomes[f"deletions_{other}"]) == (FAILED, OK)


# A line a killed portal cut off stays in the volume; the portal's next write
# starts on a line of its own.
def test_a_line_a_killed_portal_cut_off_is_kept(tmp_path):
    torn = f'{{"user_id": "{OTHER_ID}", "a'
    (tmp_path / "calls.log.deletions-r2").write_text(f"\n{LOGGED_LINE}\n{torn}\n")
    volume = tmp_path / "calls.log.deletions"
    volume.mkdir()
    (volume / "deletions.jsonl").write_text(f"\n{LOGGED_LINE}\n{torn}\n{LOG_LINE}\n")

    result, calls, _ = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="given")

    assert result.returncode == 0, result.stderr
    assert DELETIONS in calls


# The last snapshot read a line as the portal wrote it.
def test_a_line_read_half_written_may_be_whole_now(tmp_path):
    (tmp_path / "calls.log.deletions-r2").write_text(f"\n{LOGGED_LINE}\n{LOG_LINE[:8]}")

    result, calls, _ = _snapshot(tmp_path, host=R2_ONLY)

    assert result.returncode == 0, result.stderr
    assert DELETIONS in calls


# The backend may read an account from a line this script reads none from:
# here two records apart by a carriage return, which splitlines() splits.
@pytest.mark.parametrize(
    "line",
    [f'{{"user_id": "{OTHER_ID}", "a', f'{{"user_id": "{OTHER_ID}"}}\r{{"user_id": "{OTHER_ID}"}}'],
)
def test_a_line_the_script_reads_no_account_from_must_stay(tmp_path, line):
    (tmp_path / "calls.log.deletions-r2").write_text(f"\n{LOGGED_LINE}\n{line}\n")

    result, calls, log = _snapshot(tmp_path, host=R2_ONLY)

    assert result.returncode == 1
    assert "the account deletion log lacks 1 entries of the last one in r2" in result.stderr
    assert DELETIONS not in calls
    assert _outcomes(log)["deletions_r2"] == FAILED


# The backend also reads a line with spaces, a CRLF or capitals in it.
def test_an_account_is_compared_as_the_backend_reads_it(tmp_path):
    (tmp_path / "calls.log.deletions-r2").write_text(
        f'\n{LOGGED_LINE}\n {{"user_id" : "{OTHER_ID.upper()}"}}  \r\n'
    )

    result, calls, _ = _snapshot(tmp_path, host=R2_ONLY)

    assert result.returncode == 1
    assert "the account deletion log lacks 1 entries of the last one in r2" in result.stderr
    assert DELETIONS not in calls


def test_a_failed_listing_of_deletion_logs_stores_no_log(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_FAIL="deletions-list")

    assert result.returncode == 1
    assert DELETIONS not in calls
    assert _outcomes(log)["deletions_r2"] == FAILED


@pytest.mark.parametrize("volume", ["missing", "lost"])
def test_a_deletion_log_that_lost_lines_is_not_snapshotted(tmp_path, volume):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS=volume)

    assert result.returncode == 1
    assert "the account deletion log lacks 1 entries of the last one in r2" in result.stderr
    assert DELETIONS not in calls
    assert calls.count(SNAPSHOT) == 1
    assert _outcomes(log)["deletions_r2"] == FAILED


def test_a_line_a_killed_portal_cut_off_passes_the_drill(tmp_path):
    result, _, log = _snapshot(tmp_path, "drill-restic", STUB_FAIL="torn")

    assert result.returncode == 0, result.stderr
    assert "the latest deletion log in r2 names 1 accounts and pairings, 1 lines none" in result.stdout
    assert _outcomes(log)["drill_snapshot_r2"] == OK


def test_the_off_site_certificate_authority_reaches_restic_for_that_target_only(tmp_path):
    host = {**HOST, "TIGERDUCK_BACKUP_RESTIC_OFFSITE_CACERT": "/Users/ops/rest-server.pem"}

    result, _, log = _snapshot(tmp_path, host=host)

    assert result.returncode == 0, result.stderr
    env = Path(f"{log}.env").read_text()
    assert f"rest=tigerduck:{REST_PASSWORD} aws=: region= cacert=/Users/ops/rest-server.pem" in env
    assert "region=auto cacert=\n" in env


def test_a_snapshot_restic_cannot_read_fails_its_drill(tmp_path):
    result, _, log = _snapshot(tmp_path, "drill-restic", STUB_FAIL="dump-r2")

    assert result.returncode == 1
    assert "restoring the latest snapshot in r2 failed" in result.stderr
    outcomes = _outcomes(log)
    assert (outcomes["drill_snapshot_offsite"], outcomes["drill_snapshot_r2"]) == (OK, FAILED)


# The 06:30 run, late or not, until 14:30; a Saturday 22:30 run that started
# after midnight is not Sunday's.
@pytest.mark.parametrize(
    ("hour", "minute", "weekly"),
    [("06", "30", True), ("13", "00", True), ("14", "29", True), ("14", "30", False),
     ("22", "30", False), ("00", "30", False), ("06", "29", False)],
)
def test_only_the_sunday_0630_run_stores_the_full_file(tmp_path, hour, minute, weekly):
    result, calls, _ = _snapshot(tmp_path, STUB_WEEKDAY="7", STUB_HOUR=hour, STUB_MINUTE=minute)

    assert result.returncode == 0, result.stderr
    assert ("--format=custom" in calls) is weekly
    assert (AGE_PRUNE in calls) is weekly


# The backend skips a user id a hand edit damaged, so it names no account.
def test_a_damaged_user_id_names_no_account(tmp_path):
    (tmp_path / "calls.log.deletions-r2").write_text(f'\n{LOGGED_LINE}\n{{"user_id": "{OTHER_ID}"}}\n')
    volume = tmp_path / "calls.log.deletions"
    volume.mkdir()
    damaged = OTHER_ID[:-4] + "}" + OTHER_ID[-4:]
    (volume / "deletions.jsonl").write_text(f'\n{LOGGED_LINE}\n{{"user_id": "{damaged}"}}\n')

    result, calls, _ = _snapshot(tmp_path, host=R2_ONLY, STUB_DELETIONS="given")

    assert result.returncode == 1
    assert "the account deletion log lacks 1 entries of the last one in r2" in result.stderr
    assert DELETIONS not in calls


def test_a_repository_that_is_down_holds_back_no_other(tmp_path):
    result, calls, log = _snapshot(tmp_path, STUB_FAIL="offsite-down")

    assert result.returncode == 1
    assert calls.count(DELETIONS) == 1
    outcomes = _outcomes(log)
    assert (outcomes["snapshot_offsite"], outcomes["deletions_r2"]) == (FAILED, OK)


# The off-site dump landed and its log went beside it before R2's dump, which
# fails; the off-site repository does not wait on R2.
def test_the_off_site_log_is_stored_before_r2_dumps(tmp_path):
    result, calls, log = _snapshot(tmp_path, STUB_FAIL="snapshot-r2")

    assert result.returncode == 1
    assert calls.index(DELETIONS) < calls.rindex(SNAPSHOT)
    outcomes = _outcomes(log)
    assert (outcomes["deletions_offsite"], outcomes["snapshot_r2"]) == (OK, FAILED)
    assert "deletions_r2" not in outcomes


# R2 near its budget: the dump's check forgot the oldest dump and kept the one
# deletion log, and the new log takes R2 over; the older log goes.
def test_r2_forgets_an_older_deletion_log_its_new_one_takes_over_budget(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_SNAPSHOTS="1",
                                   STUB_R2_BYTES="9000000000", STUB_SNAPSHOT_BYTES="1000000000",
                                   STUB_LOG_BYTES="600000000")

    assert result.returncode == 0, result.stderr
    assert calls.count(f"{FORGET_OLDEST} 1 {PRUNE}\n") == 2
    assert calls.index(DELETIONS) < calls.rindex(FORGET_OLDEST)
    outcomes = _outcomes(log)
    assert (outcomes["snapshot_r2"], outcomes["deletions_r2"]) == (OK, OK)


# The dump landed; recording it failed after. Its log still goes beside it.
def test_a_dump_whose_bookkeeping_failed_still_gets_its_log(tmp_path):
    result, calls, log = _snapshot(tmp_path, host=R2_ONLY, STUB_FAIL="record")

    assert result.returncode == 1
    assert DELETIONS in calls
    outcomes = _outcomes(log)
    assert (outcomes["snapshot_r2"], outcomes["deletions_r2"]) == (FAILED, OK)


def test_a_drill_after_this_runs_log_upload_failed_fails(tmp_path):
    result, _, log = _snapshot(tmp_path, STUB_FAIL="deletions-upload-r2", **SUNDAY_MORNING)

    assert result.returncode == 1
    outcomes = _outcomes(log)
    assert (outcomes["deletions_offsite"], outcomes["deletions_r2"]) == (OK, FAILED)
    assert (outcomes["drill_snapshot_offsite"], outcomes["drill_snapshot_r2"]) == (OK, FAILED)


def test_a_user_id_without_hyphens_counts(tmp_path):
    (tmp_path / "calls.log.deletions-r2").write_text(
        f'\n{LOGGED_LINE}\n{{"user_id": "{OTHER_ID.replace("-", "")}"}}\n'
    )

    result, calls, _ = _snapshot(tmp_path, host=R2_ONLY)

    assert result.returncode == 1
    assert "the account deletion log lacks 1 entries of the last one in r2" in result.stderr
    assert DELETIONS not in calls


# The off-site dump landed, but recording its success failed: the run goes on.
def test_a_status_that_cannot_be_recorded_stops_no_other_part(tmp_path):
    result, calls, log = _snapshot(tmp_path, STUB_FAIL="status-snapshot_offsite")

    assert result.returncode == 1
    assert "could not record the snapshot_offsite in ops.backup_status" in result.stderr
    assert calls.count(SNAPSHOT) == 2
    assert calls.count(DELETIONS) == 2
    outcomes = _outcomes(log)
    assert (outcomes["deletions_offsite"], outcomes["deletions_r2"]) == (OK, OK)
    # Recorded as failed, so its alert fires though a later part succeeds.
    assert outcomes["snapshot_offsite"] == FAILED


# Forms the backend reads too: braces, a urn prefix, capitals.
@pytest.mark.parametrize("form", ["{%s}", "urn:uuid:%s", "%s"])
def test_a_user_id_the_backend_reads_counts(tmp_path, form):
    (tmp_path / "calls.log.deletions-r2").write_text(
        f'\n{LOGGED_LINE}\n{{"user_id": "{form % OTHER_ID.upper()}"}}\n'
    )

    result, calls, _ = _snapshot(tmp_path, host=R2_ONLY)

    assert result.returncode == 1
    assert "the account deletion log lacks 1 entries of the last one in r2" in result.stderr
    assert DELETIONS not in calls
