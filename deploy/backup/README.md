# Backups

`tigerduck-backup.sh` runs on the host from two launchd jobs. Every outcome is
written to `ops.backup_status` (one row per kind), which sql-exporter exports;
the `td-backup-failed` alert fires on any kind whose last run failed, and
`td-snapshot-stale`, `td-snapshot-drill-stale`, `td-full-stale` and
`td-check-stale` when R2 has had no snapshot for 12 hours, no restored one
for 8 days, no full file for 8 days or no check for 36 days, and
`td-snapshot-offsite-stale` when the off-site repository, once it had one,
has had no snapshot for 12 hours, as when `backup.env` lost its settings.

| Job | When (host time, Taipei) | What | Kept |
|---|---|---|---|
| `ai.tigerduck.backup` (`nightly`) | 04:30 | custom-format dump, GPG, to R2 `postgres/`; Sunday: drill of the newest | 30 days |
| `ai.tigerduck.snapshot` (`snapshot`) | 06:30, 14:30, 22:30 | plain dump into each restic repository, then the account deletion log | off-site: every snapshot 3 years; R2: 30 days |
| same, Sunday 06:30 run | | the week's full file: custom-format dump, GPG, to the off-site full-file target and R2 `full/` | off-site: 3 years (156 files); R2: the newest |
| same, Sunday 06:30 run | | drills: the newest full file, and each repository's latest snapshot, into throwaway Postgres containers | |
| same, first Sunday of a month | | `restic check --read-data-subset=10%` of each repository | |
| both, every run | | disk check: 20 GiB free on the host and in the database volume | |

