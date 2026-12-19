# WotLK MySQL recovery from Backblaze B2

**Draft** for [#2498](https://github.com/RovxBot/homelab-infra/issues/2498) · Intended Wiki destination [AzerothCore WotLK](https://github.com/RovxBot/homelab-infra/wiki/AzerothCore-WotLK)

## 13 December 2026 — practical recovery accepted, original retirement approved

The [practical B2 recovery exercise and cleanup](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7664513613) restored the exact completed full backup to an independent 20 GiB volume, verified MySQL 8.0.46, matching server identity, all 528 restored base tables (28/144/30/326), application authentication and three healthy RW replicas on distinct nodes. The temporary restore was removed and the completed B2 backup preserved. The original capture lock receipt and continuous DDL coverage were unavailable; this proves practical recoverability, not formal application-consistent capture or capture-era inventory equivalence.

The [owner approved permanent original-volume retirement](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7664521971). Remove the old PVC and old PV retention-only declarations from both Kustomize roots, leaving the existing live prune-disabled annotations and Retain policy intact. Reconcile both Flux roots and verify the old objects still exist, the old volume is detached/unreferenced, replacement healthy, and B2 intact. Only then perform guarded deletion of the exact old PVC, released PV, and detached Longhorn volume using UID/resourceVersion preconditions. Do not remove remote backups, backup volumes, targets, or schedules. Measure actual reclaimed disk capacity afterward. No blind rollback to the old database after production writes.

The following cutover and receipt-based restore procedure is historical for this migration. Its scripts assume both original and replacement claims exist; after retirement do not run them unchanged for future restores. This document does not claim retirement has been executed.

## MySQL cutover and application restoration accepted

Independent recovery acceptance on 12 December 2026 at 20:41 ACDT verified 527 tables across four databases and three healthy read-write replicas on each Longhorn volume. [Recovery acceptance evidence](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7649732380)

[Phase 1](https://github.com/RovxBot/homelab-infra/pull/2509) was [accepted on 12 December 2026](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7650158229). Staging MySQL shut down cleanly in 1.71 seconds and the replacement volume detached. Production remained ready on the original volume with three read-write replicas.

[Phase 2 PR #2510](https://github.com/RovxBot/homelab-infra/pull/2510) reconciled production MySQL onto `wotlk-mysql-data` with subPath `mysql` at `/var/lib/mysql`. Verification confirmed the replacement server identity, all 527 tables, authentication and grants, three healthy read-write replacement replicas, and enforcement of the production database network policy. The original volume is detached and retained. Both PVs remain Bound with Retain. The original production MySQL graceful shutdown log remains outstanding. [Phase 2 acceptance evidence](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7652145058)

[Phase 3](https://github.com/RovxBot/homelab-infra/pull/2512) restored the applications after the owner acknowledged the shutdown evidence gap. [Runtime checks](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7662382737) and [owner acceptance](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7662453943) are recorded. Writes have resumed. Retain the original volume. Switching back would require reconciliation. Keep the six WotLK and two Longhorn schedules suspended pending separate review.

## Disposable MySQL B2 qualification

**Proposed for [#2498](https://github.com/RovxBot/homelab-infra/issues/2498). Execution and acceptance pending.** Follow the [Gatus restore](https://github.com/RovxBot/homelab-infra/issues/2432#issuecomment-7644094739) and [cleanup](https://github.com/RovxBot/homelab-infra/issues/2432#issuecomment-7644124343) pattern. MySQL needs a writable disposable copy for local recovery. Never stop production or mount either production claim.

### Freeze the inputs before approval

1. Obtain the capture receipt privately. Match the replacement PVC `wotlk/wotlk-mysql-data` through PV claimRef UID and CSI volumeHandle to the Longhorn source. Record both replacement and retained original PVC/PV names, UIDs, Bound status, Retain policies, handles, volume UIDs, attachment states and production readiness. Require the replacement healthy with three RW replicas and the old volume detached.
2. In `longhorn-system`, read the **named** Backup and Snapshot and the source engine. Match the pinned Backup and Snapshot UIDs and require the snapshot name from the capture record to match the Backup request, Backup status, Snapshot CR and the entry on the running active engine for that source. Require full mode in the capture evidence and Backup request, snapshot ready and unremoved, B2 target available, Backup Completed at 100%, no error, 20 GiB source and nonempty status.url matching that backup and source. Pin this exact URL privately, preserving its query string. Never select by latest, infer full mode from size or use a local clone. Use the independent baseline below. Stop on missing evidence or drift.
3. Check Longhorn node diskStatus against diskSpec by UUID/path, actual filesystem available bytes, reservations, scheduled bytes, configured minimum free percentage and overprovisioning limits. Require Ready, schedulable tagged disks on three distinct healthy nodes. Budget a full 20 GiB per replica **plus** recovery writes, snapshot growth and concurrent workloads. Record each disk's conservative free bytes (lesser of filesystem and Longhorn available), growth allowance and remaining bytes after allocation. Require remaining space above the configured minimum and operational reserve, and scheduled capacity within limits. Check every eligible disk or constrain placement to reviewed disks using existing tags. Recheck immediately before provisioning. Stop for pressure, rebuilds, inadequate compute or uncertain margins. Never clear snapshots to make room.

### Prepare the private evidence

Pin the source handle, snapshot name and actual capture time from the independently reviewed capture evidence. Match that capture to the original MySQL quiescence receipt and verify that the lock was held continuously across the capture. Record the confirmed lock acquisition and release times. Use UTC timestamps with `Z` or `+00:00`. The renderer requires both Snapshot `status.creationTime` and the named engine snapshot's `created` to equal the pinned capture time. It requires lock acquisition ≤ capture < lock release.

On Longhorn v1.13.0, the engine assigns the time of backup initialization to the backupstore snapshot record. Backupstore copies it into Backup `status.snapshotCreatedAt`. The renderer requires actual capture ≤ backup initialization (`status.snapshotCreatedAt`) ≤ upload completion (`status.backupCreatedAt`). The 13 December 2026 readback was 00:05:24Z, 00:05:27Z and 01:08:52Z respectively. Equal instants are allowed in the backup sequence because the fields can have one-second precision. [Issue evidence](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7663615622) · [Longhorn engine v1.13.0](https://github.com/longhorn/longhorn-engine/blob/v1.13.0/pkg/backup/main.go#L111-L114) · [Pinned backupstore](https://github.com/longhorn/backupstore/blob/57b3845ad4ef/deltablock.go#L586-L589)

The capture receipt omitted the schema inventory. Establish the capture-era inventory from the post-upgrade replacement server. The [AzerothCore upgrade applied 106 SQL queries](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7662382737) after cutover, so the earlier migration inventory is historical. Obtain the replacement UUID independently from the accepted cutover record and compare it with the source read below.

Use a private Bash session on the host with the encrypted vault. From the reviewed checkout use Python with PyYAML, jq and kubectl. Load `CTX`, `BACKUP`, `SNAPSHOT`, `BACKUP_UID`, `SNAPSHOT_UID` and `EXPECTED` (independent UUID) privately from the reviewed receipt and records. Load `SOURCE_VOLUME`, `CAPTURE_TIME`, `LOCK_ACQUIRED_AT` and `LOCK_RELEASED_AT` from the independent evidence above before preflight reads the cluster. Keep the original evidence with the reviewed inputs in the vault. Disable tracing and session logging. The steps use the pinned context. Review all private files locally, including errors on failure. Run each gate separately and stop on any error. [Preflight and restore steps](https://github.com/RovxBot/homelab-infra/blob/main/scripts/wotlk-b2-steps.sh)

Before creating files, confirm that `/mnt/wotlk-backup` is the approved vault on this host and match its mounted block device to the expected encrypted mapping. The commands require the vault itself to be mounted on a device of type `crypt`. Stop if the mount or mapping cannot be verified. Keep all restore evidence in the resulting private directory outside Git.

```bash
source scripts/wotlk-b2-steps.sh
[[ $(realpath -e /mnt/wotlk-backup) == /mnt/wotlk-backup ]]
vault_device=$(findmnt --mountpoint /mnt/wotlk-backup --noheadings --raw --output MAJ:MIN)
[[ $(lsblk --nodeps --noheadings --raw --output TYPE "/dev/block/$vault_device") == crypt ]]
D=$(mktemp -d -- /mnt/wotlk-backup/wotlk-b2-2498.XXXXXXXX)
[[ $(stat -c %a -- "$D") == 700 ]]
RUN=wotlk-b2-2498-$(date -u +%Y%m%dt%H%M%Sz)-$(openssl rand -hex 6)
jq -n --arg volume "${SOURCE_VOLUME:?}" --arg snapshot "${SNAPSHOT:?}" \
  --arg captured "${CAPTURE_TIME:?}" --arg locked "${LOCK_ACQUIRED_AT:?}" \
  --arg released "${LOCK_RELEASED_AT:?}" \
  '{sourceVolume:$volume,snapshotName:$snapshot,captureTime:$captured,
    lockAcquiredAt:$locked,lockReleasedAt:$released}' >"$D/capture.json"
preflight
python3 scripts/wotlk_b2_restore.py "$D" "$RUN" "$BACKUP_UID" "$SNAPSHOT_UID"
date -u +%FT%TZ >"$D/source-read-start"
k -n wotlk exec -i wotlk-mariadb-0 -c mysql -- bash -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --no-defaults --protocol=socket -uroot -BN --raw
' >"$D/source" <<'SQL'
SELECT @@server_uuid;
SELECT CONCAT(TABLE_SCHEMA,".",TABLE_NAME) FROM information_schema.tables
WHERE TABLE_SCHEMA IN ("acore_auth","acore_characters","acore_playerbots","acore_world")
AND TABLE_TYPE="BASE TABLE" ORDER BY BINARY TABLE_SCHEMA,BINARY TABLE_NAME;
SQL
date -u +%FT%TZ >"$D/source-read-end"
[[ $(head -1 "$D/source") == "$EXPECTED" ]]
tail -n +2 "$D/source" >"$D/baseline"
LC_ALL=C sort -cu "$D/baseline" 2>>"$D/errors"
for db in acore_auth acore_characters acore_playerbots acore_world; do
  count=$(grep -c "^${db}[.]" "$D/baseline")
  printf '%s %s\n' "$db" "$count"
done >"$D/counts"
```

Have an independent reviewer verify the exact sorted base-table list and counts, the independently recorded UUID, and that the application upgrade completed before the named snapshot. Establish continuous DDL coverage from that snapshot's UTC creation time through the recorded end of the source inventory read. Use complete binary or audit logs with verified coverage for all four schemas and all DDL paths, including creates, drops, alters and renames. Verify logging configuration, filters and retention across the interval and confirm that no DDL changed any of the four schemas. Use deployment and migration history as corroboration. Record the snapshot identity, interval, reviewed inventory and dynamic counts, and evidence references privately before seeking separate execution approval.

If the timeline, identity or continuous DDL coverage cannot be established, record the limitation and stop qualification. Agree on a fresh bounded capture with an inventory recorded during quiescence and independently reviewed. Any fresh capture requires separate approval and must wait until the current upload finishes.

### Build and review one isolated run

Use a unique `wotlk-b2-2498-<utc>-<nonce>` name and run label on every temporary object. Reject collisions. Keep rendered inputs private. Review admission defaults, selectors and server dry-runs before each stage. Use a separately approved, create-only disposable run outside production reconciliation. Never edit Flux objects or reuse staging.

1. In `wotlk`, adapt the [staging deny policy](https://github.com/RovxBot/homelab-infra/blob/main/apps/wotlk/mysql-staging/networkpolicy.yaml) to select only the unique run label. Keep explicit ingressDeny/fromEntities and egressDeny/toEntities both `[all]`. Verify active Cilium enforcement including host traffic. With a disposable, credential-free, volumeless probe using the same labels, confirm actual ingress and egress policy drops against controlled peers in both directions, including DNS egress. Require policy verdicts, since timeouts alone prove little. Remove the probe. Stop if enforcement is disabled or unproven. Leave cluster networking unchanged.
2. Derive **new** StorageClass and PVC objects from the [20 GiB storage template](https://github.com/RovxBot/homelab-infra/blob/main/apps/wotlk/mysql-staging/storage.yaml). Remove Flux annotations. Point the new RWO Filesystem PVC only at the new class. Keep Retain, ext4, v1, three replicas, replicaSoftAntiAffinity disabled and verified disk selector. Set parameters.fromBackup to the pinned Backup status.url and backupTargetName to its verified target. Exclude recurring jobs and restored job memberships. Verify the new Bound PV claimRef UID, distinct CSI handle, Longhorn volume UID, spec.fromBackup, size 21474836480 and restore provenance before mounting. Reject any alias to either protected volume.
3. Use one bare Pod with restartPolicy Never, no service account token, service links, host networking, ports, Service or application containers. Use only unique workload labels and verify no Service selects them. Copy the [staging container](https://github.com/RovxBot/homelab-infra/blob/main/apps/wotlk/mysql-staging/mysql.yaml) resources, read-only config and three Secret references. Omit probes and MYSQL_ROOT_HOST. Mount **only the new PVC** at `/var/lib/mysql` with `subPath: mysql`. Pin `mysql:8.0@sha256:7dcddc01f13bab2f15cde676d44d01f61fc9f99fe7785e86196dfc07d358ae2b`. Override the image entrypoint with the following shell command via `command: ["/bin/bash", "-ec"]` and one multiline argument. Allow ample graceful termination time. This prevents empty-directory initialization.

```bash
cd /var/lib/mysql
test -s auto.cnf && test -s ibdata1 && test -d mysql || exit 1
exec mysqld --user=mysql --datadir=/var/lib/mysql --socket=/tmp/verify.sock \
  --pid-file=/tmp/verify.pid --skip-networking --mysqlx=0 \
  --event-scheduler=DISABLED --skip-replica-start --super-read-only=ON
```

4. Confirm enforcement on the actual Pod endpoint, no production EndpointSlice membership and no TCP listeners (including 3306 and 33060). Require restoreRequired cleared, exact lastRestoredBackup on the active engine, no active restore, errors or rebuilds, healthy volume and three running healthy replicas on distinct nodes mapped to three RW engine entries. Check headroom again and inspect MySQL recovery logs privately. Stop on corruption, forced recovery, unexpected initialization or any failed gate.

After separate execution approval set `EXECUTE_RUN=$RUN`. For each stage run the review command first, inspect the admitted object against the rendered file and gates above, then issue its create command separately. Never pipe the entire sequence into Bash. Verify the created object against admission before proceeding. Keep the creation receipts immutable. Keep CTX and RUN fixed for the entire session. Inspect the private preflight files for the required health, binding, schedule and capacity evidence. Compare Longhorn diskStatus.storageAvailable to independently measured filesystem free bytes on each eligible node. Supply a controlled peer IP and its listening port privately. From that peer attempt HTTP to the probe Pod IP on 8080 and retain matching Cilium drop evidence for all three attempts. Nonzero client exits alone are insufficient.

```bash
stage policy review
stage policy create
stage probe review
stage probe create
k -n wotlk get cep "$RUN-probe" -o json >"$D/probe.endpoint"
k -n wotlk exec "$RUN-probe" -- wget -T 3 -O /dev/null "http://$PEER:$PORT" >"$D/http" || true
k -n wotlk exec "$RUN-probe" -- nslookup kubernetes.default.svc >"$D/dns" || true
# Only after explicit probe removal approval and verified drops
REMOVE_PROBE=$RUN remove_one probe
k -n wotlk wait --for=delete "pod/$RUN-probe" --timeout=90s >/dev/null
stage sc review
stage sc create
lh nodes >"$D/disks.before-pvc"
# Recheck disk and workload gates before provisioning
stage pvc review
stage pvc create
k -n wotlk wait --for=jsonpath='{.status.phase}'=Bound "pvc/$RUN" --timeout=10m >/dev/null
record_storage
# Review scratch provenance, job exclusion and distinct identities before mounting
stage verifier review
stage verifier create
k -n wotlk get cep "$RUN" -o json >"$D/verifier.endpoint"
k -n wotlk get svc,endpointslice -o json >"$D/services"
k -n wotlk logs "$RUN" >"$D/recovery"
lh volumes "$HANDLE" >"$D/restored"
lh engines -l "longhornvolume=$HANDLE" >"$D/active"
lh replicas -l "longhornvolume=$HANDLE" >"$D/copies"
lh nodes >"$D/disks.after"
jq -e --arg b "$BACKUP" '[.items[]|select(.spec.active)] | length==1 and
  (.[0].status | .lastRestoredBackup==$b and .currentState=="running" and
  (.replicaModeMap|length==3 and all(.=="RW")) and
  all(.restoreStatus[]?; .isRestoring==false and (.error // "")==""))' "$D/active" >/dev/null
jq -e --slurpfile e "$D/active" '[.items[] | select(.spec.active and .status.currentState=="running"
  and (.spec.healthyAt|length)>0 and (.spec.failedAt // "")=="")] |
  (map(.spec.nodeID)|unique|length)==3 and (map(.metadata.name)|sort)==
  ($e[0].items[]|select(.spec.active)|.status.replicaModeMap|keys)' "$D/copies" >/dev/null
k -n wotlk exec "$RUN" -- bash -ec '
  for f in /proc/net/tcp /proc/net/tcp6; do
    [[ -r $f ]] || exit 1
    while read -r n local remote state rest; do [[ $state != 0A ]] || exit 1; done <"$f"
  done'
```

### Validate over the socket

Save the next block as `$D/check.sh`. It chooses the first base table in each restored schema, reads it under the application account and suppresses all row output. Require one native OK per base table and an exact match between the list of checked tables and the independently verified baseline. Report the per-schema counts from `$D/counts` after the match succeeds.

```bash
set +x
set -euo pipefail
expected=${1:?source UUID required}
[[ $expected =~ ^[0-9a-fA-F-]{36}$ ]]
client=(mysql --no-defaults --protocol=SOCKET --socket=/tmp/verify.sock -BN --raw)
root_sql() { MYSQL_PWD="$MYSQL_ROOT_PASSWORD" "${client[@]}" -uroot -e "$1"; }
identity=$(root_sql "SELECT @@server_uuid,VERSION(),@@skip_networking,@@event_scheduler,@@super_read_only,
 (SELECT COUNT(*) FROM information_schema.plugins WHERE plugin_name='mysqlx' AND plugin_status='ACTIVE')")
[[ $identity == "$expected"$'\t8.0.46\t1\tDISABLED\t1\t0' ]]
[[ -n $MYSQL_USER && $MYSQL_USER != root && -n $MYSQL_PASSWORD ]]
for db in acore_auth acore_characters acore_playerbots acore_world; do
  query="SELECT TABLE_NAME FROM information_schema.tables WHERE TABLE_SCHEMA='$db' AND TABLE_TYPE='BASE TABLE' ORDER BY BINARY TABLE_NAME"
  tables=$(root_sql "$query")
  [[ -n $tables ]]
  app=$(MYSQL_PWD="$MYSQL_PASSWORD" "${client[@]}" -u"$MYSQL_USER" -D "$db" \
    -e "SELECT SUBSTRING_INDEX(CURRENT_USER(),'@',1),DATABASE()")
  [[ $app == "$MYSQL_USER"$'\t'"$db" ]]
  first=${tables%%$'\n'*}
  [[ $first =~ ^[a-zA-Z0-9_$]+$ ]]
  MYSQL_PWD="$MYSQL_PASSWORD" "${client[@]}" -u"$MYSQL_USER" -D "$db" \
    -e "SELECT * FROM \`$first\` LIMIT 1" >/dev/null
  while IFS= read -r name; do
    [[ $name =~ ^[a-zA-Z0-9_$]+$ ]]
    result=$(root_sql "CHECK TABLE \`$db\`.\`$name\`")
    [[ $result == "$db.$name"$'\tcheck\tstatus\tOK' ]]
    printf '%s.%s\n' "$db" "$name"
  done <<< "$tables"
  after=$(root_sql "$query")
  [[ $after == "$tables" ]]
done
```

Run only after all endpoint, engine and recovery gates pass.

```bash
[[ $(k -n wotlk get pod "$RUN" -o jsonpath='{.metadata.uid}') == "$(jq -er .metadata.uid "$D/verifier.created")" ]]
{ printf 'set -- %q\n' "$EXPECTED"; cat "$D/check.sh"; } |
  k -n wotlk exec -i "$RUN" -- bash -s >"$D/results"
cmp -s "$D/baseline" "$D/results"
```

### Guard cleanup

On failure, stop qualification, preserve isolation and evidence and review disposition separately. Never run cleanup from an exit trap. On success, record the backup ID, source identity match, replica nodes, minimum remaining headroom, per-schema totals, authentication and check outcomes. Reconfirm production health and protected bindings.

1. Require explicit cleanup approval for the recorded run. Before each deletion re-read the exact object and verify context, scope, run label, UID and ownership chain against the creation record. Use API DeleteOptions UID and resourceVersion preconditions. Stop on mismatch or unexpected consumers. Never use wildcard, selector deletion, force or finalizer removal.
2. Terminate the verifier gracefully. Confirm clean shutdown, no remaining mounts or VolumeAttachments and detached temporary volume. Confirm the PV still has Retain and points solely to the distinct recorded handle. Delete only the temporary PVC, wait for Released, verify claimRef UID, then remove the temporary PV.
3. Confirm no PV references the disposable handle, no backup or recurring operation is active and both protected handles remain excluded. Remove only the detached temporary Longhorn Volume by recorded UID. Verify its replicas disappear normally. Remove the unused temporary StorageClass and finally the run policy after all run Pods are gone.
4. Compare both production bindings and health to baseline, verify scratch inventory absent and re-read the same Completed B2 Backup and source Snapshot. Record the comparison in #2498 without secrets, URLs or table contents. Never delete Backup, BackupVolume, BackupTarget, source Snapshot or B2 objects, or change retention or schedules.

After independent cleanup approval set `CLEANUP_RUN=$RUN`. Execute one removal at a time at the corresponding gate above. The dynamically provisioned PV and Volume use the recorded claim UID, handle and object receipts in place of inherited run labels. Inspect consumers and attachments again before each storage removal. Recheck detached state after PVC release. A conflict, unexpected object or incomplete deletion requires a stop and fresh review.

```bash
k -n wotlk logs -f "$RUN" >"$D/shutdown" &
remove_one verifier
k -n wotlk wait --for=delete "pod/$RUN" --timeout=6m >/dev/null
k get pods,volumeattachments -A -o json >"$D/consumers"
lh volumes "$HANDLE" >"$D/detached"
[[ $(binding "$RUN" final) == "$HANDLE" ]]
remove_one pvc
k -n wotlk wait --for=delete "pvc/$RUN" --timeout=2m >/dev/null
k wait --for=jsonpath='{.status.phase}'=Released "pv/$HANDLE" --timeout=2m >/dev/null
remove_one pv
k wait --for=delete "pv/$HANDLE" --timeout=2m >/dev/null
k get pv -o json | jq -e --arg h "$HANDLE" 'all(.items[]; .spec.csi.volumeHandle!=$h)' >/dev/null
lh engines -l "longhornvolume=$HANDLE" >"$D/final-engines"
remove_one volume
k -n longhorn-system wait --for=delete "volumes.longhorn.io/$HANDLE" --timeout=5m >/dev/null
lh replicas -l "longhornvolume=$HANDLE" | jq -e '.items|length==0' >/dev/null
k get pvc,pv,pod -A -o json >"$D/remaining"
remove_one sc
remove_one policy
mkdir "$D/after"
( D=$D/after; preflight )
```
