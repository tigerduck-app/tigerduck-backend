# Backups

`tigerduck-backup.sh` runs on the host from two launchd jobs. Every outcome is
written to `ops.backup_status` (one row per kind), which sql-exporter exports;
the `td-backup-failed` alert fires on any kind whose last run failed, and
`td-snapshot-stale` and `td-snapshot-drill-stale` when R2 has had no snapshot
for 12 hours or no restored one for 8 days.

| Job | When (host time, Taipei) | What | Kept |
|---|---|---|---|
| `ai.tigerduck.backup` (`nightly`) | 04:30 | custom-format dump, GPG, to R2 `postgres/`; Sunday: drill of the newest | 30 days |
| `ai.tigerduck.snapshot` (`snapshot`) | 06:30, 14:30, 22:30 | plain dump into each restic repository, then the account deletion log | off-site: every snapshot 3 years; R2: 30 days |
| same, Sunday 06:30 run | | the week's full file: custom-format dump, GPG, to the off-site full-file target and R2 `full/` | off-site: 3 years (156 files); R2: the newest |
| same, Sunday 06:30 run | | drills: the newest full file, and each repository's latest snapshot, into throwaway Postgres containers | |
| same, first Sunday of a month | | `restic check --read-data-subset=10%` of each repository | |
| both, every run | | disk check: 20 GiB free on the host and in the database volume | |

Kinds in `ops.backup_status`: `backup`, `drill`, `disk`, `snapshot_offsite`,
`snapshot_r2`, `full`, `drill_full`, `drill_snapshot_offsite`,
`drill_snapshot_r2`, `check_offsite`, `check_r2`, and `snapshot`,
`drill-restic` and `check` for a whole run, which fails when it cannot start
or any part fails. Each snapshot's
added size (restic's "Added to the repository", before and after
compression) is in `ops.backup_snapshots`, with R2's object count and bytes
after each R2 snapshot.

Each restic run takes two snapshots per repository: the dump (tag
`database`, `/tigerduck.sql`), then `deletions.jsonl` from the
`tigerduck_account_deletions` volume (tag `deletions`, `/deletions.jsonl`),
read through the backend container. restic cannot put a stream and a file in
one snapshot; taken after the dump, the log names every account deleted
before it. A run that cannot read the log fails its snapshot part.

A run that the Mac slept through starts when it wakes. The Sunday parts run
only when that start is before 14:00.

## Before anything deploys

The published privacy policy promises backups kept 30 days. Install nothing
below until the updated policy is live.

The snapshot job also reads the account deletion log, so it needs a backend
that keeps one: the `tigerduck_account_deletions` volume, mounted in the
backend container at `/var/lib/tigerduck/deletions`.

## Keys

Both maintainers keep an offline copy of the restic password
(`TIGERDUCK_BACKUP_RESTIC_PASSWORD`) and the GPG passphrase
(`TIGERDUCK_BACKUP_PASSPHRASE`), for example on paper in a safe, beside the
password manager's copy. Without the restic password no snapshot can be read;
without the passphrase no full file or nightly dump can.

## Install on the host

1. `brew install restic`. The snapshots need restic 0.17 or later
   (`--stdin-from-command`); without restic every restic command fails with
   `not on PATH: restic`.
2. Write the settings to `~/.config/tigerduck/backup.env`, which the
   containers never read, and `chmod 600` it. The script refuses restic
   settings found in `.env`, since the backend and portal containers load
   all of `.env`; the portal never holds restic credentials.

   ```bash
   # python -c "import secrets; print(secrets.token_urlsafe(32))"
   TIGERDUCK_BACKUP_RESTIC_PASSWORD=
   # Off-site restic: a rest-server in append-only mode. Unset: R2 only.
   TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY=rest:https://<host>:8000/tigerduck/
   TIGERDUCK_BACKUP_RESTIC_OFFSITE_USER=tigerduck
   TIGERDUCK_BACKUP_RESTIC_OFFSITE_PASSWORD=
   # Off-site full files: any rclone remote. Unset: R2 keeps the newest only.
   TIGERDUCK_BACKUP_FULL_OFFSITE_REMOTE=:sftp,host=<host>,user=tigerduck,key_file=/Users/xinshoutw/.ssh/tigerduck_backup:/srv/tigerduck/full
   ```

   R2 uses the bucket and token of the nightly dumps
   (`TIGERDUCK_BACKUP_S3_*`), under `restic/` and `full/`. The host file is
   read before `.env`, so those and `TIGERDUCK_BACKUP_PASSPHRASE` can move
   there too, out of the containers' reach.