Kinds in `ops.backup_status`: `backup`, `drill`, `disk`, `snapshot_offsite`,
`snapshot_r2`, `deletions_offsite`, `deletions_r2` (the account deletion log
stored beside that run's dump), `full`, `drill_full`, `drill_snapshot_offsite`,
`drill_snapshot_r2`, `check_offsite`, `check_r2`, `r2_budget` (failed when
R2's guard forgot a snapshot, below), `offsite_prune` (failed when the
off-site repository's oldest snapshot is over 3 years and 40 days old), and
`snapshot`, `drill-restic` and `check` for a whole run, which fails when it
cannot start or any part fails; the scheduled run records `drill-restic` and
`check` for its Sunday parts too. Each snapshot's
added size (restic's "Added to the repository", before and after
compression) is in `ops.backup_snapshots`, with R2's object count and bytes
after each R2 snapshot. Each part of a run (the kinds above that a
`part` runs: `disk`, `snapshot_*`, `deletions_*`, `full`, `drill_*`,
`check_*`, `offsite_prune`) is also logged in `ops.backup_parts`, with its
start, exit status and numbers (the full file's bytes, the free space the
disk check found), kept 3 years; the portal's Backup page reads it. A
snapshot run as a whole, one that could not start included, is logged there
too as `run_snapshot`.

Each restic run takes two snapshots per repository: the dump (tag
`database`, `/tigerduck.sql`), then `deletions.jsonl` from the
`tigerduck_account_deletions` volume (tag `deletions`, `/deletions.jsonl`).
It is read in a container of its own, with no network and the volume
read-only, so a stopped backend or portal does not stop it; until the portal
writes its first entry the volume holds no file, which is an empty log.
restic cannot put a stream and a file in one snapshot, so the run reads the
log after each repository's dump, so that it names every account deleted
before the dump ended, and stores it beside that dump before the next
repository's starts. A repository whose dump fails gets no log that run. A
run that finds no such volume or cannot read the log fails its `deletions_*`
parts, once the dumps' snapshots are recorded and R2's 30-day prune has run.
The log only grows, so before storing it the run checks that the copy still
holds all the repository's latest deletion snapshot holds: every account it
names, read as the backend reads them, and every other line, whole or as the
start of one a read caught half written, since the backend may read an
account from a line the script cannot. A copy that lacks one means a lost or
recreated volume: that run, like one whose check cannot finish, does not
store the log in that repository and fails its `deletions_*` part, until the
log is put back as "Restore" below says. After
bringing back an account deregistered by mistake (`MIGRATE.md` 4.8.0), name
it to let it go from the log, and no other account, until both
`deletions_*` parts succeed, since a repository that kept the old log would
put the account back on the next restore:
`TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID=<user id> deploy/backup/tigerduck-backup.sh snapshot`.

A run that the Mac slept through starts when it wakes, and the Sunday parts
belong to the 06:30 run: they run only when that start is between 06:30 and
14:30, so a Saturday 22:30 run that starts after midnight does none. A run
that finds another still going is skipped and recorded as failed.

## Before anything deploys

The published privacy policy promises backups kept 30 days. Install nothing
below until the updated policy is live.

The snapshot job also reads the account deletion log, so it needs a backend
that keeps one: the compose volume `tigerduck_account_deletions`, which
`./start.sh` creates with that release.

## Keys

Both maintainers keep an offline copy of the restic password
(`TIGERDUCK_BACKUP_RESTIC_PASSWORD`) and the GPG passphrase
(`TIGERDUCK_BACKUP_PASSPHRASE`), each on paper in their own safe, beside
their password manager's copy. Without the restic password no snapshot can
be read; without the passphrase no full file or nightly dump can. The restic
password is otherwise only in this host's `backup.env`, which the snapshots
need: never on the off-site machine, and no unattended job prunes with it.

## Install on the host

1. `brew install restic`. The snapshots need restic 0.17 or later
   (`--stdin-from-command`); without restic every restic command fails with
   `not on PATH: restic`.
2. Write the settings to `~/.config/tigerduck/backup.env`, which the
   containers never read, and `chmod 600` it. The script refuses restic
   settings found in `.env`, since the backend and portal containers load
   all of `.env`; the portal never holds the restic password.

   ```bash
   # python -c "import secrets; print(secrets.token_urlsafe(32))"
   TIGERDUCK_BACKUP_RESTIC_PASSWORD=
   # Off-site restic: a rest-server in append-only mode. Unset: R2 only.
   TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY=rest:https://<host>:8000/tigerduck/
   TIGERDUCK_BACKUP_RESTIC_OFFSITE_USER=tigerduck
   TIGERDUCK_BACKUP_RESTIC_OFFSITE_PASSWORD=
   # Only for a rest-server certificate no public authority signed: its CA file.
   TIGERDUCK_BACKUP_RESTIC_OFFSITE_CACERT=
   # Off-site full files: any rclone remote. Unset: R2 keeps the newest only.
   TIGERDUCK_BACKUP_FULL_OFFSITE_REMOTE=:sftp,host=<host>,user=tigerduck,key_file=/Users/xinshoutw/.ssh/tigerduck_backup,known_hosts_file=/Users/xinshoutw/.ssh/known_hosts:/srv/tigerduck/full
   ```

   The full-file remote is on rclone's command line, so it names a key file,
   never a `pass=`; `known_hosts_file` makes rclone check the host's key,
   which it otherwise skips.

   R2 uses the bucket and token of the nightly dumps
   (`TIGERDUCK_BACKUP_S3_*`), under `restic/` and `full/`. While they stay in
   `.env`, the backend and portal can reach the bucket and could delete the
   restic repository, though not read it. The host file is read before
   `.env`, so they and `TIGERDUCK_BACKUP_PASSPHRASE` can move there, out of
   the containers' reach.
3. Create the repositories:
   `deploy/backup/tigerduck-backup.sh restic r2 init`, and, once the
   off-site rest-server runs (below), `deploy/backup/tigerduck-backup.sh
   restic offsite init`. Leave `TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY`
   unset until then.
4. `./start.sh` creates `ops.backup_snapshots` and `ops.backup_parts` (the `monitor-role` service);
   then `docker compose restart sql-exporter`, which reads its collectors only
   at start.
5. Run each part once by hand, then install the job:

   ```bash
   export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
   deploy/backup/tigerduck-backup.sh snapshot
   deploy/backup/tigerduck-backup.sh full
   deploy/backup/tigerduck-backup.sh drill-restic
   deploy/backup/tigerduck-backup.sh check
   ln -sf "$(pwd)/deploy/launchd/ai.tigerduck.snapshot.plist" ~/Library/LaunchAgents/
   launchctl bootstrap gui/$UID ~/Library/LaunchAgents/ai.tigerduck.snapshot.plist
   ```

6. Check the results:

   ```bash
   docker exec tigerduck-db psql -U tigerduck -d tigerduck \
       -c 'SELECT * FROM ops.backup_status ORDER BY kind' \
       -c 'SELECT * FROM ops.backup_snapshots ORDER BY taken_at DESC LIMIT 6'
   ```

The log is `~/Library/Logs/tigerduck-backup.log`, shared with the nightly job.

## The off-site machine

- rest-server in append-only mode, so this host can add snapshots but never
  delete them:

  ```bash
  htpasswd -B -c /srv/restic/.htpasswd tigerduck
  rest-server --path /srv/restic --append-only --private-repos \
      --listen :8000 --tls --tls-cert <cert> --tls-key <key>
  ```

  Then initialize it from the host, as step 3 says.
- A second rest-server over the same folder, without `--append-only`, for
  the maintainers' prune. It listens on the machine's loopback only and has
  its own password file, so only someone who can log in to the machine
  reaches it, over SSH:

  ```bash
  htpasswd -B -c /srv/restic/.htpasswd-prune tigerduck
  rest-server --path /srv/restic --private-repos \
      --htpasswd-file /srv/restic/.htpasswd-prune --listen 127.0.0.1:8001
  ```

- Full files are kept 3 years there:
  `find /srv/tigerduck/full -name 'tigerduck-*.dump.gpg' -mtime +1095 -delete`.

## Pruning the off-site repository

A maintainer prunes it by hand, monthly, from their own computer. Forgetting
takes delete rights and the restic password together, which no machine that
runs unattended holds: this host has the password but append-only rights,
and the off-site machine the rights but no password. Both passwords come from
the maintainer's password manager and are typed, not stored:

```bash
ssh -N -L 8001:127.0.0.1:8001 <off-site host> &
export RESTIC_REST_USERNAME=tigerduck
read -rs RESTIC_REST_PASSWORD && export RESTIC_REST_PASSWORD   # .htpasswd-prune's
restic -r rest:http://127.0.0.1:8001/tigerduck/ forget --keep-within 3y --prune --max-unused 0
unset RESTIC_REST_PASSWORD
kill %1
```

Plain `http` is inside the SSH tunnel. restic asks for the repository
password. The prune locks the repository, so start it right after a
snapshot run (06:30, 14:30, 22:30): a run that meets the lock fails and
pages, and the next run catches up. Every Sunday the snapshot job checks
the off-site repository's oldest snapshot, and once it is over 3 years and
40 days old, `offsite_prune` fails and `td-backup-failed` fires until a prune
has run.

## R2's free tier

The guard keeps the whole bucket, the nightly dumps included, under 9.5 GB
(the free tier is 10 GB): before and after each R2 dump, after its deletion
log and before the full file (counting last week's out, which it replaces),
it forgets the oldest of R2's database snapshots and of its deletion logs,
one of each, and prunes, until the bucket fits. It keeps one of each and
fails then, and fails without
forgetting when the rest of the bucket alone does not fit. Each time it
forgets, it records `r2_budget` as failed, since the snapshot was inside R2's
30 days, and the next run that forgets nothing clears it. Every R2 prune
runs with `--max-unused 0`, so no forgotten snapshot's data outlives the 30
days in a partly used pack. The operations stay far below the free tier's
1 million Class A (writes, lists) and 10 million Class B (reads) a month:

| Per month | Class A | Class B |
|---|---|---|
| 90 snapshots: packs, index, snapshot, lock, lists, the size check | about 1,500 | about 500 |
| 30 prunes (`forget --keep-within 30d --prune --max-unused 0`), which repack every pack a forgotten snapshot shared | about 1,500 | about 3,000 |
| 4 drills of the latest snapshot, every pack read once | | about 2,500 for a 9 GB repository |
| 1 check of 10% | | about 100 |
| 4 full files | about 20 | about 10 |

`ops.backup_snapshots.bucket_objects` and `bucket_bytes` show the bucket
after each R2 snapshot.

## Two weeks in

Keeping every snapshot for 3 years stands only if the measured growth fits:

```sql
SELECT target, count(*), sum(stored_bytes) / 14 AS stored_per_day
FROM ops.backup_snapshots
WHERE taken_at > now() - interval '14 days'
GROUP BY target;
```

If 3 years of that does not fit the off-site disk, prune off-site with
`forget --keep-within 14d --keep-within-daily 1y --keep-within-weekly 3y --prune`
instead.

## Restore

Restores run only on this host, never through the portal. Snapshots are
plain SQL; the full file and the nightly dumps are custom format. Restore
into a scratch container first, as the drill does, before the live database.
Either restores into an empty database only: once the backend has started,
its migrations and `monitor-role` have created the tables, and the first
`CREATE` of the restore stops it. On a new volume, start the database
alone with `docker compose up -d postgres`; over the live one, stop the
stack and create the database again (`docker compose stop`, then
`docker compose up -d postgres`, `dropdb` and `createdb` in `tigerduck-db`).

```bash
deploy/backup/tigerduck-backup.sh restic offsite snapshots   # or r2
deploy/backup/tigerduck-backup.sh restic offsite dump <snapshot id> /tigerduck.sql |
    docker exec -i <container> psql -U tigerduck -d tigerduck -X -q -v ON_ERROR_STOP=1
# A full file, from the off-site target or R2 full/:
gpg --decrypt tigerduck-<time>.dump.gpg |
    docker exec -i <container> pg_restore -U tigerduck -d tigerduck \
        --no-owner --no-privileges --exit-on-error
```

Over a live database, stop the backend and then restart the portal before
stopping the rest (`docker compose stop backend && docker compose restart
portal`): with no student left to end a pairing, the portal moves the pen
pal pairings ended so far into the account deletion log as it starts, which
the dropped database would take with it. `docker compose logs --since 5m
portal | grep "not reconciled"` prints nothing when it did.

Save the rollout flags too, while the old database still answers, since the
backup may hold one as it was before it was turned off. When a restore has to
start over, keep the file from the first try:

```bash
docker exec <container> psql -U tigerduck -d tigerduck -X -q -A -t -v ON_ERROR_STOP=1 -c \
    "SELECT format('INSERT INTO system_settings (key, value, updated_at) VALUES (%L, %L, %L)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at;',
        key, value, updated_at) FROM system_settings WHERE key LIKE 'feature_flag.%'" > feature_flags.sql
```

Before the backend starts, put the account deletion log back, so that it
deletes again every account deleted after the backup and ends again every
pen pal pairing ended after it. Take the newest
`deletions` snapshot of every repository, whichever dump you restored, since
a run may have stored the log in one and failed the other, and keep every
line the volume already holds: a deletion is never undone.

```bash
(
set -e   # in a subshell: the first command that fails ends it
umask 077 # the log names accounts: readable by this user alone
d="$(mktemp -d)"
f=/var/lib/tigerduck/deletions/deletions.jsonl
: > "$d/merged"
for target in offsite r2; do         # every repository this host has; see below
    deploy/backup/tigerduck-backup.sh restic "$target" dump --tag deletions latest /deletions.jsonl \
        > "$d/$target"
    cat "$d/$target" >> "$d/merged"
done
docker compose up -d portal          # the database and the portal, not the backend
docker exec tigerduck-portal sh -c "test ! -e $f || cat $f" >> "$d/merged"
sort -u "$d/merged" > "$d/sorted"
docker exec -i tigerduck-portal sh -c "cat > $f.new && mv $f.new $f" < "$d/sorted"
rm -r "$d"
# A switch a student turned off after the backup would be on again, and a link
# they reset would open again: every switch off, every link and request gone.
docker exec <container> psql -U tigerduck -d tigerduck -X -q -v ON_ERROR_STOP=1 -c \
    "DO \$\$ DECLARE switch text; listed text; BEGIN
        FOR switch IN SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'pen_pal_pairings' AND column_name LIKE '%\_allows\_%'
        LOOP EXECUTE format('UPDATE pen_pal_pairings SET %I = false', switch); END LOOP;
        FOR listed IN SELECT tablename FROM pg_tables WHERE schemaname = 'public'
            AND tablename IN ('pen_pal_links', 'pen_pal_sent', 'pen_pal_received', 'pen_pal_codes')
        LOOP EXECUTE format('DELETE FROM %I', listed); END LOOP;
    END \$\$"
# The rollout flags as saved above; one that was not saved stays the backup's.
# A backup from before they had a table starts with every flag off.
if test -e feature_flags.sql; then
    has_table="$(docker exec <container> psql -U tigerduck -d tigerduck -X -q -A -t -v ON_ERROR_STOP=1 \
        -c "SELECT to_regclass('system_settings') IS NOT NULL")"
    if test "$has_table" = t; then
        docker exec -i <container> psql -U tigerduck -d tigerduck -X -q -v ON_ERROR_STOP=1 < feature_flags.sql
    fi
    rm feature_flags.sql
fi
./start.sh
docker compose restart backend      # it replays the log as it starts
)
```

Only a missing log file is taken as empty. A repository that cannot be
read in full ends the block like any command that fails: wait for it, and
leave one out of the list only when the host never had it, it holds no
deletion snapshot yet, or it is gone for good. Either ends the
block before the volume's log is replaced and before the backend starts,
and leaves the files in `$d` to check, then delete; the new log replaces the old one in
one rename. `./start.sh` leaves a running backend as
it is, hence the restart, and grants the monitor role again.

## Retiring the nightly dump

The nightly R2 dump keeps running until a real restore from the new path,
by hand on this host into a scratch container, has passed. Then:

- `launchctl bootout gui/$UID ~/Library/LaunchAgents/ai.tigerduck.backup.plist`;
  its dumps under `postgres/` are left to age out, and the snapshot job
  keeps the disk check.
- Remove `td-backup-stale` and `td-backup-drill-stale` from
  `monitoring/grafana/provisioning/alerting/rules.yml`, which would fire 26
  hours and 8 days later; the restic alerts take their place.
