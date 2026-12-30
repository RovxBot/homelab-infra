# Immich v4 recovery and PostgreSQL 19 upgrade

- Wiki destination: proposed **Immich recovery and PostgreSQL upgrades**
- Tracking: [internal incident #2622](https://github.com/RovxBot/homelab-infra/issues/2622), [external incident #2623](https://github.com/RovxBot/homelab-infra/issues/2623), [PostgreSQL remediation #2642](https://github.com/RovxBot/homelab-infra/issues/2642)
- Status: PG14 availability recovery qualified on 20 December 2026. The owner confirmed the PG19 production upgrade, controlled application startup and regular PG19 runtime acceptance on 22 December 2026. Traffic reopening, media relocation and deployed-runtime security acceptance remain pending.

## Production recovery accepted on 20 December 2026

The owner verified the approved repair committed with 104 names, 41 normalized timestamps and 63 unchanged ISO timestamps. The repaired history matched SHA-256 `dcf04446c95bd963b3d6492d003de3cf83dd1e5533fc3a965c1c536ed0f2bafa` before v4.0.0 ran its remaining migrations. [PR #2650](https://github.com/RovxBot/homelab-infra/pull/2650) restored the server replica at merge commit `60b9dbd9e1060a12e95bcb225aaf52a1f7708076`. Owner SQL confirmed all 117 migrations, with the last 13 recorded at 07:34:22 UTC. All four Deployments were Ready with zero restarts, the server endpoint was populated, and the owner accepted internal and external functionality.

The owner confirmed the pre-repair Longhorn backup completed at 100%, the checksum-verified logical dump restored locally and in Kubernetes, and the isolated rehearsal resources were removed. Restic snapshot `14fc8cdd` covered 31.811 GiB and the 1,070,282-byte sample readback passed. These recovery points document the incident. Use a current matched recovery point for PG19. [Internal acceptance](https://github.com/RovxBot/homelab-infra/issues/2622#issuecomment-7882722362) · [External acceptance](https://github.com/RovxBot/homelab-infra/issues/2623#issuecomment-7882722819)

On 22 December 2026 at 05:57–05:58 UTC, approved Homelab Diagnostics confirmed all four Deployments at one updated, Ready replica with zero pod restarts and Ready endpoints. The running PostgreSQL config digest matched the pinned PG14 amd64 manifest. The original 10 GiB Longhorn claim was Bound, attached and healthy, with three configured replicas. The last reported backup time remained 20 December 04:15 UTC. That field supplies neither the exact Completed backup ID nor proof of an isolated restore.

The repair below is retained as incident history. Continue with the PG19 preflight.

## Restore Immich on PostgreSQL 14

### History findings

On 20 December 2026, Immich v4.0.0 failed startup while parsing the recorded timestamp for `1744991379464-AddNotificationsTable`. The internal Service had no Ready endpoint and the external endpoint returned HTTP 502. The owner subsequently confirmed PostgreSQL 14.19 and an Immich database of 174 MB with checksums enabled. VectorChord 0.4.3, pgvector 0.8.1 and pgvecto.rs 0.2.0 were installed. Both `clip_index` and `face_index` were ready and valid. The current `public.notification` relation existed, no other client sessions were connected, and the read-only transaction rolled back.

Immich consolidated its TypeORM schema into `1744910873969-InitialMigration`. Its upgrade path ran outstanding TypeORM migrations, then let the first Kysely migration skip schema creation when the legacy history ended at `AddMissingIndex1744910873956`. The v2.3.1 Kysely writer records ISO execution timestamps from the application clock. The writer responsible for this installation’s numeric history remains unidentified. The owner export establishes that all 41 literals are exactly their migration identifiers and cover the entire v2.3.1 provider. Treat their ISO forms as ordering markers derived from those identifiers. [Immich initial migration](https://github.com/immich-app/immich/pull/17678) · [TypeORM handoff](https://github.com/immich-app/immich/pull/17690) · [v2.3.1 provider](https://github.com/immich-app/immich/tree/edbdc14178b244e75d0c01c2d808b407d5547541/server/src/schema/migrations) · [Historical Kysely writer](https://github.com/kysely-org/kysely/blob/0.28.2/src/migration/migrator.ts#L705-L717)

All 104 exported names match the first 104 keys of the exact v4.0.0 provider at commit `5442733f593aea9b5e826e476fc23ec2e21408da`. The file `1774548649115-AddChecksumAlgorithm.ts.ts` loses its final extension, yielding the stored name `1774548649115-AddChecksumAlgorithm.ts`. The last applied key is `1792568637987-AddAssetOwnerIdUpdateIdIndex`. At the time, thirteen migrations were pending, starting with `1795125596774-AddAssetVideoIsFragmented`. [Immich v4.0.0 migration directory](https://github.com/immich-app/immich/tree/5442733f593aea9b5e826e476fc23ec2e21408da/server/src/schema/migrations) · [Kysely FileMigrationProvider](https://github.com/kysely-org/kysely/blob/v0.29.9/src/migration/file-migration-provider.ts)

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

The disposable rehearsal uses `entra@homelab` and a generated restricted namespace. It schedules one pod on the node with the already-cached PG14 image, with image pulling disabled. A namespaced Cilium policy denies ingress and egress before the pod starts. PostgreSQL listens on a Unix socket, and the dump streams from the owner's file through `kubectl exec` into `pg_restore`. Use the reviewed PR checkout, with the SQL reviewed in [the original repair commit](https://github.com/RovxBot/homelab-infra/commit/a746050dac97013e35a7fd576c513bb29e279c67). [Cilium deny policy semantics](https://docs.cilium.io/en/stable/security/policy/deny/) · [PostgreSQL 14 pg_restore](https://www.postgresql.org/docs/14/app-pgrestore.html)

```bash
(
  set -euo pipefail
  bash ops/immich/rehearse-pg14-restore.sh /path/to/immich-pg14.dump
)
```

The script checks the exact dump digest, restores the full archive in a single transaction with its ownership and grants, and validates PostgreSQL 14.19, checksums and the three extension versions. It requires 104 rows and the original fingerprint, and records counts across six representative tables and the two ready, valid `vchordrq` indexes. It previews the approved repair and verifies rollback, commits it on the copy, then checks the repaired fingerprint and repeats the counts and index checks. Require both the validation result and the cleanup confirmation. The exit trap deletes the pod before removing its namespace and policy. If cleanup fails, use the namespace printed by the script to delete the pod, wait for it to disappear, then delete the namespace.

On 20 December 2026, the same full dump restored successfully on the exact PG14 image in a network-isolated local sandbox. The rehearsed commit produced `dcf04446c95bd963b3d6492d003de3cf83dd1e5533fc3a965c1c536ed0f2bafa`. Both vector indexes retained their definitions and valid/ready state, and the representative counts were identical before and after. The owner also confirmed the isolated Kubernetes rehearsal passed and its resources were removed.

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

The PG19 cutover retains the current Immich app image, DB Service and media mount. The upgrade image only accesses PostgreSQL storage. Run #2646 in a separate window after its path and PVC checks pass. On 22 December, Homelab Diagnostics confirmed the server pod's existing `nfs-immich-uploads` claim and its Bound 10 TiB RWX NFS volume with reclaim policy `Retain`. Use the owner procedure below to confirm claim UIDs, stored path metadata, mount markers and backup state. These fields are outside the Diagnostics projection.

The [compatibility PR](https://github.com/RovxBot/homelab-infra/pull/2646) uses the same NFS PVC at `/data`, with no media copy and no NAS export change. The old `UPLOAD_LOCATION` ConfigMap entry was a Compose-style host-side setting. Set `IMMICH_MEDIA_LOCATION=/data` so both the application and backup state resolve the correct mount when the image contains both candidate directories. Before using this override, confirm stored `MediaLocation.location` agrees with the legacy prefix if legacy paths remain. The v4 storage service uses that value to select the old prefix for its automatic rewrite and verifies folder markers. Without stored media location, an explicit override can suppress legacy path detection. [Immich v4 migration guide](https://immich.app/blog/v4-migration) · [Storage migration](https://github.com/immich-app/immich/blob/v4.0.0/server/src/services/storage.service.ts#L83-L114) · [Path updates](https://github.com/immich-app/immich/blob/v4.0.0/server/src/repositories/database.repository.ts#L408-L444)

Before approving #2646, use the read-only [media SQL](https://github.com/RovxBot/homelab-infra/pull/2646) from that reviewed checkout. Read the claim and PV binding separately. Use the current server UID/GID to check all six managed folder markers and directory traversal. Verify any existing `backups/yucca` state privately by metadata and preserve it on the same claim.

```bash
db_psql < ops/immich/check-media-paths.sql
"${k[@]}" get pvc nfs-immich-uploads -o custom-columns=NAME:.metadata.name,UID:.metadata.uid,STATUS:.status.phase,PV:.spec.volumeName
kubectl --context cooked-k8s get pv nfs-immich-uploads -o custom-columns=NAME:.metadata.name,UID:.metadata.uid,STATUS:.status.phase,CLAIM:.spec.claimRef.name,CLAIM_UID:.spec.claimRef.uid
"${k[@]}" exec deploy/immich-server -c immich-server -- sh -ec '
  root=/usr/src/app/upload
  id
  for folder in encoded-video library upload profile thumbs backups; do
    test -r "$root/$folder/.immich" && test -x "$root/$folder"
  done
  printf "%s\n" "Six folder markers are readable"
  test ! -e "$root/backups/yucca" || test -r "$root/backups/yucca"
'
```

Check that the PVC is Bound, the PV points back to the same claim UID, and the media recovery point matches the DB recovery point. Proceed when one managed prefix is present and the saved root agrees with it. Review nonempty paths outside the three managed prefixes as external library paths or unexpected data. Stop for a missing or unexpected root with legacy paths, mixed managed prefixes, unreadable markers or a changed claim. Repeat the checks at `/data` after rollout. Require the saved root `/data`, zero legacy managed rows and readable sample media and backup state. A manifest revert cannot undo a database path rewrite. Preserve the claim and use a reviewed forward correction or matched restore after checking subsequent writes.

Mount a bounded node-local `emptyDir` at server `/cache`. The data is downloadable and will be repopulated on Pod replacement. It stays separate from the existing ML model cache and media backup. Monitor node ephemeral-storage pressure and cache usage during acceptance. Check the v4 ML model revision and verify new or cached models through the existing permitted egress. Review Entra sign-in, reverse-proxy headers and mobile support with v3/v4 clients. Keep existing backup settings and keys. [Cache and ML guidance](https://immich.app/blog/v4-migration#cache-directory) · [Immich integrity checks](https://docs.immich.app/administration/system-integrity/)

## Upgrade the restored copy to PostgreSQL 19

The owner approved the exact qualified PG19 pins and waived the additional isolated production restore rehearsal for [#2642](https://github.com/RovxBot/homelab-infra/issues/2642). The final targeted B2 capture, separate production restore and cutover gates still apply. [Image and vulnerability evidence](cooked-k8s-database-inventory.md#immich-refresh-on-22-december-2026) · [Immich upgrade procedure](https://immich.app/blog/v4-migration#postgresql-19)

1. **Preflight.** Coordinate with [#2639](https://github.com/RovxBot/homelab-infra/issues/2639) and confirm no overlapping node or storage maintenance. Record the last healthy PG14 Git revision and the original claim UID, PV and Longhorn volume ID. Confirm backup target availability, existing matched media coverage, distinct healthy replicas and capacity for a second volume with three replicas and the 25% free-space floor. Inspect versions, locales, extensions and tablespaces for all connectable databases. Record the old cluster size and free space for the new cluster, indexes and WAL. Keep the current media configuration and pause external DB/media writers.
2. **Quiesce Immich.** Merge [#2662](https://github.com/RovxBot/homelab-infra/pull/2662) and verify the Flux revision, zero server pods and no Service endpoints. The normal LAN and public routes use this Service. Confirm both are unavailable and there are no direct pod clients. Run the source SQL before stopping PostgreSQL.
3. **Stop PG14.** Retarget [#2664](https://github.com/RovxBot/homelab-infra/pull/2664) to main and confirm its diff only scales PostgreSQL to zero. Start a log follow on the exact PG14 pod before merging. Verify Flux reconciliation, the final `database system is shut down` message, pod removal and original Longhorn volume detachment. On missing clean-shutdown proof, halt before taking the final backup.
4. **Take the production recovery point and restore.** Use the native Longhorn single-volume backup on the original volume and existing default B2 target. Capture after the clean shutdown. Require the exact backup ID, source volume, post-shutdown snapshot creation time, Completed at 100% and zero errors. Restore that specific backup to a new retained Longhorn volume and prebind the `immich/immich-postgres-pg19` PVC to its distinct PV. Check Bound claim UID, PV claimRef, volume handle, target provenance, default B2 coverage and three healthy replicas on distinct nodes. On the intended production copy verify clean PG14 control state, the old data directory, absent PG19 data directory, sufficient filesystem space, and matching source SQL evidence through an isolated connection with no Service. Remove any verification pod and detach the copy before starting the upgrader. Preserve the original PVC, PV and volume. [Single-volume backup](https://longhorn.io/docs/1.13.0/snapshots-and-backups/backup-and-restore/create-a-backup/) · [Static binding](https://longhorn.io/docs/1.13.0/nodes-and-volumes/volumes/create-volumes/)
5. **Upgrade the copy.** After the restore gate, merge [#2647](https://github.com/RovxBot/homelab-infra/pull/2647). This change scales `immich-postgres` from zero to one replica on the restored claim. The official image upgrades `/var/lib/postgresql/data/pgdata` into `/var/lib/postgresql/data/19` under UID/GID 999. The Immich server stays at zero replicas with its Service isolated. Verify logs, final listener, upgrade SQL, matching migration fingerprint and representative counts. Stop on extension or upgrade errors and preserve the failed copy. [Pinned upgrade script](https://github.com/immich-app/base-images/blob/977791ed97563c400f9265ff9c6b29d4064af19b/postgres/major-upgrade.sh)
6. **Start Immich with traffic held.** Retarget [#2663](https://github.com/RovxBot/homelab-infra/pull/2663) to main after #2647. Merge only after the database gate passes. Verify the server rollout and a Ready pod with zero Service endpoints. Use a local port-forward to the deployment for the health check and use the application SQL gate for VectorChord and both rebuilt indexes. Verify migration fingerprint and counts. The image ships pgvector 0.8.7 and may retain the transferred 0.8.1 catalog version.
7. **Transition and reopen.** Capture a targeted Completed PG19 B2 recovery point. Retarget [#2649](https://github.com/RovxBot/homelab-infra/pull/2649) to main and merge after controlled startup passes. Verify the same claim, `PG_VERSION=19`, regular runtime digest, SQL gate, controlled application health and stable restarts. In the existing StackRox console obtain a fresh Immich image assessment grouped by deployed image digest. Keep raw exports private and record sanitized CVE disposition in #2642. After the runtime and recovery gates pass, retarget [#2661](https://github.com/RovxBot/homelab-infra/pull/2661) to main and merge to restore the original Service selector. Verify internal and external health and Gatus before closing maintenance.
8. **Rollback.** Stop on failed upgrade or acceptance. If Immich has been started, first use a reviewed GitOps change to scale it to zero with the Service isolated. Prepare a main-based rollback PR restoring only `apps/immich/postgres.yaml` from the recorded healthy PG14 revision. Confirm the original claim and UID before merge. The Deployment uses Recreate. Verify PG19 pod removal and target-volume detachment, then check the restored PG14 pin, original claim attachment, source SQL and data. Restore server replicas and the Service selector only after that gate through a separate reviewed PR. After PG19 accepts new writes, preserve the PG19 copy and reconcile intervening writes with owner approval before any rollback that would lose those writes. Retain both claims.

Use the owner `db_psql` function above with [`check-pg-cutover.sql` from #2647](https://github.com/RovxBot/homelab-infra/pull/2647). Compare the source fingerprint and six relation counts against the upgraded database, and capture the application gate after controlled startup and again on the regular runtime. Keep evidence private.

```bash
# After quiesce and before stopping PG14, with the cutover SQL checked out.
db_psql -v phase=source < ops/immich/check-pg-cutover.sql > "$evidence/pg14-source.txt"
pg14_pod=$("${k[@]}" get pod -l app=immich-postgres -o jsonpath='{.items[0].metadata.name}')
test -n "$pg14_pod"
"${k[@]}" logs -f "$pg14_pod" -c postgres --timestamps > "$evidence/pg14-shutdown.log"
# Follow in a separate terminal before merging the database stop PR.

# With PG19 up and the Immich server stopped.
db_psql -v phase=upgrade < ops/immich/check-pg-cutover.sql > "$evidence/pg19-upgrade.txt"

# After controlled startup and again on the regular runtime.
db_psql -v phase=application < ops/immich/check-pg-cutover.sql > "$evidence/pg19-application-$(date -u +%Y%m%dT%H%M%SZ).txt"
"${k[@]}" port-forward deploy/immich-server 12283:2283
# In another terminal.
curl --fail --silent --show-error http://127.0.0.1:12283/api/server/ping
```

### Production PG19 upgrade and controlled startup on 22 December 2026

The production PostgreSQL 19 upgrade succeeded and application-phase SQL validation passed. VectorChord 1.5.0 was installed and both vector indexes were valid. The migration fingerprint and all six representative relation counts matched the PG14 source. All four Immich pods were Ready with zero restarts. The controlled HTTP health check returned HTTP 200 and `pong`.

The owner confirmed completion of the targeted PG19 Backblaze B2 backup. Longhorn reported the volume healthy and its latest backup timestamp as `2026-12-22T07:32:56Z`. [Production evidence](https://github.com/RovxBot/homelab-infra/issues/2642)

### Production regular PG19 runtime acceptance on 22 December 2026

After #2649 reconciled, the owner confirmed that the deployed digest matched the approved pin (`sha256:a1c18549fff597b92a7b7dbe25aac3f0a284195b2ca49d89a5fb15a1a226e0c3`) and PostgreSQL started cleanly on the existing upgraded database. Application-phase SQL passed with VectorChord 1.5.0, pgvector 0.8.1 and both vector indexes. The migration fingerprint and all six representative relation counts matched the PG14 source. The controlled HTTP health check returned `pong`. All four Immich pods were Ready with zero restarts, and the Service remained isolated. [Runtime PR](https://github.com/RovxBot/homelab-infra/pull/2649)

The runtime gate for #2661 passed. Retain the original PG14 and upgraded PG19 database volumes. Verify internal and external health and Gatus after traffic reopens. Deployed-digest StackRox assessment and security acceptance remain open in #2642. [Traffic reopening PR](https://github.com/RovxBot/homelab-infra/pull/2661)

## Application acceptance

Record deployed Git commit, running image digests, observed deployment generation, available replicas, ready endpoints, migration completion and stable restart counts. Check Gatus internal and external recovery across successive evaluations. From a permitted internal path and from the actual external path, check `/api/server/ping`, sign in with the existing Entra flow and verify access to a known authorized library. Retrieve an original photo and video, play a transcode, view thumbnails and verify metadata and albums. Use smart search with a known result and confirm ML activity plus face results. If explicitly approved, upload a disposable test asset, verify processing and remove it through the application. Compare backup settings and encrypted key references, latest Restic evidence and PostgreSQL recovery points. Reopen normal ingests only after the relevant owner gate. Keep the incidents open through demonstrated availability and security acceptance.

## Offline verification on 20 December 2026

For PR #2645, a network-isolated PostgreSQL 14.19 fixture loaded all 104 rows from the owner's private CSV with checksums enabled, the same extension versions and representative notification and vector objects. The fixture ran on the pinned PG14 image, index digest `sha256:bcf63357191b76a916ae5eb93464d65c07511da41e3bf7a8416db519b40b1c23`, linux/amd64 manifest `sha256:b1d33572a9a0634aa6d344077467ad32847812a37fa3859f702952cba22a2f55`. Preview returned the expected repaired fingerprint while preserving the original fingerprint. Commit preserved all 104 names and all 63 original ISO values. The stale and repeated commit, wrong database, other session, changed name and inverted ISO guards rejected their fixtures.

Kysely 0.29.9 with the v4.0.0 file-provider keys and production ordered validation rejected the original history and accepted the repaired history including the actual tie. The test targeted the 104th key with migration callbacks set to fail if invoked. It observed zero callbacks, 104 applied keys and 13 pending keys. Inverting two ISO records caused both the SQL guard and Kysely validation to reject the fixture. Production recovery point, startup and application evidence are recorded above.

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

## Isolated PG19 verification on 22 December 2026

A local network-isolated linux/amd64 fixture used the exact production PG14 pin and both proposed PG19 platform digests. Under UID/GID 999, the fixture passed the new media SQL and the PG14 source gate. The regular PG19 startup guard rejected the unupgraded fixture. The official upgrade script completed on the configured paths. The PG19 upgrade gate preserved the 117-row test history hash, six table counts and stored test embeddings. Recreating VectorChord and the indexes in the fixture exercised the application SQL gate. The regular image reopened the same directory through its guarded entrypoint and returned identical SQL evidence. The fixture retained pgvector 0.8.1 and recreated VectorChord 1.5.0. Production restore, actual Immich server index rebuild, capacity and timing remain owner qualification gates.
