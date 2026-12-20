# Immich v4 recovery and PostgreSQL 19 upgrade

- Wiki destination: proposed **Immich recovery and PostgreSQL upgrades**
- Tracking: [internal incident #2622](https://github.com/RovxBot/homelab-infra/issues/2622), [external incident #2623](https://github.com/RovxBot/homelab-infra/issues/2623), [PostgreSQL remediation #2642](https://github.com/RovxBot/homelab-infra/issues/2642)
- Status: draft. Live observations and offline checks are dated below. Production recovery, migration and security acceptance are pending.

## Restore Immich on PostgreSQL 14

### History findings

On 20 December 2026, Immich v4.0.0 failed startup while parsing the recorded timestamp for `1744991379464-AddNotificationsTable`. The internal Service had no Ready endpoint and the external endpoint returned HTTP 502. The owner subsequently confirmed PostgreSQL 14.19 and an Immich database of 174 MB with checksums enabled. VectorChord 0.4.3, pgvector 0.8.1 and pgvecto.rs 0.2.0 were installed. Both `clip_index` and `face_index` were ready and valid. The current `public.notification` relation existed, no other client sessions were connected, and the read-only transaction rolled back.

Immich consolidated its TypeORM schema into `1744910873969-InitialMigration`. Its upgrade path ran outstanding TypeORM migrations, then let the first Kysely migration skip schema creation when the legacy history ended at `AddMissingIndex1744910873956`. The v2.3.1 Kysely writer records ISO execution timestamps from the application clock. The writer responsible for this installation’s numeric history remains unidentified. The owner export establishes that all 41 literals are exactly their migration identifiers and cover the entire v2.3.1 provider. Treat their ISO forms as ordering markers derived from those identifiers. [Immich initial migration](https://github.com/immich-app/immich/pull/17678) · [TypeORM handoff](https://github.com/immich-app/immich/pull/17690) · [v2.3.1 provider](https://github.com/immich-app/immich/tree/edbdc14178b244e75d0c01c2d808b407d5547541/server/src/schema/migrations) · [Historical Kysely writer](https://github.com/kysely-org/kysely/blob/0.28.2/src/migration/migrator.ts#L705-L717)

All 104 exported names match the first 104 keys of the exact v4.0.0 provider at commit `5442733f593aea9b5e826e476fc23ec2e21408da`. The file `1774548649115-AddChecksumAlgorithm.ts.ts` loses its final extension, yielding the stored name `1774548649115-AddChecksumAlgorithm.ts`. The last applied key is `1792568637987-AddAssetOwnerIdUpdateIdIndex`. Thirteen migrations remain pending, starting with `1795125596774-AddAssetVideoIsFragmented`. [Immich v4.0.0 migration directory](https://github.com/immich-app/immich/tree/5442733f593aea9b5e826e476fc23ec2e21408da/server/src/schema/migrations) · [Kysely FileMigrationProvider](https://github.com/kysely-org/kysely/blob/v0.29.9/src/migration/file-migration-provider.ts)

Kysely 0.29.9 rejects the 13-digit text during date parsing. Interpreting each identifier as integer epoch milliseconds preserves the existing order and every millisecond. The resulting numeric block runs from `2025-04-17T17:27:53.969Z` through `2025-11-04T23:01:17.677Z`, before `1764483051488-OCRBigramsForCJK` at `2026-01-06T07:36:02.369Z`. Across the full normalized history there are zero inversions and one tied timestamp in the ISO block. The pair is `1780435471692-DeleteMismatchedAssetFaces` and `1780592070031-ConvertNegativeRatingToNull`. The default Kysely tie-breaker, `localeCompare` on the migration name, puts this pair in provider order. Preserve all 63 previously stored ISO values. [Kysely 0.29.9 validation](https://github.com/kysely-org/kysely/blob/v0.29.9/src/migration/migrator.ts#L587-L710) · [Immich provider configuration](https://github.com/immich-app/immich/blob/5442733f593aea9b5e826e476fc23ec2e21408da/server/src/repositories/database.repository.ts#L495-L508)

### Owner read-only preflight

Run from a checkout of the reviewed PR using the owner's existing cooked-k8s access. Check that the kubeconfig context points to cooked-k8s. These commands use the existing container's local PostgreSQL socket and reference credentials inside the container without printing them. Keep SQL output and backups private. The MCP Diagnostics path exposes projected Kubernetes objects and logs. It cannot execute these SQL or filesystem reads.

```bash
k=(kubectl --context cooked-k8s -n immich)
db_exec() { "${k[@]}" exec -i deploy/immich-postgres -c postgres -- "$@"; }
db_psql() {
  db_exec sh -ec 'export PGPASSWORD="$POSTGRES_PASSWORD"; exec psql -X -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' sh "$@"
}
umask 077
evidence=$(mktemp -d)
db_psql < ops/immich/inspect.sql > "$evidence/inspect.txt"
db_psql -qAt -c 'COPY (SELECT name, "timestamp" FROM public.kysely_migrations ORDER BY name COLLATE "C") TO STDOUT WITH (FORMAT CSV, HEADER)' > "$evidence/history.csv"
db_psql -qAt -c 'COPY (SELECT name FROM public.kysely_migrations ORDER BY name COLLATE "C") TO STDOUT' > "$evidence/executed.txt"
db_exec sh -ec 'id; stat -c "%u:%g %a %n" "$PGDATA" "$(dirname "$PGDATA")"; stat -f -c "%T" "$PGDATA"; findmnt -no TARGET,FSTYPE -T "$PGDATA"; df -Pk "$PGDATA"; du -skx "$PGDATA"; cat "$PGDATA/PG_VERSION"'
```

The approved repair accepts only the reviewed 104-row history. Keep raw history and recovery artifacts private. An independent name check can be repeated from the same preflight export with the pinned provider tree.

```bash
gh api 'repos/immich-app/immich/git/trees/5442733f593aea9b5e826e476fc23ec2e21408da?recursive=1' \
  > "$evidence/provider-tree.json"
jq -e '.truncated == false' "$evidence/provider-tree.json" >/dev/null
jq -r '.tree[] | select(.type == "blob") | .path | select(startswith("server/src/schema/migrations/")) | split("/") | last | select(endswith(".ts") and (endswith(".d.ts") | not)) | rtrimstr(".ts")' \
  "$evidence/provider-tree.json" | LC_ALL=C sort > "$evidence/provider.txt"
test "$(wc -l < "$evidence/provider.txt")" -eq 117
test "$(wc -l < "$evidence/executed.txt")" -eq 104
head -n 104 "$evidence/provider.txt" | diff -u - "$evidence/executed.txt"
```

### Capture and prove recovery

1. Coordinate a dedicated Immich window with the owner under [Talos/Kubernetes #2639](https://github.com/RovxBot/homelab-infra/issues/2639) and Longhorn [#2341](https://github.com/RovxBot/homelab-infra/issues/2341). Check that no node work, storage rebuild or competing backup maintenance is active. For each production stage record explicit approval. Stop the server via [the quiesce PR](https://github.com/RovxBot/homelab-infra/pull/2648) or an equivalent reviewed GitOps change setting its replicas to zero and wait for all server pods to terminate. Quiesce external PostgreSQL and NFS writers as well. Confirm no application sessions before export. Keep ingests and other changes paused until the relevant recovery/cutover decision.
2. After quiescence, export a consistent dump with the installed PG14 tools. Record the UTC capture time, digest and database/extension versions. Store an encrypted copy off-cluster in the existing approved recovery storage. Keep the matching NFS media recovery point and existing encrypted credentials, OAuth configuration, and any backup encryption keys available through the owner's established recovery channels.

   ```bash
   date -u +'%Y-%m-%dT%H:%M:%SZ'
   db_exec sh -ec 'export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_dump -w -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$evidence/immich-pg14.dump"
   test -s "$evidence/immich-pg14.dump"
   sha256sum "$evidence/immich-pg14.dump"
   db_exec pg_restore -l < "$evidence/immich-pg14.dump" > "$evidence/dump-toc.txt"
   ```

   Restore on a separate isolated PG14 volume using the exact old image, PostgreSQL tools and extensions with equivalent roles. Validate restore exit status and compare migration fingerprints, representative row counts, vector definitions and a media sample. Review required roles, ownership, grants and tablespaces through the owner channel. The dump is database-scoped. Keep the volume backup below for full cluster state. [Immich backup and restore](https://docs.immich.app/administration/backup-and-restore/)
3. Longhorn reported `healthy`, configured replicas `3`, size 10 GiB and `lastBackupAt=2026-12-20T04:15:24Z` for the current database volume. Immich's existing Restic CronJob showed `lastScheduleTime=2026-12-15T04:45:00Z`. Verify the exact Completed B2 volume backup and the existing Restic snapshot using the private consoles. A schedule timestamp does not establish success. For the maintenance point, while writers remain stopped, verify a Restic snapshot for host `k8s`, tag `immich`, path `/data`, and read back representative files. If needed, run an approved capture through the existing repository without its prune step until the maintenance points are secured. [Restic procedure](immich-photo-backup-retention.md)
4. Before a major upgrade, also scale PostgreSQL to zero through reviewed GitOps and verify a clean shutdown and detached RWO volume. Request a single native Longhorn backup of the Immich DB volume through the existing B2 target. Record exact backup ID, source volume, Completed/100%, capture time after shutdown, and zero errors. Restore to a **separate** Longhorn volume with three replicas on distinct nodes. Prove the restore before migration. If testing starts PG14 on the copy, shut the test instance down cleanly and verify no pod holds the claim. Preserve the original PV/PVC and B2 history. [Longhorn recovery gates](longhorn-volume-backups.md) · [Restore a volume from Longhorn backup](https://longhorn.io/docs/1.13.1/snapshots-and-backups/backup-and-restore/restore-from-a-backup/)

### Rehearse the pre-repair dump

For this incident, use the checksum-verified pre-repair dump captured after #2648 reconciled. The owner confirmed the server was at zero replicas, the production SQL preview passed, the Longhorn database backup completed at 100% with no errors, and the dump catalog parsed with 665 lines. Keep the dump and rehearsal output in private recovery storage.

The disposable rehearsal uses `entra@homelab` and a generated restricted namespace. It schedules one pod on the node with the already-cached PG14 image, with image pulling disabled. A namespaced Cilium policy denies ingress and egress before the pod starts. PostgreSQL listens on a Unix socket, and the dump streams from the owner's file through `kubectl exec` into `pg_restore`. Use the reviewed PR checkout, which must contain commit `a746050dac97013e35a7fd576c513bb29e279c67` for the approved SQL. [Cilium deny policy semantics](https://docs.cilium.io/en/stable/security/policy/deny/) · [PostgreSQL 14 pg_restore](https://www.postgresql.org/docs/14/app-pgrestore.html)

```bash
(
  set -euo pipefail
  bash ops/immich/rehearse-pg14-restore.sh /path/to/immich-pg14.dump
)
```

The script checks the exact dump digest, restores the full archive in a single transaction with its ownership and grants, and validates PostgreSQL 14.19, checksums and the three extension versions. It requires 104 rows and the original fingerprint, and records counts across six representative tables and the two ready, valid `vchordrq` indexes. It previews the approved repair and verifies rollback, commits it on the copy, then checks the repaired fingerprint and repeats the counts and index checks. Require both the validation result and the cleanup confirmation. The exit trap deletes the pod before removing its namespace and policy. If cleanup fails, use the namespace printed by the script to delete the pod, wait for it to disappear, then delete the namespace.

On 20 December 2026, the same full dump restored successfully on the exact PG14 image in a network-isolated local sandbox. The rehearsed commit produced `dcf04446c95bd963b3d6492d003de3cf83dd1e5533fc3a965c1c536ed0f2bafa`. Both vector indexes retained their definitions and valid/ready state, and the representative counts were identical before and after. The cluster procedure is available for owner execution.

### Repair transaction

Run the preview from the reviewed checkout with the `db_psql` function above. It runs in a read-only transaction. In both modes the script checks the database, PostgreSQL patch version, checksums, other client sessions, source fingerprint, exact provider prefix, timestamp formats, and proposed execution order. The preview lists all 41 old and proposed values and reports equal timestamps. It fails on any inversion.

```bash
reviewed_sha=aaa12398567e679a7ab216e54df5d56171f69d2fb6a03842ee4e7fe92be7ec67
db_psql -v history_sha256="$reviewed_sha" < ops/immich/repair-migration-history.sql
```

Require `ROLLBACK`, 104 verified names, 41 conversions, 63 preserved ISO values, the one known tied pair and repaired fingerprint `dcf04446c95bd963b3d6492d003de3cf83dd1e5533fc3a965c1c536ed0f2bafa`. Before committing, complete recovery steps 1–3 for this database, confirm the exact running PG14 image, keep all writers stopped, and obtain owner approval for this preview. The commit path locks the history table, repeats the checks, updates only the 41 verified rows and compares the complete result to its validated plan before committing.

```bash
db_psql -v history_sha256="$reviewed_sha" -v commit_repair=true \
  < ops/immich/repair-migration-history.sql &&
db_psql < ops/immich/inspect.sql > "$evidence/after-repair.txt"
```

Confirm `COMMIT` and the same repaired fingerprint in the post-repair inspection. Stop for review on a mismatch or unexpected output. Resume the server via a reviewed GitOps revert of the quiesce change using the same image and current media mount. The 13 pending v4 migrations can then run. Follow the application acceptance checks below and record the first new error if startup fails. A transaction error rolls back the history change. After commit and server startup, assume application migrations may also have committed. Rehearse any recovery from the pre-repair point on an isolated claim and compare the schema, history and data before proposing cutover.

## Move the media mount and assess the cache

The [compatibility PR](https://github.com/RovxBot/homelab-infra/pull/2646) uses the same NFS PVC at `/data`, with no media copy and no NAS export change. The old `UPLOAD_LOCATION` ConfigMap entry was a Compose-style host-side setting. Set `IMMICH_MEDIA_LOCATION=/data` so both the application and backup state resolve the correct mount when the image contains both candidate directories. Before using this override, confirm stored `MediaLocation.location` agrees with the legacy prefix if legacy paths remain. The v4 storage service uses that value to select the old prefix for its automatic rewrite and verifies folder markers. Without stored media location, an explicit override can suppress legacy path detection. [Immich v4 migration guide](https://immich.app/blog/v4-migration) · [Storage migration](https://github.com/immich-app/immich/blob/v4.0.0/server/src/services/storage.service.ts#L83-L114) · [Path updates](https://github.com/immich-app/immich/blob/v4.0.0/server/src/repositories/database.repository.ts#L408-L444)

Before approving the rollout, verify a DB/media recovery pair, same PVC/PV UIDs, permissions for UID/GID 1000, and the existing `.immich` markers in the six managed folders. Use aggregate checks of old and new path prefixes in `asset."originalPath"`, `asset_file.path`, `person."thumbnailPath"` and `"user"."profileImagePath"`. Read the stored root with `SELECT value->>'location' FROM public.system_metadata WHERE key = 'MediaLocation';` and verify external library paths separately without exporting paths or user data. If legacy paths remain and the metadata row is missing, halt and qualify a supported transition on the restored copy first. Verify that the existing `backups/yucca` state stays available on the same media claim, without reading its keys into output. Stop if there are mixed managed prefixes, unreadable markers or an unexpected stored root. After startup, confirm the media location is `/data`, old managed prefixes are gone, and sample originals, videos, thumbnails, profiles and backups are readable. A deployment revert alone cannot undo a committed path rewrite. Prefer fixing forward on the same claim, or restore the matched DB/media point after owner approval and assessment of writes since capture.

Mount a bounded node-local `emptyDir` at server `/cache`. The data is downloadable and will be repopulated on Pod replacement. It stays separate from the existing ML model cache and media backup. Monitor node ephemeral-storage pressure and cache usage during acceptance. Check the v4 ML model revision and verify new or cached models through the existing permitted egress. Review Entra sign-in, reverse-proxy headers and mobile support with v3/v4 clients. Keep existing backup settings and keys. [Cache and ML guidance](https://immich.app/blog/v4-migration#cache-directory) · [Immich integrity checks](https://docs.immich.app/administration/system-integrity/)

## Upgrade the restored copy to PostgreSQL 19

Immich v4 supports restoring a dump into a new database or using the official `-upgrade` image. The upstream tag was checked on 20 December 2026. The former requested digest still resolves, but upstream moved the tag. See the [inventory record](cooked-k8s-database-inventory.md#immich-postgresql-19-candidates) for immutable index/platform digests and remaining findings. The [upgrade PR](https://github.com/RovxBot/homelab-infra/pull/2647) replaces only the database Deployment's claim, image and upgrade settings. Its production approval depends on the gates below. [Official v4 PostgreSQL guide](https://immich.app/blog/v4-migration#postgresql-19) · [Upstream change to floating documentation tag](https://github.com/immich-app/immich/pull/34229)

1. Before choosing a cutover point, rehearse with the verified restore. Inspect actual installed versions and index methods with `ops/immich/inspect.sql` and record `PGDATA`, mounts, filesystem, UID/GID, permissions, checksums and free blocks. Inspect extensions and tablespaces in every connectable DB in this PostgreSQL cluster. Confirm that persisted embeddings use pgvector rather than pgvecto.rs. Check pre-upgrade row counts and vector column types with the v4 schema and rehearse index rebuild time and extra space. If the rehearsal exposes unsupported extensions, locales, tablespaces or pgvecto.rs dependencies, stop for upstream guidance. Never force a cascading legacy vectors drop.
2. With the server and old PostgreSQL still scaled to zero via GitOps, restore the exact approved final B2 recovery point using the native Longhorn UI to a new three-replica volume. Create the prebound RWO filesystem PV/PVC through the reviewed Longhorn restore procedure and name the claim `immich-postgres-pg19` in namespace `immich`. Use reclaim policy `Retain`. Confirm its backing volume is the approved restore, same Longhorn B2 target and default recurring backup coverage, three distinct healthy replicas and matching PG14 fingerprint. If verifying through a standalone recovery pod, use the existing restricted security settings, no production Service labels, and no policy changes. Shut that pod down cleanly and remove it before the Deployment attaches the claim. Verify mounted filesystem free space for the full new cluster copy, index rebuild, WAL and staging, with margin determined from rehearsal. Check the 25% Longhorn disk floor and per-node capacity separately. Longhorn's `actualSize` is snapshot-chain usage and does not measure filesystem free space.
3. In the cutover PR keep one `Recreate` replica, UID/GID/fsGroup 999, the existing dropped capabilities, secret references and the same mount root `/var/lib/postgresql/data`. Explicitly set `PGDATAOLD=/var/lib/postgresql/data/pgdata` and `PGDATA=/var/lib/postgresql/data/19`. The custom source path is outside the image's automatic detection list. The upstream script starts PG14 on a local socket, drops extensions on the **restored copy**, copies with `pg_upgrade`, and archives modified old files as `pgdata.bak`. This archive lacks the original VectorChord objects. The untouched original claim and verified B2 point remain the recovery path. The new directory must be absent before first start. The 30-minute startup probe allows time for the copy and detects the final TCP listener. Use the measured rehearsal time to confirm the budget before approving. [Pinned upstream entrypoint](https://github.com/immich-app/base-images/blob/977791ed97563c400f9265ff9c6b29d4064af19b/postgres/immich-docker-entrypoint.sh) · [Pinned upgrade script](https://github.com/immich-app/base-images/blob/977791ed97563c400f9265ff9c6b29d4064af19b/postgres/major-upgrade.sh)
4. Check database readiness, `SHOW server_version`, `SHOW data_directory`, checksums, grants and baseline table/embedding counts. Review logs for copy, locale/collation or extension errors. Keep ordinary clients paused. Run the approved v4 server startup to let it create the supported extensions and rebuild indexes where required. Verify `vector`, `vchord`, absence of active `vectors`, valid and ready `clip_index` and `face_index`, matching baseline and semantic search. Allow for the measured rebuild/startup time via reviewed GitOps if the existing server startup budget is insufficient. Record an exact Completed post-cutover B2 backup, sample restore and fresh runtime digest scan. Switch to the [separately scanned image without `-upgrade`](https://github.com/RovxBot/homelab-infra/pull/2649) on the same new PGDATA after qualification, then repeat database and application checks.
5. Before serving writes, rollback can use the retained original claim with its exact PG14 image and original PGDATA in a separately reviewed GitOps revision. Switch the database while the server is stopped and confirm data and app paths before reopening. Once writes are accepted on PG19, a direct old-claim switch loses those writes. Pause writers and recover or reconcile new writes using verified PG19 backups with explicit owner approval. Retain both claims. Inventory temporary pods, PV/PVCs, mounts and recovery artifacts. Remove only approved disposable resources after qualification and retain private recovery evidence.

## Application acceptance

Record deployed Git commit, running image digests, observed deployment generation, available replicas, ready endpoints, migration completion and stable restart counts. Check Gatus internal and external recovery across successive evaluations. From a permitted internal path and from the actual external path, check `/api/server/ping`, sign in with the existing Entra flow and verify access to a known authorized library. Retrieve an original photo and video, play a transcode, view thumbnails and verify metadata and albums. Use smart search with a known result and confirm ML activity plus face results. If explicitly approved, upload a disposable test asset, verify processing and remove it through the application. Compare backup settings and encrypted key references, latest Restic evidence and PostgreSQL recovery points. Reopen normal ingests only after the relevant owner gate. Keep the incidents open through demonstrated availability and security acceptance.

## Offline verification on 20 December 2026

For PR #2645, a network-isolated PostgreSQL 14.19 fixture loaded all 104 rows from the owner's private CSV with checksums enabled, the same extension versions and representative notification and vector objects. The fixture ran on the pinned PG14 image, index digest `sha256:bcf63357191b76a916ae5eb93464d65c07511da41e3bf7a8416db519b40b1c23`, linux/amd64 manifest `sha256:b1d33572a9a0634aa6d344077467ad32847812a37fa3859f702952cba22a2f55`. Preview returned the expected repaired fingerprint while preserving the original fingerprint. Commit preserved all 104 names and all 63 original ISO values. The stale and repeated commit, wrong database, other session, changed name and inverted ISO guards rejected their fixtures.

Kysely 0.29.9 with the v4.0.0 file-provider keys and production ordered validation rejected the original history and accepted the repaired history including the actual tie. The test targeted the 104th key with migration callbacks set to fail if invoked. It observed zero callbacks, 104 applied keys and 13 pending keys. Inverting two ISO records caused both the SQL guard and Kysely validation to reject the fixture. This rehearsal covers the history gate. The owner still needs to prove the recovery point and complete startup and application acceptance on the real database.

To repeat Kysely validation, load the private migration CSV into a disposable PG14 fixture named `immich` with data checksums enabled. Initialize the two metadata tables below before loading the CSV. The verifier opens a read-only connection to the fixture's Unix socket and uses the exact v4.0.0 filenames with callbacks that fail if invoked.

```sql
CREATE TABLE public.kysely_migrations (name varchar(255) PRIMARY KEY, "timestamp" varchar(255) NOT NULL);
CREATE TABLE public.kysely_migrations_lock (id varchar(255) PRIMARY KEY, is_locked integer NOT NULL DEFAULT 0);
INSERT INTO public.kysely_migrations_lock (id) VALUES ('migration_lock');
```

```bash
test_dir=$(mktemp -d)
cp ops/immich/validate-migration-history.mjs "$test_dir/"
npm install --prefix "$test_dir" --ignore-scripts --save-exact kysely@0.29.9 kysely-postgres-js@5.1.0 postgres@4.2.0
# Point PGHOST and PGUSER at the fixture; use the source directory at the pinned v4.0.0 commit.
PGHOST="$fixture_socket" PGUSER="$fixture_user" node "$test_dir/validate-migration-history.mjs" before "$v4_source/server/src/schema/migrations"
# Run the preview and commit against the fixture, then repeat validation.
PGHOST="$fixture_socket" PGUSER="$fixture_user" node "$test_dir/validate-migration-history.mjs" after "$v4_source/server/src/schema/migrations"
```

The focused media overlay rendered for all four GitOps drafts. Object comparison confirmed only the intended Deployment and ConfigMap modifications. The exact proposed PG19 upgrade image ran under UID/GID 999 with the old and new data directory paths and preserved the test vector. Recreating VectorChord and its index succeeded. The regular PG19 image then reopened the same directory and verified server version 19.0, the test vector, and the ready and valid index. Production data, Longhorn restore behavior, probe duration and end-to-end application acceptance still require owner evidence.

The original Gatus issue numbers and payloads are retained. The titles were changed to keep the incidents open during owner acceptance. Both the [Gatus provider](https://github.com/TwiN/gatus/blob/v5.34.0/alerting/provider/github/github.go#L103-L139) and the [repository synchronizer](https://github.com/RovxBot/homelab-infra/blob/a6ee47f1/infra/observability/gatus-github-issue-sync.py) match generated titles when closing healthy alerts.