3. Create the repositories:
   `deploy/backup/tigerduck-backup.sh restic r2 init`, and, once the
   off-site rest-server runs (below), `deploy/backup/tigerduck-backup.sh
   restic offsite init`. Leave `TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY`
   unset until then.
4. `./start.sh` creates `ops.backup_snapshots` (the `monitor-role` service);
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
- Pruning runs there, monthly, against the repository directory with the
  restic password in a file only root reads:

  ```bash
  restic -r /srv/restic/tigerduck --password-file /root/tigerduck-restic \
      forget --keep-within 3y --prune
  ```

- Full files are kept 3 years there:
  `find /srv/tigerduck/full -name 'tigerduck-*.dump.gpg' -mtime +1095 -delete`.

## R2's free tier

The guard keeps the whole bucket, the nightly dumps included, under 9 GB
(the free tier is 10 GB): before each R2 snapshot and before the full file,
it forgets R2's oldest snapshots and prunes until the bucket fits, and fails
when one snapshot is left. The operations stay far below the free tier's
1 million Class A (writes, lists) and 10 million Class B (reads) a month:

| Per month | Class A | Class B |
|---|---|---|
| 90 snapshots: packs, index, snapshot, lock, lists, the size check | about 1,500 | about 500 |
| 30 prunes (`forget --keep-within 30d --prune`) | about 1,000 | about 1,500 |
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

```bash
deploy/backup/tigerduck-backup.sh restic offsite snapshots   # or r2
deploy/backup/tigerduck-backup.sh restic offsite dump <snapshot id> /tigerduck.sql |
    docker exec -i <container> psql -U tigerduck -d tigerduck -X -q -v ON_ERROR_STOP=1
# A full file, from the off-site target or R2 full/:
gpg --decrypt tigerduck-<time>.dump.gpg |
    docker exec -i <container> pg_restore -U tigerduck -d tigerduck \
        --no-owner --no-privileges --exit-on-error
```

Before the backend starts, put the account deletion log back, so that it
deletes again every account deleted after the backup. Take the newest
`deletions` snapshot, whichever dump you restored, and keep every line the
volume already holds: a deletion is never undone.

```bash
deploy/backup/tigerduck-backup.sh restic offsite dump --tag deletions latest /deletions.jsonl \
    > deletions.jsonl
docker compose up -d portal          # the database and the portal, not the backend
docker exec tigerduck-portal cat /var/lib/tigerduck/deletions/deletions.jsonl \
    >> deletions.jsonl 2>/dev/null || true
sort -u deletions.jsonl |
    docker exec -i tigerduck-portal sh -c 'cat > /var/lib/tigerduck/deletions/deletions.jsonl'
rm deletions.jsonl
./start.sh                           # the backend replays the log as it starts
```

`./start.sh` also grants the monitor role again.

## Retiring the nightly dump

The nightly R2 dump keeps running until a real restore from the new path,
by hand on this host into a scratch container, has passed. Then:

- `launchctl bootout gui/$UID ~/Library/LaunchAgents/ai.tigerduck.backup.plist`;
  its dumps under `postgres/` are left to age out, and the snapshot job
  keeps the disk check.
- Remove `td-backup-stale` and `td-backup-drill-stale` from
  `monitoring/grafana/provisioning/alerting/rules.yml`, which would fire 26
  hours and 8 days later; the restic alerts take their place.
