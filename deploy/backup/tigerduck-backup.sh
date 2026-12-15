#!/usr/bin/env bash
# Encrypted off-site backups of the compose postgres, and restore drills that
# prove they restore. Runs on the host, from launchd: the nightly dump to
# Cloudflare R2 (deploy/launchd/ai.tigerduck.backup.plist; its runbook is the
# "Upgrading to 3.4.0" section of MIGRATE.md), and the restic snapshots three
# times a day (deploy/launchd/ai.tigerduck.snapshot.plist; its runbook is
# deploy/backup/README.md). Written for macOS /bin/bash 3.2.
#
#   tigerduck-backup.sh backup         dump, encrypt, upload, prune past 30 days
#   tigerduck-backup.sh drill          restore the newest backup into a throwaway container
#   tigerduck-backup.sh nightly        the disk check, backup, then the drill on Sundays (launchd runs this)
#   tigerduck-backup.sh list           list the backups in the bucket, oldest first
#   tigerduck-backup.sh fetch [NAME]   download and decrypt NAME (default: newest) into ./
#   tigerduck-backup.sh snapshot       the disk check and a snapshot into each restic repository; Sunday mornings also full and drill-restic, the first Sunday of a month check (launchd runs this)
#   tigerduck-backup.sh full           the week's full file: a compressed dump, encrypted, to its targets
#   tigerduck-backup.sh drill-restic   restore the newest full file and each repository's latest snapshot into throwaway containers
#   tigerduck-backup.sh check          restic check --read-data-subset=10% of each repository
#   tigerduck-backup.sh restic TARGET ARGS...   restic on TARGET (offsite or r2) with its settings, for a restore by hand
#
# Settings come from the host-only ~/.config/tigerduck/backup.env, then the
# checkout's .env (TIGERDUCK_BACKUP_*); restic's only from the host-only file,
# since the containers read .env. Each outcome is recorded in
# ops.backup_status, which sql-exporter turns into
# tigerduck_backup_last_{success,failure}_timestamp_seconds for the alerts, and
# each snapshot's size in ops.backup_snapshots. Each part of a run is also
# logged, with its start, exit status and numbers, in ops.backup_parts, which
# the portal's Backup page reads.
set -euo pipefail
umask 077

# Appended, not prepended, so a PATH set by the caller wins.
PATH="${PATH}:/opt/homebrew/bin:/usr/local/bin"

REPO_DIR="${TIGERDUCK_REPO_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
TMP_BASE="${TMPDIR:-/tmp}"
LOCK="${TMP_BASE%/}/tigerduck-backup.lock"
ENV_FILE="${REPO_DIR}/.env"
HOST_ENV_FILE="${TIGERDUCK_BACKUP_ENV:-${HOME}/.config/tigerduck/backup.env}"
DB_CONTAINER="tigerduck-db"
PREFIX="postgres"
OBJECT_GLOB="tigerduck-*.dump.gpg"
RETENTION="30d"
DRILL_IMAGE="postgres:17-alpine"
DRILL_TABLES="users user_devices device_push_tokens user_courses user_assignments push_jobs bulletins"
SETTINGS="TIGERDUCK_BACKUP_S3_ENDPOINT TIGERDUCK_BACKUP_S3_BUCKET TIGERDUCK_BACKUP_S3_ACCESS_KEY_ID TIGERDUCK_BACKUP_S3_SECRET_ACCESS_KEY TIGERDUCK_BACKUP_PASSPHRASE"
RESTIC_SETTINGS="TIGERDUCK_BACKUP_RESTIC_PASSWORD TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY TIGERDUCK_BACKUP_RESTIC_OFFSITE_USER TIGERDUCK_BACKUP_RESTIC_OFFSITE_PASSWORD TIGERDUCK_BACKUP_RESTIC_OFFSITE_CACERT TIGERDUCK_BACKUP_FULL_OFFSITE_REMOTE"
# Under the bucket: the restic repository and the newest full file.
RESTIC_PREFIX="restic"
FULL_PREFIX="full"
SNAPSHOT_FILE="tigerduck.sql"
# The accounts the portal deleted, which the backend deletes again as it
# starts: deletions.jsonl in this compose volume, which the portal creates
# with its first entry.
COMPOSE_PROJECT="tigerduck"
DELETIONS_VOLUME="tigerduck_account_deletions"
DELETIONS_FILE="deletions.jsonl"
# A user id as the portal writes one, str() of a uuid, or its 32 hex digits.
USER_ID='[0-9a-fA-F]{8}(-?[0-9a-fA-F]{4}){3}-?[0-9a-fA-F]{12}'
R2_RETENTION="30d"
# R2's free tier holds 10 GB; R2's oldest snapshots give way before 9.5.
R2_BUDGET_BYTES=9500000000
# restic's prune leaves up to 5% of a repository unused by default: the
# blobs of forgotten snapshots, which must not outlive R2's 30 days.
PRUNE="--prune --max-unused 0"
# Kept free for a restore, in KiB: 20 GiB.
MIN_FREE_KB=20971520

WORK=""
DRILL_CONTAINER=""
RUNNING=""
# When a snapshot run started, for its whole-run row in ops.backup_parts.
SNAPSHOT_STARTED=""
FAILED=""
MORNING=""

usage() {
    sed -n 's/^#   \(tigerduck-backup.sh \)/usage: \1/p' "$0" >&2
    exit 2
}

die() {
    echo "tigerduck-backup: error: $*" >&2
    exit 1
}

log() {
    echo "tigerduck-backup: $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"
}

drop_drill() {
    if [ -n "${DRILL_CONTAINER}" ]; then
        docker rm -f "${DRILL_CONTAINER}" >/dev/null 2>&1 || true
    fi
}

