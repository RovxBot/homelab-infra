-- Owner-approved use only. Requires the full reviewed history hash and a sourced timestamp.
-- psql variables: history_sha256, approved_timestamp, commit_repair (default false).
\set ON_ERROR_STOP on
\if :{?commit_repair}
\else
\set commit_repair false
\endif

BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';
LOCK TABLE public.kysely_migrations IN ACCESS EXCLUSIVE MODE;
SELECT set_config('immich_repair.history_sha256', :'history_sha256', true),
       set_config('immich_repair.approved_timestamp', :'approved_timestamp', true)
\gset
DO $repair$
DECLARE
  migration_name constant text := '1744991379464-AddNotificationsTable';
  iso_utc constant text := '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[.][0-9]{3}Z$';
  approved_timestamp text := current_setting('immich_repair.approved_timestamp');
  actual_history text;
  affected_rows integer;
BEGIN
  IF current_database() <> 'immich' OR current_setting('server_version_num')::integer / 10000 <> 14 THEN
    RAISE EXCEPTION 'Expected the Immich PostgreSQL 14 database';
  END IF;
  IF EXISTS (
    SELECT FROM pg_stat_activity
    WHERE datname = current_database() AND backend_type = 'client backend'
      AND pid <> pg_backend_pid()
  ) THEN
    RAISE EXCEPTION 'Other database client sessions are present';
  END IF;

  SELECT encode(sha256(convert_to(
    jsonb_agg(jsonb_build_array(name, "timestamp") ORDER BY name COLLATE "C")::text,
    'UTF8')), 'hex')
  INTO actual_history
  FROM public.kysely_migrations;
  IF actual_history IS DISTINCT FROM current_setting('immich_repair.history_sha256') THEN
    RAISE EXCEPTION 'Migration history differs from the reviewed export';
  END IF;

  IF approved_timestamp !~ iso_utc OR
     to_char(approved_timestamp::timestamptz AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
       <> approved_timestamp THEN
    RAISE EXCEPTION 'The approved timestamp must be a canonical UTC instant';
  END IF;

  UPDATE public.kysely_migrations
  SET "timestamp" = approved_timestamp
  WHERE name = migration_name AND "timestamp" = '1744991379464';
  GET DIAGNOSTICS affected_rows = ROW_COUNT;
  IF affected_rows <> 1 THEN
    RAISE EXCEPTION 'Expected one matching history row, found %', affected_rows;
  END IF;

  IF EXISTS (
    SELECT FROM public.kysely_migrations
    WHERE "timestamp" IS NULL OR "timestamp" !~ iso_utc OR
          to_char("timestamp"::timestamptz AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
            <> "timestamp"
  ) THEN
    RAISE EXCEPTION 'Additional noncanonical timestamp(s) require review';
  END IF;
  -- Reject ties conservatively. Kysely uses a locale-sensitive tie breaker.
  IF EXISTS (
    SELECT FROM (
      SELECT "timestamp", lag("timestamp") OVER (ORDER BY name COLLATE "C") AS preceding
      FROM public.kysely_migrations
    ) AS ordered WHERE "timestamp" COLLATE "C" <= preceding COLLATE "C"
  ) THEN
    RAISE EXCEPTION 'Execution order needs separate review';
  END IF;
  RAISE NOTICE 'Validated one timestamp update';
END;
$repair$;

SELECT name, "timestamp"
FROM public.kysely_migrations WHERE name = '1744991379464-AddNotificationsTable';

\if :commit_repair
COMMIT;
\else
ROLLBACK;
\endif
