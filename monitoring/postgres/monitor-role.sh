#!/bin/sh
# Create or refresh the read-only `tigerduck_monitor` role that
# postgres-exporter and Grafana's SQL panels log in as.
#
# Run by the one-shot `monitor-role` compose service on every `up`, so an
# existing volume, a fresh one after clean-db.sh, and a changed
# TIGERDUCK_MONITOR_DB_PASSWORD all end up with a correct role. Roles live
# outside pg_dump's per-database output, so a portal import doesn't touch it.
#
# pg_monitor        — pg_stat_activity with every session's query, plus the
#                     stats views the exporter reads.
# pg_read_all_data  — SELECT on every table, present and future, for SQL
#                     panels. Grafana runs whatever SQL a panel holds, so the
#                     login must not be able to write; read-only transactions
#                     are the second guard.
# CONNECTION LIMIT  — a runaway dashboard can't eat into the 100 connections
#                     the backend and portal share.
# statement_timeout — a query can't hold its locks for long: an ALTER TABLE
#                     from a migration, or the portal's restore, would queue
#                     behind it and every backend query on that table behind
#                     the ALTER.
# lock_timeout      — and one stuck behind such an ALTER gives up instead of
#                     adding to the queue.
#
# Also creates ops.backup_status, where deploy/backup/tigerduck-backup.sh
# records its last success and failure for sql-exporter, and
# ops.backup_snapshots, where it records what each restic snapshot added, and
# ops.backup_parts, where it logs each part of a run for the portal.
# They live outside Alembic's schema, so autogenerate never proposes dropping
# them.
#
# And the pg_stat_statements extension, in a schema of its own, stats. In
# public its views would read to the portal's restore as views the dump
# lacks, to be dropped; in ops, a dump from before the extension could not be
# restored, since its DROP SCHEMA ops would find the extension inside. The
# server loads the library at start (docker-compose.yml); pg_monitor reads it.
set -eu

: "${MONITOR_DB_PASSWORD:?TIGERDUCK_MONITOR_DB_PASSWORD is not set in .env. ./start.sh generates one; or add it yourself: python -c 'import secrets; print(secrets.token_urlsafe(32))'}"

psql -v ON_ERROR_STOP=1 -v pw="$MONITOR_DB_PASSWORD" <<'SQL'
-- Re-granting an existing membership is a NOTICE on every run after the first.
SET client_min_messages = warning;
-- pg_stat_statements keeps a utility statement's text as written, the
-- password below included. docker-compose.yml turns that off for the server;
-- this covers one started without it.
SET pg_stat_statements.track_utility = off;
SELECT 'CREATE ROLE tigerduck_monitor'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'tigerduck_monitor')
\gexec
ALTER ROLE tigerduck_monitor
    WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 10
    PASSWORD :'pw';
ALTER ROLE tigerduck_monitor SET default_transaction_read_only = on;
ALTER ROLE tigerduck_monitor SET statement_timeout = '30s';
ALTER ROLE tigerduck_monitor SET lock_timeout = '5s';
GRANT pg_monitor, pg_read_all_data TO tigerduck_monitor;
CREATE SCHEMA IF NOT EXISTS stats;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements SCHEMA stats;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE TABLE IF NOT EXISTS ops.backup_status (
    kind text PRIMARY KEY,
    last_success_at timestamptz,
    last_failure_at timestamptz
);
-- added_bytes before compression, stored_bytes after; the bucket's objects and
-- bytes after an R2 snapshot.
CREATE TABLE IF NOT EXISTS ops.backup_snapshots (
    taken_at timestamptz NOT NULL DEFAULT now(),
    target text NOT NULL,
    snapshot_id text NOT NULL,
    added_bytes bigint NOT NULL,
    stored_bytes bigint NOT NULL,
    bucket_objects bigint,
    bucket_bytes bigint,
    PRIMARY KEY (target, snapshot_id)
);
-- kind is the script's part (snapshot_r2, full, drill_full, check_offsite,
-- disk, ...); detail its numbers, such as the full file's bytes.
CREATE TABLE IF NOT EXISTS ops.backup_parts (
    id bigserial PRIMARY KEY,
    kind text NOT NULL,
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL DEFAULT now(),
    exit_status integer NOT NULL,
    detail jsonb
);
CREATE INDEX IF NOT EXISTS backup_parts_kind_started ON ops.backup_parts (kind, started_at DESC);
SQL

echo "[monitor-role] tigerduck_monitor is ready"