cleanup() {
    local status=$?
    drop_drill
    # The whole run, a run that could not start included, so the portal
    # sees two failed runs in a row as failed.
    if [ -n "${SNAPSHOT_STARTED}" ]; then
        record_part run_snapshot "${SNAPSHOT_STARTED}" "${status}" >/dev/null 2>&1 || true
    fi
    if [ -n "${WORK}" ]; then
        rm -rf "${WORK}"
    fi
    if [ "${status}" -ne 0 ] && [ -n "${RUNNING}" ]; then
        record last_failure_at "${RUNNING}" >/dev/null 2>&1 || true
    fi
}

# A kernel lock on fd 9, which this shell holds until it exits however it
# exits, so a killed run leaves nothing stale. macOS has no flock(1); its perl
# does it. A run that finds it taken is skipped and recorded as failed.
acquire_lock() {
    exec 9>>"${LOCK}"
    if ! perl -MFcntl=:flock -e 'open(my $fh, ">&=", 9) or die "fd 9: $!\n"; flock($fh, LOCK_EX | LOCK_NB) or exit 1'; then
        die "another run is still going; this one is skipped"
    fi
}

# Docker Desktop may still be starting after a reboot or a wake at 04:30.
wait_for_docker() {
    for _ in $(seq 1 60); do
        if docker info >/dev/null 2>&1; then
            return 0
        fi
        sleep 10
    done
    die "docker did not answer for 10 minutes"
}

# Parsed rather than sourced, so nothing else in them runs or is exported.
# The host-only file wins over .env.
env_value() {
    local file line value="" found=""
    for file in "${HOST_ENV_FILE}" "${ENV_FILE}"; do
        [ -r "${file}" ] || continue
        while IFS= read -r line || [ -n "${line}" ]; do
            case "${line}" in
                "$1="*) value="${line#*=}" found=1 ;;
            esac
        done <"${file}"
        [ -z "${found}" ] || break
    done
    value="${value%$'\r'}"
    case "${value}" in
        \"*\") value="${value#\"}" && value="${value%\"}" ;;
        \'*\') value="${value#\'}" && value="${value%\'}" ;;
    esac
    printf '%s' "${value}"
}

load_settings() {
    [ -r "${ENV_FILE}" ] || die "cannot read ${ENV_FILE}"
    local name missing=""
    for name in ${SETTINGS}; do
        unset "${name}"
        printf -v "${name}" '%s' "$(env_value "${name}")"
        [ -n "${!name}" ] || missing="${missing} ${name}"
    done
    [ -z "${missing}" ] || die "not set in ${HOST_ENV_FILE} or ${ENV_FILE}:${missing}"
    BUCKET="tigerduck_r2:${TIGERDUCK_BACKUP_S3_BUCKET}"
    REMOTE="${BUCKET}/${PREFIX}"
}

# .env reaches the backend and portal containers, so restic's settings are
# read from the host-only file alone.
load_restic_settings() {
    local name
    if grep -Eq '^[[:space:]]*(export[[:space:]]+)?TIGERDUCK_BACKUP_(RESTIC|FULL)_[A-Z_]*=.' "${ENV_FILE}"; then
        die "restic settings are in ${ENV_FILE}, which the containers read; move them to ${HOST_ENV_FILE}"
    fi
    for name in ${RESTIC_SETTINGS}; do
        unset "${name}"
        printf -v "${name}" '%s' "$(env_value "${name}")"
    done
    [ -n "${TIGERDUCK_BACKUP_RESTIC_PASSWORD}" ] ||
        die "not set in ${HOST_ENV_FILE}: TIGERDUCK_BACKUP_RESTIC_PASSWORD"
    RESTIC_TARGETS="r2"
    if [ -n "${TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY}" ]; then
        RESTIC_TARGETS="offsite r2"
    fi
}

require_tools() {
    local tool missing=""
    for tool in "$@"; do
        command -v "${tool}" >/dev/null 2>&1 || missing="${missing} ${tool}"
    done
    [ -z "${missing}" ] || die "not on PATH:${missing}"
}

# The remote comes from the environment only: no config file, no secret on argv.
r2() {
    RCLONE_CONFIG_TIGERDUCK_R2_TYPE=s3 \
    RCLONE_CONFIG_TIGERDUCK_R2_PROVIDER=Cloudflare \
    RCLONE_CONFIG_TIGERDUCK_R2_REGION=auto \
    RCLONE_CONFIG_TIGERDUCK_R2_NO_CHECK_BUCKET=true \
    RCLONE_CONFIG_TIGERDUCK_R2_ENDPOINT="${TIGERDUCK_BACKUP_S3_ENDPOINT}" \
    RCLONE_CONFIG_TIGERDUCK_R2_ACCESS_KEY_ID="${TIGERDUCK_BACKUP_S3_ACCESS_KEY_ID}" \
    RCLONE_CONFIG_TIGERDUCK_R2_SECRET_ACCESS_KEY="${TIGERDUCK_BACKUP_S3_SECRET_ACCESS_KEY}" \
        rclone --config /dev/null --quiet "$@"
}

# The passphrase comes on fd 3 from a builtin, never on a command line, which
# leaves stdin and stdout for the data. fd 9 is closed so a gpg-agent it
# starts cannot keep holding the lock.
gpg_with_passphrase() {
    gpg --batch --quiet --yes --pinentry-mode loopback --no-symkey-cache \
        --passphrase-fd 3 "$@" 3< <(printf '%s\n' "${TIGERDUCK_BACKUP_PASSPHRASE}") 9>&-
}

