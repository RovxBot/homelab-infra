-- Immich v4.0.0. Run with psql -X -v ON_ERROR_STOP=1.
-- Reports managed prefix counts without exposing media paths or backup keys.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '60s';
SET LOCAL lock_timeout = '3s';

SELECT coalesce((
  SELECT CASE value->>'location'
    WHEN '/usr/src/app/upload' THEN '/usr/src/app/upload'
    WHEN 'upload' THEN 'upload'
    WHEN '/data' THEN '/data'
    ELSE 'unexpected'
  END
  FROM public.system_metadata WHERE key = 'MediaLocation'
), 'missing') AS saved_media_location;

WITH paths (source, path) AS (
  SELECT 'asset.originalPath', "originalPath" FROM public.asset
  UNION ALL SELECT 'asset_file.path', path FROM public.asset_file
  UNION ALL SELECT 'person.thumbnailPath', "thumbnailPath" FROM public.person
  UNION ALL SELECT 'user.profileImagePath', "profileImagePath" FROM public."user"
)
SELECT source,
       count(*) FILTER (WHERE path LIKE '/usr/src/app/upload/%') AS legacy_absolute,
       count(*) FILTER (WHERE path LIKE 'upload/%') AS legacy_relative,
       count(*) FILTER (WHERE path LIKE '/data/%') AS target,
       count(*) FILTER (WHERE path IS NOT NULL AND path <> ''
         AND path NOT LIKE '/usr/src/app/upload/%' AND path NOT LIKE 'upload/%'
         AND path NOT LIKE '/data/%') AS other_nonempty
FROM paths GROUP BY source ORDER BY source;

ROLLBACK;
