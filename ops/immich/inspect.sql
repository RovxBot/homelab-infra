-- Run with psql -X -v ON_ERROR_STOP=1. No asset paths or credentials are returned.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '30s';
SET LOCAL lock_timeout = '3s';

SELECT current_database(), current_setting('server_version') AS server_version,
       current_setting('data_directory') AS data_directory,
       current_setting('data_checksums') AS data_checksums,
       current_setting('shared_preload_libraries') AS preload,
       pg_size_pretty(pg_database_size(current_database())) AS database_size;

SELECT name, installed_version, default_version
FROM pg_available_extensions
WHERE installed_version IS NOT NULL OR name IN ('vchord', 'vector', 'vectors')
ORDER BY name;

SELECT count(*) AS rows,
       encode(sha256(convert_to(
         jsonb_agg(jsonb_build_array(name, "timestamp") ORDER BY name COLLATE "C")::text,
         'UTF8')), 'hex') AS history_sha256
FROM public.kysely_migrations;

SELECT name, "timestamp",
       CASE
         WHEN "timestamp" ~ '^[0-9]{13}$' THEN '13-digit value'
         WHEN "timestamp" ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[.][0-9]{3}Z$'
           THEN 'ISO UTC shape'
         ELSE 'other'
       END AS timestamp_shape
FROM public.kysely_migrations
ORDER BY name COLLATE "C";

SELECT n.nspname AS schema, t.relname AS relation, i.relname AS index,
       am.amname AS access_method, x.indisready, x.indisvalid
FROM pg_index x
JOIN pg_class i ON x.indexrelid = i.oid
JOIN pg_class t ON x.indrelid = t.oid
JOIN pg_namespace n ON t.relnamespace = n.oid
JOIN pg_am am ON i.relam = am.oid
WHERE i.relname IN ('clip_index', 'face_index')
   OR am.amname IN ('vchordrq', 'vectors')
ORDER BY 1, 2, 3;

SELECT to_regclass('public.notifications') AS legacy_notifications,
       to_regclass('public.notification') AS current_notification;

SELECT count(*) AS other_client_sessions
FROM pg_stat_activity
WHERE datname = current_database() AND backend_type = 'client backend'
  AND pid <> pg_backend_pid();

ROLLBACK;