list_backups() {
    r2 lsf --files-only --max-depth 1 --include "${OBJECT_GLOB}" "${REMOTE}/" | sort
}

newest_backup() {
    local newest
    newest="$(list_backups | tail -n 1)" || die "listing ${REMOTE}/ failed"
    [ -n "${newest}" ] || die "no backups under ${REMOTE}/"
    printf '%s' "${newest}"
}

download() {
    r2 copyto "${REMOTE}/$1" "${WORK}/$1" || die "download of $1 failed"
}

# record last_success_at|last_failure_at backup|drill
record() {
    docker exec -i "${DB_CONTAINER}" psql -U tigerduck -d tigerduck -q \
        -v ON_ERROR_STOP=1 -v kind="$2" >/dev/null <<SQL
INSERT INTO ops.backup_status (kind, $1) VALUES (:'kind', now())
ON CONFLICT (kind) DO UPDATE SET $1 = EXCLUDED.$1;
SQL
}

# record_part KIND STARTED STATUS: one part's run, with the numbers it left in
# ${WORK}/detail-KIND; rows past 3 years go.
record_part() {
    local detail=""
    if [ -e "${WORK}/detail-$1" ]; then
        detail="$(cat "${WORK}/detail-$1")"
    fi
    docker exec -i "${DB_CONTAINER}" psql -U tigerduck -d tigerduck -q -v ON_ERROR_STOP=1 \
        -v kind="$1" -v started="$2" -v status="$3" -v detail="${detail}" >/dev/null <<'SQL'
INSERT INTO ops.backup_parts (kind, started_at, exit_status, detail)
VALUES (:'kind', :'started'::timestamptz, :'status'::int, NULLIF(:'detail', '')::jsonb);
DELETE FROM ops.backup_parts WHERE started_at < now() - interval '3 years';
SQL
}

record_success() {
    record last_success_at "$1" ||
        die "could not record the $1 in ops.backup_status (run ./start.sh so monitor-role creates it)"
    RUNNING=""
}

cmd_backup() {
    local name
    RUNNING=backup
    name="tigerduck-$(date -u +%Y%m%dT%H%M%SZ).dump.gpg"
    # Streamed, so no unencrypted dump touches the disk; custom format is
    # compressed already.
    docker exec "${DB_CONTAINER}" pg_dump -U tigerduck -d tigerduck --format=custom --no-owner |
        gpg_with_passphrase --symmetric --cipher-algo AES256 --compress-algo none \
            --output "${WORK}/${name}" ||
        die "pg_dump in ${DB_CONTAINER} or its encryption failed"
    r2 copyto "${WORK}/${name}" "${REMOTE}/${name}" || die "upload of ${name} failed"
    log "uploaded ${name} ($(wc -c <"${WORK}/${name}" | tr -d ' ') bytes)"
    rm -f "${WORK}/${name}"
    r2 delete --min-age "${RETENTION}" --max-depth 1 --include "${OBJECT_GLOB}" "${REMOTE}/" ||
        die "pruning backups older than ${RETENTION} failed"
    record_success backup
}

wait_for_drill_postgres() {
    for _ in $(seq 1 60); do
        # Over TCP: the image's init-time server listens on the socket only.
        if docker exec "${DRILL_CONTAINER}" pg_isready -q -h 127.0.0.1 -U tigerduck; then
            return 0
        fi
        sleep 1
    done
    die "the drill's postgres did not start within 60 s"
}

drill_sql() {
    docker exec "${DRILL_CONTAINER}" psql -U tigerduck -d tigerduck -X -A -t \
        -v ON_ERROR_STOP=1 -c "$1"
}

start_drill() {
    local orphan
    # Left by a killed run; the lock means no other drill is going.
    for orphan in $(docker ps -aq --filter name=tigerduck-backup-drill); do
        docker rm -f "${orphan}" >/dev/null
    done
    DRILL_CONTAINER="tigerduck-backup-drill-$$"
    # No network: nothing can reach this copy, and it can reach nothing.
    docker run -d --rm --name "${DRILL_CONTAINER}" --network none \
        -e POSTGRES_USER=tigerduck -e POSTGRES_DB=tigerduck \
        -e POSTGRES_HOST_AUTH_METHOD=trust "${DRILL_IMAGE}" >/dev/null ||
        die "could not start the drill container"
    wait_for_drill_postgres
}

# restore_dump FILE: a custom-format dump, encrypted, into the drill.
restore_dump() {
    # Roles are not in the dump; their grants would fail here.
    gpg_with_passphrase --decrypt "${WORK}/$1" |
        docker exec -i "${DRILL_CONTAINER}" pg_restore -U tigerduck -d tigerduck \
            --no-owner --no-privileges --exit-on-error ||
        die "decrypting or restoring $1 failed"
}

# check_restored WHAT: what every drill checks of the restored database.
check_restored() {
    local revision table count counts=""
    revision="$(drill_sql 'SELECT version_num FROM alembic_version')" ||
        die "the restored $1 has no alembic_version"
    [ -n "${revision}" ] || die "the restored $1 has an empty alembic_version"
    for table in ${DRILL_TABLES}; do
        count="$(drill_sql "SELECT count(*) FROM ${table}")" ||
            die "the restored $1 has no ${table} table"
        counts="${counts} ${table}=${count}"
    done
    docker rm -f "${DRILL_CONTAINER}" >/dev/null 2>&1 || true
    DRILL_CONTAINER=""
    log "drill restored $1: alembic=${revision}${counts}"
}

cmd_drill() {
    local name
    RUNNING=drill
    name="$(newest_backup)"
    download "${name}"
    start_drill
    restore_dump "${name}"
    check_restored "${name}"
    record_success drill
}

