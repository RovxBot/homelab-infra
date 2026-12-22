-- Immich v4.0.0. Run with psql -X -v ON_ERROR_STOP=1 -v phase=...
-- Phases: source (quiesced PG14), upgrade (PG19 before server startup),
-- application (PG19 after controlled Immich startup, before reopening writes).
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '60s';
SET LOCAL lock_timeout = '3s';
SELECT set_config('immich.cutover_phase', :'phase', true);

DO $$
DECLARE
  phase text := current_setting('immich.cutover_phase');
  major integer := current_setting('server_version_num')::integer / 10000;
  data_path text := current_setting('data_directory');
  expected_indexes integer;
BEGIN
  IF phase NOT IN ('source', 'upgrade', 'application') THEN
    RAISE EXCEPTION 'Use phase=source, upgrade, or application';
  END IF;

  IF current_database() <> 'immich' OR current_setting('data_checksums') <> 'on'
    OR (phase = 'source' AND (major <> 14 OR data_path <> '/var/lib/postgresql/data/pgdata'))
    OR (phase <> 'source' AND (major <> 19 OR data_path <> '/var/lib/postgresql/data/19')) THEN
    RAISE EXCEPTION 'Unexpected database, PGDATA, major version or checksum setting';
  END IF;

  IF (SELECT count(*) FROM public.kysely_migrations) <> 117 THEN
    RAISE EXCEPTION 'Expected 117 Immich v4.0.0 migrations';
  END IF;

  IF phase <> 'application' AND EXISTS (
    SELECT FROM pg_stat_activity
    WHERE datname = current_database() AND backend_type = 'client backend'
      AND pid <> pg_backend_pid()
  ) THEN
    RAISE EXCEPTION 'Unexpected client sessions during quiescence';
  END IF;

  IF EXISTS (SELECT FROM pg_tablespace WHERE spcname NOT IN ('pg_default', 'pg_global')) THEN
    RAISE EXCEPTION 'Review custom tablespaces before proceeding';
  END IF;

  IF NOT EXISTS (SELECT FROM pg_extension WHERE extname = 'vector') THEN
    RAISE EXCEPTION 'pgvector is required for persisted embeddings';
  END IF;

  IF phase = 'application' AND (
    NOT EXISTS (SELECT FROM pg_extension WHERE extname = 'vector' AND extversion IN ('0.8.1', '0.8.7'))
    OR NOT EXISTS (SELECT FROM pg_extension WHERE extname = 'vchord' AND extversion = '1.5.0')
  ) THEN
    RAISE EXCEPTION 'Expected installed pgvector 0.8.1 or 0.8.7 and VectorChord 1.5.0 after Immich startup';
  END IF;

  IF phase <> 'source' AND (
    EXISTS (SELECT FROM pg_extension WHERE extname = 'vectors')
    OR NOT EXISTS (SELECT FROM pg_available_extensions WHERE name = 'vector' AND default_version = '0.8.7')
    OR NOT EXISTS (SELECT FROM pg_available_extensions WHERE name = 'vchord' AND default_version = '1.5.0')
  ) THEN
    RAISE EXCEPTION 'Unexpected PG19 vector extension inventory';
  END IF;

  IF phase <> 'upgrade' THEN
    SELECT count(*) INTO expected_indexes
    FROM pg_index x
    JOIN pg_class i ON i.oid = x.indexrelid
    JOIN pg_class t ON t.oid = x.indrelid
    JOIN pg_am am ON am.oid = i.relam
    WHERE ((i.relname = 'clip_index' AND t.oid = 'public.smart_search'::regclass)
           OR (i.relname = 'face_index' AND t.oid = 'public.face_search'::regclass))
      AND am.amname = 'vchordrq' AND x.indisready AND x.indisvalid;
    IF expected_indexes <> 2 THEN
      RAISE EXCEPTION 'Expected both VectorChord indexes to be ready and valid';
    END IF;
  END IF;
END
$$;

SELECT current_setting('server_version') AS server_version,
       current_setting('data_directory') AS data_directory,
       current_setting('shared_preload_libraries') AS preload;
SELECT extname, extversion FROM pg_extension ORDER BY extname;
SELECT encode(sha256(convert_to(
         jsonb_agg(jsonb_build_array(name, "timestamp") ORDER BY name COLLATE "C")::text,
         'UTF8')), 'hex') AS history_sha256
FROM public.kysely_migrations;
SELECT 'asset' AS relation, count(*) FROM public.asset
UNION ALL SELECT 'album', count(*) FROM public.album
UNION ALL SELECT 'person', count(*) FROM public.person
UNION ALL SELECT 'notification', count(*) FROM public.notification
UNION ALL SELECT 'smart_search', count(*) FROM public.smart_search
UNION ALL SELECT 'face_search', count(*) FROM public.face_search
ORDER BY 1;

ROLLBACK;
