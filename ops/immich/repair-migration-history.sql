-- Run from psql with history_sha256 set to the reviewed inspect.sql fingerprint.
-- Preview is read-only. Pass -v commit_repair=true only after owner approval.
\set ON_ERROR_STOP on
\if :{?commit_repair}
\else
\set commit_repair false
\endif

SELECT :'commit_repair'::boolean AS apply_repair
\gset
\if :apply_repair
BEGIN ISOLATION LEVEL READ COMMITTED READ WRITE;
\else
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
\endif
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';
SET LOCAL search_path = pg_catalog;

SELECT set_config('immich_repair.history_sha256', :'history_sha256', true)
\gset

DO $repair$
DECLARE
  -- First 104 v4.0.0 provider keys, in C order, each terminated with a newline.
  provider_prefix_sha constant text := 'bebdd36b005e17dc1c55914f8ae3df968dc7bfa717f9ede2667f71b1bbd4b32c';
  last_numeric constant text := '1762297277677-AddPluginAndWorkflowTables';
  iso_pattern constant text := '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[.][0-9]{3}Z$';
  iso_format constant text := 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"';
  source_count integer;
  source_sha text;
  names_sha text;
  invalid_names text;
  planned_history jsonb;
  planned_count integer;
  changes text;
  inversions text;
  ties text;
  updated_count integer;
  updated_history jsonb;
BEGIN
  IF current_database() <> 'immich' OR current_setting('server_version_num') <> '140019'
      OR current_setting('data_checksums') <> 'on' THEN
    RAISE EXCEPTION 'Expected the Immich PostgreSQL 14.19 database with data checksums enabled';
  END IF;

  IF current_setting('transaction_read_only') = 'off' THEN
    LOCK TABLE public.kysely_migrations IN ACCESS EXCLUSIVE MODE;
  END IF;

  IF EXISTS (
    SELECT FROM pg_stat_activity
    WHERE datname = current_database() AND backend_type = 'client backend'
      AND pid <> pg_backend_pid()
  ) THEN
    RAISE EXCEPTION 'Other database client sessions are present';
  END IF;

  SELECT count(*),
         encode(sha256(convert_to(
           jsonb_agg(jsonb_build_array(name, "timestamp") ORDER BY name COLLATE "C")::text, 'UTF8')), 'hex'),
         encode(sha256(convert_to(string_agg(name || E'\n', '' ORDER BY name COLLATE "C"), 'UTF8')), 'hex')
  INTO source_count, source_sha, names_sha
  FROM public.kysely_migrations;

  IF source_count <> 104 OR names_sha IS DISTINCT FROM provider_prefix_sha THEN
    RAISE EXCEPTION 'Expected exactly the first 104 Immich v4.0.0 provider keys';
  END IF;
  IF source_sha IS DISTINCT FROM current_setting('immich_repair.history_sha256') THEN
    RAISE EXCEPTION 'Migration history differs from the reviewed export';
  END IF;
  IF NOT EXISTS (
    SELECT FROM public.kysely_migrations
    WHERE name = '1764483051488-OCRBigramsForCJK' AND "timestamp" = '2026-01-06T07:36:02.369Z'
  ) THEN
    RAISE EXCEPTION 'First ISO timestamp differs from the reviewed boundary';
  END IF;

  SELECT string_agg(name, ', ' ORDER BY name COLLATE "C")
  INTO invalid_names
  FROM public.kysely_migrations
  WHERE (
    CASE
      WHEN name COLLATE "C" <= last_numeric THEN "timestamp" = left(name, 13)
      WHEN "timestamp" ~ iso_pattern THEN
        to_char("timestamp"::timestamptz AT TIME ZONE 'UTC', iso_format) = "timestamp"
      ELSE false
    END
  ) IS NOT TRUE;
  IF invalid_names IS NOT NULL THEN
    RAISE EXCEPTION 'Unexpected migration timestamp(s) for %', invalid_names;
  END IF;

  WITH proposed AS (
    SELECT name, "timestamp" AS old_timestamp,
           CASE WHEN name COLLATE "C" <= last_numeric THEN
             to_char(timestamp 'epoch' + left("timestamp", 10)::integer * interval '1 second'
                                       + right("timestamp", 3)::integer * interval '1 millisecond', iso_format)
             ELSE "timestamp"
           END AS new_timestamp
    FROM public.kysely_migrations
  ), ordered AS (
    SELECT *, lag(new_timestamp) OVER by_name AS previous_timestamp,
           lag(name) OVER by_name AS previous_name
    FROM proposed
    WINDOW by_name AS (ORDER BY name COLLATE "C")
  )
  SELECT jsonb_agg(jsonb_build_array(name, new_timestamp) ORDER BY name COLLATE "C"),
         count(*) FILTER (WHERE new_timestamp <> old_timestamp),
         string_agg(format('%s %s -> %s', name, old_timestamp, new_timestamp), E'\n' ORDER BY name COLLATE "C")
           FILTER (WHERE new_timestamp <> old_timestamp),
         string_agg(format('%s (%s) follows %s (%s)', name, new_timestamp, previous_name, previous_timestamp),
                    E'\n' ORDER BY name COLLATE "C") FILTER (WHERE new_timestamp COLLATE "C" < previous_timestamp),
         string_agg(format('%s and %s (%s)', previous_name, name, new_timestamp),
                    E'\n' ORDER BY name COLLATE "C") FILTER (WHERE new_timestamp = previous_timestamp)
  INTO planned_history, planned_count, changes, inversions, ties
  FROM ordered;

  -- Kysely 0.29.9 breaks equal instants by localeCompare. The pinned keys have
  -- distinct fixed-width ASCII digit prefixes, which sort in the same order.
  RAISE NOTICE 'Timestamp ties (adjacent pairs): %', coalesce(E'\n' || ties, 'none');
  IF inversions IS NOT NULL THEN
    RAISE EXCEPTION 'Migration timestamps go backwards in provider order:%', E'\n' || inversions;
  END IF;
  IF planned_count <> 41 THEN
    RAISE EXCEPTION 'Expected 41 planned timestamp changes, found %', planned_count;
  END IF;

  IF current_setting('transaction_read_only') = 'on' THEN
    RAISE NOTICE 'Proposed changes:%', E'\n' || changes;
  ELSE
    UPDATE public.kysely_migrations AS history
    SET "timestamp" = proposed.row->>1
    FROM jsonb_array_elements(planned_history) AS proposed(row)
    WHERE history.name = proposed.row->>0 AND history.name COLLATE "C" <= last_numeric;
    GET DIAGNOSTICS updated_count = ROW_COUNT;

    SELECT jsonb_agg(jsonb_build_array(name, "timestamp") ORDER BY name COLLATE "C")
    INTO updated_history
    FROM public.kysely_migrations;
    IF updated_count <> 41 OR updated_history IS DISTINCT FROM planned_history THEN
      RAISE EXCEPTION 'Updated history differs from the validated repair plan';
    END IF;
  END IF;

  RAISE NOTICE 'Validated 104 provider names, 41 timestamp conversions and 63 preserved ISO timestamps';
  RAISE NOTICE 'Repaired history SHA-256: %', encode(sha256(convert_to(planned_history::text, 'UTF8')), 'hex');
END;
$repair$;

\if :apply_repair
COMMIT;
\else
ROLLBACK;
\endif