cmd_fetch() {
    local name="${1:-}"
    if [ -z "${name}" ]; then
        name="$(newest_backup)"
    fi
    case "${name}" in
        */* | ..*) die "not a backup name: ${name}" ;;
    esac
    [ ! -e "${name%.gpg}" ] || die "${name%.gpg} exists already"
    download "${name}"
    gpg_with_passphrase --output "${name%.gpg}" --decrypt "${WORK}/${name}" ||
        die "decrypting ${name} failed"
    log "wrote $(pwd)/${name%.gpg}"
}

# restic on TARGET (offsite or r2). Its settings go in the environment, never
# on a command line; fd 9 is closed, as for gpg.
restic_on() {
    local target="$1"
    shift
    case "${target}" in
        offsite)
            [ -n "${TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY}" ] ||
                die "no off-site repository: TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY is not set"
            (
                # A rest-server certificate no public authority signed.
                if [ -n "${TIGERDUCK_BACKUP_RESTIC_OFFSITE_CACERT}" ]; then
                    export RESTIC_CACERT="${TIGERDUCK_BACKUP_RESTIC_OFFSITE_CACERT}"
                fi
                RESTIC_REPOSITORY="${TIGERDUCK_BACKUP_RESTIC_OFFSITE_REPOSITORY}" \
                RESTIC_REST_USERNAME="${TIGERDUCK_BACKUP_RESTIC_OFFSITE_USER}" \
                RESTIC_REST_PASSWORD="${TIGERDUCK_BACKUP_RESTIC_OFFSITE_PASSWORD}" \
                RESTIC_PASSWORD="${TIGERDUCK_BACKUP_RESTIC_PASSWORD}" \
                    restic "$@" 9>&-
            )
            ;;
        r2)
            RESTIC_REPOSITORY="s3:${TIGERDUCK_BACKUP_S3_ENDPOINT%/}/${TIGERDUCK_BACKUP_S3_BUCKET}/${RESTIC_PREFIX}" \
            AWS_ACCESS_KEY_ID="${TIGERDUCK_BACKUP_S3_ACCESS_KEY_ID}" \
            AWS_SECRET_ACCESS_KEY="${TIGERDUCK_BACKUP_S3_SECRET_ACCESS_KEY}" \
            AWS_DEFAULT_REGION=auto \
            RESTIC_PASSWORD="${TIGERDUCK_BACKUP_RESTIC_PASSWORD}" \
                restic "$@" 9>&-
            ;;
        *) die "not a restic target: ${target} (offsite or r2)" ;;
    esac
}

# json_field FIELD JSON: a top-level string or number of a JSON object,
# however it is laid out; empty when it is missing or the JSON is not valid.
json_field() {
    printf '%s' "$2" | perl -MJSON::PP -0777 -e '
        my $doc = eval { JSON::PP->new->decode(scalar <STDIN>) };
        my $value = ref $doc eq "HASH" ? $doc->{$ARGV[0]} : undef;
        print $value if defined $value && !ref $value;' "$1"
}

# r2_usage [PATH]: "<objects> <bytes>" under PATH, by default the whole
# bucket, the nightly dumps included.
r2_usage() {
    local size count bytes
    size="$(r2 size --json "${1:-${BUCKET}}")" || die "measuring ${1:-${BUCKET}} failed"
    count="$(json_field count "${size}")"
    bytes="$(json_field bytes "${size}")"
    case "${count}" in '' | *[!0-9]*) die "rclone size gave no object count: ${size}" ;; esac
    case "${bytes}" in '' | *[!0-9]*) die "rclone size gave no byte count: ${size}" ;; esac
    printf '%s %s' "${count}" "${bytes}"
}

# r2_snapshots TAG: how many snapshots R2 holds with TAG.
r2_snapshots() {
    local count
    count="$(restic_on r2 snapshots --json --tag "$1" | { grep -o '"short_id"' || true; } | wc -l | tr -d ' ')" ||
        die "listing the R2 snapshots failed"
    printf '%s' "${count}"
}

# keep_r2_within_budget EXTRA: forget the oldest of R2's database snapshots
# and of its deletion logs, one of each at a time, until the bucket and EXTRA
# more bytes (less than zero for a file it replaces) fit in R2_BUDGET_BYTES.
# It keeps one of each, and forgets nothing when the rest of the bucket
# alone does not fit. A forget is recorded as a failed r2_budget: the morning
# prune leaves nothing much past 30 days, so the guard cuts into them.
over_budget() {
    : >"${WORK}/r2_budget_failed"
    record last_failure_at r2_budget || true
    die "$@"
}

keep_r2_within_budget() {
    local usage bytes outside count logs previous=""
    : >"${WORK}/r2_budget_checked"
    while :; do
        usage="$(r2_usage)"
        bytes="${usage#* }"
        [ $((bytes + $1)) -gt "${R2_BUDGET_BYTES}" ] || return 0
        usage="$(r2_usage "${BUCKET}/${RESTIC_PREFIX}")"
        outside=$((bytes - ${usage#* }))
        [ $((outside + $1)) -le "${R2_BUDGET_BYTES}" ] ||
            over_budget "R2 holds ${outside} bytes outside the restic repository; with $1 more that is over the budget of ${R2_BUDGET_BYTES}"
        count="$(r2_snapshots database)"
        logs="$(r2_snapshots deletions)"
        [ "${logs}" -le "${count}" ] || count="${logs}"
        [ "${count}" -gt 1 ] ||
            over_budget "R2 holds ${bytes} bytes with ${count} database snapshot left, over the budget of ${R2_BUDGET_BYTES}"
        [ -z "${previous}" ] || [ "${count}" -lt "${previous}" ] ||
            over_budget "forgetting R2's oldest database snapshot left ${count}"
        previous="${count}"
        log "R2 holds ${bytes} bytes: forgetting its oldest database snapshot and deletion log"
        : >"${WORK}/r2_budget_failed"
        record last_failure_at r2_budget || true
        # Grouped by tag, so each tag keeps its newest count - 1.
        restic_on r2 forget --tag database --tag deletions --group-by tags \
            --keep-last $((count - 1)) ${PRUNE} >/dev/null ||
            over_budget "forgetting R2's oldest snapshot failed"
    done
}

# record_snapshot TARGET ID ADDED STORED [OBJECTS BYTES]
record_snapshot() {
    docker exec -i "${DB_CONTAINER}" psql -U tigerduck -d tigerduck -q -v ON_ERROR_STOP=1 \
        -v target="$1" -v id="$2" -v added="$3" -v stored="$4" \
        -v objects="${5:-}" -v bytes="${6:-}" >/dev/null <<'SQL'
INSERT INTO ops.backup_snapshots
    (target, snapshot_id, added_bytes, stored_bytes, bucket_objects, bucket_bytes)
VALUES (:'target', :'id', :'added'::bigint, :'stored'::bigint,
        NULLIF(:'objects', '')::bigint, NULLIF(:'bytes', '')::bigint);
SQL
}

# deletions_volume: the compose volume of the deletion log, by its labels.
deletions_volume() {
    local volume
    volume="$(docker volume ls -q --filter "label=com.docker.compose.project=${COMPOSE_PROJECT}" \
        --filter "label=com.docker.compose.volume=${DELETIONS_VOLUME}")" ||
        die "listing the docker volumes failed"
    [ -n "${volume}" ] || die "no ${DELETIONS_VOLUME} volume: run ./start.sh with a backend that keeps the deletion log"
    printf '%s' "${volume}"
}

# read_deletions VOLUME: the account deletion log, empty while the portal has
# written none, read in a container of its own with no network and the
# volume read-only, which needs neither the backend nor the portal up.
read_deletions() {
    docker run --rm --network none -v "$1:/deletions:ro" --entrypoint sh "${DRILL_IMAGE}" \
        -c "test ! -e /deletions/${DELETIONS_FILE} || cat /deletions/${DELETIONS_FILE}"
}

# deletion_ids FILE [UNREAD]: the accounts and the ended pen pal pairings the
# deletion log FILE names, one id a line as 32 lowercase hex digits; UNREAD
# gets every other line that is not blank. A line names one when it is a JSON
# object whose user_id, or else pen_pal_pairing (server/pen_pals/endings.py),
# is a uuid in a form the backend reads (uuid.UUID in
# server/auth/deletions.py): urn: and uuid: dropped, braces at the ends
# stripped, hyphens dropped, 32 hex digits left. A line a killed portal cut
# off names none.
deletion_ids() {
    perl -MJSON::PP -e '
        open my $log, "<", $ARGV[0] or die "$ARGV[0]: $!\n";
        my $unread;
        if (defined $ARGV[1]) { open $unread, ">", $ARGV[1] or die "$ARGV[1]: $!\n"; }
        while (my $line = <$log>) {
            my $doc = eval { JSON::PP->new->decode($line) };
            my $id = ref $doc eq "HASH" ? $doc->{user_id} // $doc->{pen_pal_pairing} : undef;
            my $hex = defined $id && !ref $id ? $id : "";
            $hex =~ s/urn:|uuid://g;
            $hex =~ s/\A[{}]+|[{}]+\z//g;
            $hex =~ tr/-//d;
            if ($hex =~ /\A[0-9a-fA-F]{32}\z/) {
                print lc($hex), "\n";
            } elsif ($unread && $line =~ /\S/) {
                chomp $line;
                print $unread "$line\n";
            }
        }
        close $log or die "$ARGV[0]: $!\n";
        !$unread || close $unread or die "$ARGV[1]: $!\n";' "$@"
}

# deletion_log_kept TARGET: whether the run's copy of the deletion log keeps
# all that TARGET's latest deletion snapshot holds: every account it names,
# and every other line, whole or as the start of one a read caught half
# written, since the backend may read an account from a line this script
# cannot; 2 when it does not, 1 when TARGET cannot tell. The portal only
# appends to the log, so one gone means a lost or recreated volume, and
# storing the copy would make it the `latest` the restore runbook puts back.
deletion_log_kept() {
    local listed
    listed="$(restic_on "$1" snapshots --json --tag deletions --latest 1)" || return 1
    # No deletion snapshot yet: an empty list, [] or null.
    case "$(printf '%s' "${listed}" | tr -d '[:space:][]')" in '' | null) return 0 ;; esac
    restic_on "$1" dump --tag deletions latest "/${DELETIONS_FILE}" >"${WORK}/deletions.previous" ||
        return 1
    deletion_ids "${WORK}/deletions.previous" "${WORK}/deletions.previous.unread" \
        >"${WORK}/deletions.previous.ids" || return 1
    # grep exits 1 when it selects no line and 2 when it fails.
    grep -vxF -f "${WORK}/deletions.current.ids" "${WORK}/deletions.previous.ids" \
        >"${WORK}/deletions.lost" || [ "$?" -eq 1 ] || return 1
    perl -e '
        open my $log, "<", $ARGV[0] or die "$ARGV[0]: $!\n";
        my @lines = <$log>;
        open my $unread, "<", $ARGV[1] or die "$ARGV[1]: $!\n";
        while (my $line = <$unread>) {
            chomp $line;
            print "$line\n" unless grep { index($_, $line) == 0 } @lines;
        }' "${WORK}/deletions.current" "${WORK}/deletions.previous.unread" \
        >>"${WORK}/deletions.lost" || return 1
    if [ -s "${WORK}/deletions.lost" ]; then
        echo "tigerduck-backup: error: the account deletion log lacks $(grep -c '' "${WORK}/deletions.lost") entries of the last one in $1; put it back from that snapshot (deploy/backup/README.md, Restore) before the next run" >&2
        return 2
    fi
}

# read_deletion_log TARGET: the account deletion log, read into
# WORK/deletions.current after TARGET's dump, so that it names every account
# deleted before the dump ended, and checked against TARGET's latest. restic
# refuses an empty stream, so the copy starts with a newline, as each portal
# write does; a volume with no log yet is that alone. An account brought
# back on purpose (MIGRATE.md 4.8.0) may go from the log once
# TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID names it.
read_deletion_log() {
    local volume
    volume="$(deletions_volume)" || return 1
    { echo && read_deletions "${volume}"; } >"${WORK}/deletions.current" || return 1
    deletion_ids "${WORK}/deletions.current" >"${WORK}/deletions.current.ids" || return 1
    if [ -n "${TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID:-}" ]; then
        if [[ ! "${TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID}" =~ ^${USER_ID}$ ]]; then
            echo "tigerduck-backup: error: TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID is not a user id" >&2
            return 1
        fi
        printf '%s\n' "${TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID}" | tr 'A-F' 'a-f' | tr -d '-' \
            >>"${WORK}/deletions.current.ids"
    fi
    deletion_log_kept "$1"
}

# snapshot_to TARGET: a plain dump, uncompressed so that restic finds what the
# last one already holds; restic compresses and encrypts it. A dump that
# fails leaves no snapshot. Privileges name roles a restore may not have;
# monitor-role grants them again at start.
snapshot_to() {
    local target="$1" output summary id added stored usage objects="" bytes=""
    if [ "${target}" = r2 ]; then
        keep_r2_within_budget 0
    fi
    output="$(restic_on "${target}" backup --json --host tigerduck --tag database \
        --stdin-filename "${SNAPSHOT_FILE}" --stdin-from-command -- \
        docker exec "${DB_CONTAINER}" pg_dump -U tigerduck -d tigerduck \
        --format=plain --no-owner --no-privileges)" || {
        printf '%s\n' "${output}" | tail -n 5 >&2
        die "the snapshot into ${target} failed"
    }
    summary="$(printf '%s\n' "${output}" | grep '"message_type":"summary"' | tail -n 1)" ||
        die "restic reported no summary of the snapshot into ${target}"
    id="$(json_field snapshot_id "${summary}")"
    [ -n "${id}" ] || die "restic reported no snapshot in ${target}"
    : >"${WORK}/dumped-${target}"
    added="$(json_field data_added "${summary}")"
    stored="$(json_field data_added_packed "${summary}")"
    log "snapshot ${id} in ${target}: added to the repository ${added} bytes (${stored} stored)"
    if [ "${target}" = r2 ]; then
        # Again with the new snapshot in.
        keep_r2_within_budget 0
        usage="$(r2_usage)"
        objects="${usage% *}"
        bytes="${usage#* }"
        log "R2 holds ${objects} objects, ${bytes} bytes"
    fi
    record_snapshot "${target}" "${id}" "${added}" "${stored}" "${objects}" "${bytes}" ||
        die "could not record the snapshot in ops.backup_snapshots (run ./start.sh so monitor-role creates it)"
    if [ "${target}" = r2 ] && [ -n "${MORNING}" ]; then
        restic_on r2 forget --keep-within "${R2_RETENTION}" ${PRUNE} >/dev/null ||
            die "forgetting R2's snapshots past ${R2_RETENTION} failed"
    fi
}

# store_deletion_log TARGET: the account deletion log, read and checked after
# TARGET's dump, in a snapshot of its own beside it, since restic cannot take
# a stream and a file into one.
store_deletion_log() {
    read_deletion_log "$1" &&
        restic_on "$1" backup --quiet --host tigerduck --tag deletions \
            --stdin --stdin-filename "${DELETIONS_FILE}" <"${WORK}/deletions.current" ||
        die "the snapshot of the account deletion log into $1 failed"
    if [ "$1" = r2 ]; then
        keep_r2_within_budget 0
    fi
}

full_files_in_r2() {
    r2 lsf --files-only --max-depth 1 --include "${OBJECT_GLOB}" "${BUCKET}/${FULL_PREFIX}/" ||
        die "listing the full files in R2 failed"
}

# The week's full file: a compressed dump, encrypted as the nightly ones are.
# R2 keeps the newest only; the off-site target keeps each, and prunes them
# itself after 3 years.
cmd_full() {
    local name size usage olds old
    name="tigerduck-$(date -u +%Y%m%dT%H%M%SZ).dump.gpg"
    docker exec "${DB_CONTAINER}" pg_dump -U tigerduck -d tigerduck --format=custom --no-owner |
        gpg_with_passphrase --symmetric --cipher-algo AES256 --compress-algo none \
            --output "${WORK}/${name}" ||
        die "pg_dump in ${DB_CONTAINER} or its encryption failed"
    size="$(wc -c <"${WORK}/${name}" | tr -d ' ')"
    printf '{"bytes": %s}' "${size}" >"${WORK}/detail-full"
    if [ -n "${TIGERDUCK_BACKUP_FULL_OFFSITE_REMOTE}" ]; then
        rclone --config /dev/null --quiet copyto "${WORK}/${name}" \
            "${TIGERDUCK_BACKUP_FULL_OFFSITE_REMOTE%/}/${name}" ||
            die "upload of ${name} off-site failed"
    else
        log "no off-site target for full files: TIGERDUCK_BACKUP_FULL_OFFSITE_REMOTE is not set"
    fi
    # Less last week's, which it replaces.
    usage="$(r2_usage "${BUCKET}/${FULL_PREFIX}")"
    keep_r2_within_budget $((size - ${usage#* }))
    r2 copyto "${WORK}/${name}" "${BUCKET}/${FULL_PREFIX}/${name}" ||
        die "upload of ${name} to R2 failed"
    olds="$(full_files_in_r2)"
    for old in ${olds}; do
        if [ "${old}" != "${name}" ]; then
            r2 deletefile "${BUCKET}/${FULL_PREFIX}/${old}" || die "deleting ${old} from R2 failed"
        fi
    done
    rm -f "${WORK}/${name}"
    log "stored the full file ${name} (${size} bytes)"
}

drill_full() {
    local name
    name="$(full_files_in_r2 | sort | tail -n 1)"
    [ -n "${name}" ] || die "no full file under ${BUCKET}/${FULL_PREFIX}/"
    r2 copyto "${BUCKET}/${FULL_PREFIX}/${name}" "${WORK}/${name}" || die "download of ${name} failed"
    start_drill
    restore_dump "${name}"
    rm -f "${WORK}/${name}"
    check_restored "full file ${name}"
}

# drill_snapshot TARGET: TARGET's latest dump into the drill, and its latest
# deletion log read back.
drill_snapshot() {
    local deletions lines
    start_drill
    restic_on "$1" dump --tag database latest "/${SNAPSHOT_FILE}" |
        docker exec -i "${DRILL_CONTAINER}" psql -U tigerduck -d tigerduck -X -q \
            -v ON_ERROR_STOP=1 >/dev/null ||
        die "restoring the latest snapshot in $1 failed"
    check_restored "latest snapshot in $1"
    restic_on "$1" dump --tag deletions latest "/${DELETIONS_FILE}" >"${WORK}/${DELETIONS_FILE}" ||
        die "reading the latest deletion log in $1 failed"
    deletions="$(deletion_ids "${WORK}/${DELETIONS_FILE}")" ||
        die "reading the latest deletion log in $1 failed"
    deletions="$(printf '%s' "${deletions}" | grep -c '' || true)"
    # The portal starts each write with a newline.
    lines="$(grep -c . "${WORK}/${DELETIONS_FILE}" || true)"
    rm -f "${WORK}/${DELETIONS_FILE}"
    # A line a killed portal cut off stays; the portal and the backend skip it.
    [ "${lines}" -eq 0 ] || [ "${deletions}" -gt 0 ] ||
        die "the latest deletion log in $1 names no account or pairing in its ${lines} lines"
    log "the latest deletion log in $1 names ${deletions} accounts and pairings, $((lines - deletions)) lines none"
}

# A maintainer prunes the off-site repository by hand each month
# (deploy/backup/README.md), since its delete rights and the password stay
# off every machine that runs unattended. Its oldest snapshot past 3 years
# and 40 days means a prune was missed.
check_offsite_age() {
    local oldest overdue
    oldest="$(restic_on offsite snapshots --json | { grep -o '"time":"[^"]*"' || true; } | sort | head -n 1)" ||
        die "listing the off-site snapshots failed"
    oldest="${oldest#\"time\":\"}"
    oldest="${oldest%\"}"
    [ -n "${oldest}" ] || return 0
    overdue="$(docker exec -i "${DB_CONTAINER}" psql -U tigerduck -d tigerduck -X -A -t \
        -v ON_ERROR_STOP=1 -v oldest="${oldest}" <<'SQL'
SELECT :'oldest'::timestamptz < now() - interval '3 years 40 days';
SQL
)" || die "could not compare the off-site repository's oldest snapshot, ${oldest}"
    [ "${overdue}" = f ] ||
        die "the off-site repository's oldest snapshot, ${oldest}, is over 3 years old: prune it (deploy/backup/README.md)"
    log "the off-site repository's oldest snapshot is from ${oldest}"
}

check_repository() {
    restic_on "$1" check --read-data-subset=10% || die "restic check of $1 failed"
    log "restic check of $1 passed"
}

# Room for a restore, on the host's disk and in the database's volume.
check_disk() {
    local host db
    host="$(df -Pk "${REPO_DIR}" | awk 'NR == 2 { print $4 }')"
    db="$(docker exec "${DB_CONTAINER}" df -Pk /var/lib/postgresql/data | awk 'NR == 2 { print $4 }')"
    case "${host}" in '' | *[!0-9]*) die "could not read the host's free space" ;; esac
    case "${db}" in '' | *[!0-9]*) die "could not read the database volume's free space" ;; esac
    printf '{"host_free_kb": %s, "db_free_kb": %s}' "${host}" "${db}" >"${WORK}/detail-disk"
    log "free for a restore: host $((host / 1048576)) GiB, database volume $((db / 1048576)) GiB"
    [ "${host}" -ge "${MIN_FREE_KB}" ] && [ "${db}" -ge "${MIN_FREE_KB}" ] ||
        die "under $((MIN_FREE_KB / 1048576)) GiB free for a restore"
}

# part KIND FUNCTION ARGS...: one part of a run, in a subshell, so that a part
# that fails leaves the others running. Its outcome goes to
# ops.backup_status under KIND.
part() {
    local kind="$1" status started
    shift
    started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    set +e
    (
        trap drop_drill EXIT
        set -e
        "$@"
    )
    status=$?
    set -e
    record_part "${kind}" "${started}" "${status}" ||
        echo "tigerduck-backup: error: could not log the ${kind} in ops.backup_parts" >&2
    if [ "${status}" -eq 0 ]; then
        # Not a die: the parts after this one, a deletion log among them, still run.
        record last_success_at "${kind}" || {
            echo "tigerduck-backup: error: could not record the ${kind} in ops.backup_status (run ./start.sh so monitor-role creates it)" >&2
            record last_failure_at "${kind}" || true
            FAILED="${FAILED} ${kind}"
        }
    else
        record last_failure_at "${kind}" || true
        FAILED="${FAILED} ${kind}"
    fi
}

# The full file's drill restores the newest in R2, which is last week's when
# this run's full file failed, and a snapshot's drill the latest, which is an
# older one when this run's snapshot into that repository failed; those
# drills fail with them.
drill_restic() {
    local target
    case "${FAILED} " in
        *" full "*) part drill_full die "this week's full file was not stored" ;;
        *) part drill_full drill_full ;;
    esac
    for target in ${RESTIC_TARGETS}; do
        case "${FAILED} " in
            *" snapshot_${target} "* | *" deletions_${target} "*)
                part "drill_snapshot_${target}" die "this run's snapshot or deletion log into ${target} failed" ;;
            *) part "drill_snapshot_${target}" drill_snapshot "${target}" ;;
        esac
    done
}

check_all() {
    local target
    for target in ${RESTIC_TARGETS}; do
        part "check_${target}" check_repository "${target}"
    done
}

# record_run KIND PREFIX: KIND, a whole run of the parts named PREFIX*, as
# they went in this run.
record_run() {
    case "${FAILED} " in
        *" $2"*) record last_failure_at "$1" || true ;;
        *) record last_success_at "$1" ||
            die "could not record the $1 in ops.backup_status (run ./start.sh so monitor-role creates it)" ;;
    esac
}

cmd_snapshot() {
    local target minute
    # The 06:30 run, or that run started late after the Mac slept: between
    # 06:30 and 14:30. A 22:30 run started after midnight is not one.
    minute=$((10#$(date +%H) * 60 + 10#$(date +%M)))
    if [ "${minute}" -ge 390 ] && [ "${minute}" -lt 870 ]; then
        MORNING=1
    fi
    part disk check_disk
    for target in ${RESTIC_TARGETS}; do
        part "snapshot_${target}" snapshot_to "${target}"
        # Beside a dump that landed, though its bookkeeping failed after.
        if [ -e "${WORK}/dumped-${target}" ]; then
            part "deletions_${target}" store_deletion_log "${target}"
        fi
    done
    if [ -n "${MORNING}" ] && [ "$(date +%u)" = 7 ]; then
        part full cmd_full
        drill_restic
        record_run drill-restic drill_
        case " ${RESTIC_TARGETS} " in
            *" offsite "*) part offsite_prune check_offsite_age ;;
        esac
        if [ "$(date +%d)" -le 7 ]; then
            check_all
            record_run check check_
        fi
    fi
}

main() {
    [ "$#" -ge 1 ] || usage
    local command="$1"
    shift
    case "${command}" in
        backup | drill | nightly | list | snapshot | full | drill-restic | check)
            [ "$#" -eq 0 ] || usage ;;
        fetch) [ "$#" -le 1 ] || usage ;;
        restic) [ "$#" -ge 2 ] || usage ;;
        *) usage ;;
    esac

    # Set before the checks, so a run that cannot start is recorded as failed.
    case "${command}" in
        backup | nightly) RUNNING=backup ;;
        drill) RUNNING=drill ;;
        snapshot | full | drill-restic | check) RUNNING="${command}" ;;
    esac
    if [ "${command}" = snapshot ]; then
        SNAPSHOT_STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    fi
    trap cleanup EXIT
    trap 'exit 130' INT TERM HUP

    load_settings
    case "${command}" in
        list) require_tools rclone ;;
        fetch) require_tools rclone gpg ;;
        restic) require_tools restic ;;
        backup | drill | nightly) require_tools rclone gpg docker ;;
        *) require_tools rclone gpg docker restic ;;
    esac
    case "${command}" in
        snapshot | full | drill-restic | check | restic) load_restic_settings ;;
    esac

    case "${command}" in
        list | fetch | restic) ;;
        *)
            acquire_lock
            # Work dirs a killed run left behind.
            find "${TMP_BASE}" -maxdepth 1 -type d -name 'tigerduck-backup.*' -mtime +0 \
                -exec rm -rf {} + 2>/dev/null || true
            wait_for_docker
            ;;
    esac
    WORK="$(mktemp -d "${TMP_BASE%/}/tigerduck-backup.XXXXXX")"

    case "${command}" in
        backup) cmd_backup ;;
        drill) cmd_drill ;;
        nightly)
            part disk check_disk
            cmd_backup
            if [ "$(date +%u)" = 7 ]; then
                cmd_drill
            fi
            ;;
        list) list_backups ;;
        fetch) cmd_fetch "$@" ;;
        snapshot) cmd_snapshot ;;
        full) part full cmd_full ;;
        drill-restic) drill_restic ;;
        check) check_all ;;
        restic) restic_on "$@" ;;
    esac
    if [ -e "${WORK}/r2_budget_checked" ] && [ ! -e "${WORK}/r2_budget_failed" ]; then
        record last_success_at r2_budget || true
    fi
    [ -z "${FAILED}" ] || die "failed:${FAILED}"
    # A run of parts is recorded whole too, so that a run that could not
    # start is cleared by the next that succeeds.
    if [ -n "${RUNNING}" ]; then
        record_success "${RUNNING}"
    fi
}

main "$@"
