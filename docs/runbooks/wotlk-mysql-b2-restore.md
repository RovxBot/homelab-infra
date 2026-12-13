# WotLK MySQL recovery from Backblaze B2

**Draft** for [#2498](https://github.com/RovxBot/homelab-infra/issues/2498) · Intended Wiki destination [AzerothCore WotLK](https://github.com/RovxBot/homelab-infra/wiki/AzerothCore-WotLK)

The cutover evidence below predates the proposed B2 exercise. This document grants no execution or cleanup approval.

## MySQL cutover and application restoration accepted

Independent recovery acceptance on 12 December 2026 at 20:41 ACDT verified 527 tables across four databases and three healthy read-write replicas on each Longhorn volume. [Recovery acceptance evidence](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7649732380)

[Phase 1](https://github.com/RovxBot/homelab-infra/pull/2509) was [accepted on 12 December 2026](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7650158229). Staging MySQL shut down cleanly in 1.71 seconds and the replacement volume detached. Production remained ready on the original volume with three read-write replicas.

[Phase 2 PR #2510](https://github.com/RovxBot/homelab-infra/pull/2510) reconciled production MySQL onto `wotlk-mysql-data` with subPath `mysql` at `/var/lib/mysql`. Verification confirmed the replacement server identity, all 527 tables, authentication and grants, three healthy read-write replacement replicas, and enforcement of the production database network policy. The original volume is detached and retained. Both PVs remain Bound with Retain. The original production MySQL graceful shutdown log remains outstanding. [Phase 2 acceptance evidence](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7652145058)

[Phase 3](https://github.com/RovxBot/homelab-infra/pull/2512) restored the applications after the owner acknowledged the shutdown evidence gap. [Runtime checks](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7662382737) and [owner acceptance](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7662453943) are recorded. Writes have resumed. Retain the original volume. Switching back would require reconciliation. Keep the six WotLK and two Longhorn schedules suspended pending separate review.

## Disposable MySQL B2 qualification

**Proposed for [#2498](https://github.com/RovxBot/homelab-infra/issues/2498). Execution and acceptance pending.** Follow the [Gatus restore](https://github.com/RovxBot/homelab-infra/issues/2432#issuecomment-7644094739) and [cleanup](https://github.com/RovxBot/homelab-infra/issues/2432#issuecomment-7644124343) pattern. MySQL needs a writable disposable copy for local recovery. Never stop production or mount either production claim.

### Freeze the inputs before approval

1. Obtain the capture receipt privately. Match the replacement PVC `wotlk/wotlk-mysql-data` through PV claimRef UID and CSI volumeHandle to the Longhorn source. Record both replacement and retained original PVC/PV names, UIDs, Bound status, Retain policies, handles, volume UIDs, attachment states and production readiness. Require the replacement healthy with three RW replicas and the old volume detached.
2. In `longhorn-system`, read the **named** Backup and Snapshot and match their UIDs, source handle, snapshot name and UTC creation time to the application-quiesced interval. Require full mode in capture evidence, snapshot ready, B2 target available, Backup Completed at 100%, no error, 20 GiB source and nonempty status.url matching that backup and source. Pin this exact URL privately, preserving its query string. Never select by latest, infer full mode from size or use a local clone. Record source `SELECT @@server_uuid` and per-schema base table inventory at capture, or independently verify the same source identity and unchanged DDL since capture. Stop on missing evidence or drift.
3. Check Longhorn node diskStatus against diskSpec by UUID/path, actual filesystem available bytes, reservations, scheduled bytes, configured minimum free percentage and overprovisioning limits. Require Ready, schedulable tagged disks on three distinct healthy nodes. Budget a full 20 GiB per replica **plus** recovery writes, snapshot growth and concurrent workloads. Record each disk's conservative free bytes (lesser of filesystem and Longhorn available), growth allowance and remaining bytes after allocation. Require remaining space above the configured minimum and operational reserve, and scheduled capacity within limits. Check every eligible disk or constrain placement to reviewed disks using existing tags. Recheck immediately before provisioning. Stop for pressure, rebuilds, inadequate compute or uncertain margins. Never clear snapshots to make room.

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

### Validate over the socket

Via exec into the recorded temporary Pod only, run this Bash block with the independently recorded source UUID as argument 1. Keep tracing disabled and credentials inside the container. Compare the sorted inventory with the capture evidence privately. Counts can change after migrations. Accept only exact agreement, successful application access in each schema and one clean native result per base table.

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
  count=0
  while IFS= read -r name; do
    [[ $name =~ ^[a-zA-Z0-9_$]+$ ]]
    result=$(root_sql "CHECK TABLE \`$db\`.\`$name\`")
    [[ $result == "$db.$name"$'\tcheck\tstatus\tOK' ]]
    printf '%s.%s\n' "$db" "$name"
    ((++count))
  done <<< "$tables"
  after=$(root_sql "$query")
  [[ $after == "$tables" ]]
  printf '%s checked=%d\n' "$db" "$count"
done
```

### Guard cleanup

On failure, stop qualification, preserve isolation and evidence and review disposition separately. Never run cleanup from an exit trap. On success, record the backup ID, source identity match, replica nodes, minimum remaining headroom, per-schema totals, authentication and check outcomes. Reconfirm production health and protected bindings.

1. Require explicit cleanup approval for the recorded run. Before each deletion re-read the exact object and verify context, scope, run label, UID and ownership chain against the creation record. Use API DeleteOptions UID and resourceVersion preconditions. Stop on mismatch or unexpected consumers. Never use wildcard, selector deletion, force or finalizer removal.
2. Terminate the verifier gracefully. Confirm clean shutdown, no remaining mounts or VolumeAttachments and detached temporary volume. Confirm the PV still has Retain and points solely to the distinct recorded handle. Delete only the temporary PVC, wait for Released, verify claimRef UID, then remove the temporary PV.
3. Confirm no PV references the disposable handle, no backup or recurring operation is active and both protected handles remain excluded. Remove only the detached temporary Longhorn Volume by recorded UID. Verify its replicas disappear normally. Remove the unused temporary StorageClass and finally the run policy after all run Pods are gone.
4. Compare both production bindings and health to baseline, verify scratch inventory absent and re-read the same Completed B2 Backup and source Snapshot. Record the comparison in #2498 without secrets, URLs or table contents. Never delete Backup, BackupVolume, BackupTarget, source Snapshot or B2 objects, or change retention or schedules.
