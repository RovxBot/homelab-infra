# WotLK MySQL recovery from Backblaze B2

**Historical procedure — retired 30 December 2026.** The operator approved
retirement of the MySQL 8.0 staging, prior production rollback and upgrade
artifact after MySQL 8.4 production acceptance. Do not apply these 8.0
fixtures, recreate the former Flux owner or back up obsolete volumes.
The active claim is `wotlk-mysql-production84-20261223`. Its existing
backup and production manifests are not part of this retirement.

**Draft** for [#2644](https://github.com/RovxBot/homelab-infra/issues/2644) · Recovery history [#2498](https://github.com/RovxBot/homelab-infra/issues/2498) · Intended Wiki destination [AzerothCore WotLK](https://github.com/RovxBot/homelab-infra/wiki/AzerothCore-WotLK)

## 23 December 2026 — Static MySQL 8.0 performance restore

The owner restored existing B2 backup `system-backup-3da929b2a7834ac5` from production volume `pvc-95171bd8-4907-4f53-8442-ea0ac206addc`. The verified snapshot timestamp is `2026-12-20T04:17:48Z`. The backup completed at `2026-12-20T06:24:26Z` with 100% progress and no error. The restored volume `wotlk-mysql-staging-20261222`, UID `37e8926a-8395-4e0c-9fb3-caf3ff5cd866`, completed its restore at `2026-12-22T13:23:29Z`. The exact private B2 URL matched. It was detached and unbound with 20 GiB capacity and 11,316,236,288 allocated bytes. Longhorn reported V1, disk selector `wotlk-mysql`, data locality disabled, encryption false and an empty recurring job selector. Its replicas on metal0, metal6 and metal7 had healthy timestamps, empty failure timestamps and were stopped while detached. [Qualification record](https://github.com/RovxBot/homelab-infra/issues/2644)

The owner accepted the independent restore qualification on 23 December 2026 ACDT after PR #2673 merged at `21d9e978e2aada4cf10d54f33a0026b5051f5f85`. The 20 GiB RWO static PV and PVC bound with Retain. The verifier on metal7 passed realized Cilium deny-all, Service and EndpointSlice exclusion, CSI attachment and three healthy RW replicas on metal0, metal6 and metal7. MySQL 8.0.46 completed InnoDB initialization and XA recovery with port 0. Source UUID, full durability, disabled events and replication, and root and application socket authentication passed. Native `CHECK TABLE` passed for all 528 base tables (auth 28, characters 144, playerbots 30, world 326). The exact current production base-table inventory matched. The owner accepted that inventory in place of continuous historical DDL evidence for this staging restore only. Historical schema continuity and row equality remain unverified. [Owner acceptance and runtime evidence](https://github.com/RovxBot/homelab-infra/issues/2644#issuecomment-7972010207)

Socket shutdown was requested at 23:26:42Z on 22 December. The owner transcript recorded `Shutdown complete` at 23:26:44Z and the saved Pod termination JSON recorded Succeeded/Completed, exit 0 and zero restarts. The `mysqladmin` exec returned 137. The completed verifier was later absent and its removal mechanism is unverified. A later redirect may have truncated the local shutdown log. The original transcript and saved termination JSON preserve the evidence. The final detached guard passed with the PV and PVC still Bound, and production MySQL, Authserver and Worldserver were Ready with zero restarts. The verifier deny-all policy was retained. [Shutdown and detach evidence](https://github.com/RovxBot/homelab-infra/issues/2644#issuecomment-7972010207)

### Preflight and prebind after owner approval

These prebind and verifier steps record the qualification procedure. For the already qualified static claim, proceed to [post-merge runtime acceptance](#post-merge-runtime-acceptance).

Use the reviewed checkout, the explicit approved Kubernetes context `CTX`, and a new private directory `D` on the approved encrypted vault verified as described in [Prepare the private evidence](#prepare-the-private-evidence). Set `EXPECTED` from the independently verified source MySQL UUID and put the reviewed sorted schema and base-table inventory in `$D/baseline`. Require capture-era evidence or a verified inventory with continuous DDL coverage back through the snapshot unless the owner approves a staging-only exception. Keep receipts, logs, URLs, UUID of the MySQL instance, inventory and stderr in the vault. Run each gate separately. Stop on any error outside the shutdown handling below.

Use the regular gap between backups and confirm no running or scheduled-during-the-window SystemBackup, volume backup, restore, rebuild or maintenance will affect the operation. Check expected production workloads before and after. The storage guard checks the exact B2 readback and the live production StatefulSet, Pod, PVC, PV and Longhorn identities. It examines volume labels, selectors and the default recurring-job group. A default membership with an empty group is acceptable. A job in that group, or any inherited job membership, is a stop condition. Resolve discrepancies through owner review without modifying shared settings or schedules. [Longhorn recurring jobs](https://longhorn.io/docs/1.13.1/snapshots-and-backups/scheduling-backups-and-snapshots/)

The guard requires each replica disk to retain at least 25% free after reserving another 20 GiB. Check the actual filesystem behind each Longhorn replica path using approved read-only diagnostics before starting the verifier. Compare its free bytes with Longhorn `storageAvailable` and apply the same gate to the lower reading. Confirm the three reported nodes match metal0, metal6 and metal7 for this first attachment. Stop if disk placement or free space differs from the reviewed evidence. Explicit empty storage classes disable dynamic provisioning and the PV and PVC reserve each other by name. Kubernetes supplies the claimRef UID at bind time. [Longhorn static binding](https://longhorn.io/docs/1.13.1/nodes-and-volumes/volumes/create-volumes/)

```bash
source scripts/wotlk-b2-steps.sh
M=ops/wotlk/mysql-static-restore
V=wotlk-mysql-staging-20261222
POD=$V-verify
guard() { python3 -m scripts.wotlk_mysql_benchmark --context "${CTX:?}" --static "$@"; }
guard --check-storage unbound >"$D/unbound.json"
k -n wotlk get deploy/wotlk-mysql-staging,rs,pod -o json >"$D/workloads.before.json"
lh nodes >"$D/disks.before.json"
k -n longhorn-system get cronjob,job,systembackups.longhorn.io -o json >"$D/jobs.before.json"
k create --dry-run=server -f "$M/pv.yaml" -o json >"$D/static-pv.admitted.json"
k create --dry-run=server -f "$M/pvc.yaml" -o json >"$D/static-pvc.admitted.json"
```

Review both admission results and preflight receipts. After approval, rerun the unbound guard, then create the PV before the PVC. Keep the create response for the PVC so the next guard uses its recorded UID.

```bash
guard --check-storage unbound >"$D/unbound.final.json"
k create -f "$M/pv.yaml" -o json >"$D/static-pv.created.json"
k create -f "$M/pvc.yaml" -o json >"$D/static-pvc.created.json"
k -n wotlk wait --for=jsonpath='{.status.phase}'=Bound "pvc/$V" --timeout=2m
CLAIM_UID=$(jq -er '.metadata.uid | select(length>0)' "$D/static-pvc.created.json")
storage_guard() { guard --claim "$V" --claim-uid "$CLAIM_UID" "$@"; }
storage_guard --check-storage detached >"$D/bound-detached.json"
k get "pv/$V" -o json >"$D/static-pv.bound.json"
```

### Run the isolated verifier after owner approval

Review admitted policy and Pod files. Check that the policy selects only the verifier label, there is no Service selector matching it, the MySQL image matches production, and the only PVC mount is the reviewed staging restore. Compare the admitted file with the reviewed manifest. Confirm the independent filesystem readings and the attachment window again immediately before creating the Pod. The verifier starts directly with existing data files, keeps full durability and uses super-read-only mode while MySQL completes any crash recovery.

```bash
k create --dry-run=server -f "$M/policy.yaml" -o json >"$D/static-policy.admitted.json"
k create --dry-run=server -f "$M/verifier.yaml" -o json >"$D/static-pod.admitted.json"
# After admission review and explicit owner approval
k create -f "$M/policy.yaml" -o json >"$D/static-policy.created.json"
storage_guard --check-storage detached >"$D/pre-attach.json"
k create -f "$M/verifier.yaml" -o json >"$D/static-pod.created.json"
POD_UID=$(jq -er '.metadata.uid | select(length>0)' "$D/static-pod.created.json")
k -n wotlk wait --for=condition=Ready "pod/$POD" --timeout=6m
storage_guard --check-storage verifier --pod "$POD" --pod-uid "$POD_UID" >"$D/attached.json"
k -n wotlk logs "$POD" -c mysql >"$D/recovery.log"
lh engines -l "longhornvolume=$V" >"$D/engine.json"
lh replicas -l "longhornvolume=$V" >"$D/replicas.json"
```

The verifier guard checks the Cilium agent's realized ingress and egress denies, no Service selection or EndpointSlice membership, the CSI attachment on the Pod node, healthy Longhorn state and three independent running replicas mapped to engine RW entries. Check startup logs privately for completed InnoDB recovery and ready-for-connections. If crash recovery ran, require the matching completion and inspect warnings. Stop on corruption, forced recovery, unexpected initialization, upgrade, or errors. Record the engine's `lastRestoredBackup` if populated. Longhorn can clear that field when restarting an already restored engine. The persistent `fromBackup` must still match the approved backup URL byte for byte.

An EndpointSlice with a null or empty endpoint list contributes no endpoints. Malformed EndpointSlice evidence stops the guard. Unexpected errors report the failing check and exception type without printing the raw error or API response. Require a successful guard receipt before continuing to SQL verification.

```bash
{ printf 'set -- %q\n' "${EXPECTED:?}"; cat scripts/wotlk_mysql_verify_restore.sh; } |
  k -n wotlk exec -i "$POD" -c mysql -- bash -s >"$D/inventory.checked"
cmp -s "$D/baseline" "$D/inventory.checked"
for db in acore_auth acore_characters acore_playerbots acore_world; do
  printf '%s %s\n' "$db" "$(grep -c "^$db[.]" "$D/inventory.checked")"
done
```

Successful validation includes the pinned server version, expected server UUID, no TCP listeners, disabled events, stopped replication, durability settings, root and application socket login, one application read per schema and successful `CHECK TABLE` on each base table. Only schema names, aggregate counts and pass/fail results belong in the issue. Preserve isolated evidence if any gate fails and agree on disposition with the owner.

### Shut down and confirm detach before staging activation

Check whether the approved verifier still exists using `k -n wotlk get "pod/$POD" --ignore-not-found -o name`. Successful empty output means it is absent. An API error stops the gate. If it is running, use the approved Pod UID and socket shutdown. Skip the shutdown request if it has already completed. Exec exit 137 during shutdown can occur when the container exits while the client is still attached. Require independent proof of clean server termination for both exit 0 and exit 137. Any other exec exit status stops the gate.

```bash
storage_guard --check-storage verifier --pod "$POD" --pod-uid "$POD_UID" >"$D/pre-shutdown.json"
shutdown_rc=0
k -n wotlk exec "$POD" -c mysql -- sh -ec '
  MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqladmin --no-defaults --protocol=socket \
    --socket=/tmp/verify.sock -uroot shutdown' || shutdown_rc=$?
printf '%s\n' "$shutdown_rc" >"$D/mysqladmin-shutdown.exit"
[[ $shutdown_rc == 0 || $shutdown_rc == 137 ]]
```

For a verifier still present, wait for Succeeded and capture logs and Pod status. Capture into temporary files first and preserve existing receipts. If the verifier disappears during polling or capture, recheck absence and use the saved-evidence procedure below. Remove the Pod only after verifying termination evidence against its approved UID. Retain the PV, PVC, Longhorn volume and verifier deny-all policy.

```bash
k -n wotlk wait --for=jsonpath='{.status.phase}'=Succeeded "pod/$POD" --timeout=6m
(
  capture=$(mktemp -d "$D/shutdown.XXXXXX")
  trap 'rm -f "$capture/log" "$capture/pod.json"; rmdir "$capture"' EXIT
  k -n wotlk logs "$POD" -c mysql >"$capture/log"
  grep -q 'Shutdown complete' "$capture/log"
  k -n wotlk get "pod/$POD" -o json >"$capture/pod.json"
  ln "$capture/log" "$D/shutdown.log"
  ln "$capture/pod.json" "$D/static-pod.stopped.json"
)
jq -e --arg uid "$POD_UID" '
  select(.metadata.uid==$uid and (.metadata.deletionTimestamp|not)
    and .status.phase=="Succeeded" and
    any(.status.containerStatuses[]; .name=="mysql" and .restartCount==0
        and .state.terminated.reason=="Completed" and .state.terminated.exitCode==0))
  | {apiVersion:"v1", kind:"DeleteOptions", preconditions:(.metadata|{uid,resourceVersion})}
' "$D/static-pod.stopped.json" >"$D/pod-delete.json"
k delete --raw "/api/v1/namespaces/wotlk/pods/$POD" -f "$D/pod-delete.json" >"$D/pod-delete.receipt.json"
k -n wotlk wait --for=delete "pod/$POD" --timeout=6m
```

If the completed verifier is already absent, skip log collection and deletion. Use the saved Pod termination JSON to verify the approved UID, Succeeded/Completed, exit 0 and zero restarts. Independently verify the corresponding `Shutdown complete` message from saved logs or the original transcript. Stop if either receipt is missing. Run the following detached gate in either case while staging is still at zero and recheck production binding, Ready state and restarts.

```bash
verifier=$(k -n wotlk get "pod/$POD" --ignore-not-found -o name)
[[ -z $verifier ]]
k -n longhorn-system wait --for=jsonpath='{.status.state}'=detached "volumes.longhorn.io/$V" --timeout=6m
(set -o noclobber; storage_guard --check-storage detached >"$D/final-detached-recheck.json")
k -n wotlk get pod -o json >"$D/workloads.after.json"
```

### Post-merge runtime acceptance

Run after the reviewed activation PR merges and Flux reconciles. Use the approved `CTX`, the original private restore evidence directory `RESTORE_D`, and a fresh private vault directory `D`. Set `MERGED` to the approved merge SHA. Use the PVC UID from the original create receipt. Inspect the same Flux inventory as before activation and confirm production claim and StorageClass ownership. If Flux already applied a later revision, verify it includes the activation merge before proceeding.

```bash
source scripts/wotlk-b2-steps.sh
V=wotlk-mysql-staging-20261222
CLAIM_UID=$(jq -er --arg v "$V" 'select(.metadata.name==$v) | .metadata.uid | select(length>0)' \
  "$RESTORE_D/static-pvc.created.json")
k -n flux-system get kustomization.kustomize.toolkit.fluxcd.io wotlk-mysql-staging \
  -o json >"$D/flux-staging.json"
jq -e --arg rev "main@sha1:$MERGED" '
  .metadata.generation as $generation |
  .status.lastAppliedRevision==$rev and
  any(.status.conditions[]; .type=="Ready" and .status=="True"
      and .observedGeneration==$generation) and
  any(.status.inventory.entries[]; .id=="wotlk_wotlk-mysql-data__PersistentVolumeClaim") and
  any(.status.inventory.entries[]; .id=="_longhorn-wotlk-mysql-retain_storage.k8s.io_StorageClass")
' "$D/flux-staging.json"
```

```bash
k -n wotlk rollout status deployment/wotlk-mysql-staging --timeout=10m
verifier=$(k -n wotlk get "pod/$V-verify" --ignore-not-found -o name)
[[ -z $verifier ]]
k -n wotlk get ciliumnetworkpolicy "$V-verify-deny-all" -o json >"$D/verifier-deny-policy.json"
k -n wotlk get pods -l homelab.cooked.beer/wotlk-mysql-staging=restore -o json >"$D/staging-pods.json"
jq -e '
  (.items | length)==1 and
  (.items[0] | .status.phase=="Running" and
    any(.status.conditions[]; .type=="Ready" and .status=="True") and
    any(.status.containerStatuses[]; .name=="mysql" and .ready and .restartCount==0))
' "$D/staging-pods.json"
STAGING_POD=$(jq -er '.items[0].metadata.name' "$D/staging-pods.json")
STAGING_POD_UID=$(jq -er '.items[0].metadata.uid' "$D/staging-pods.json")
staging_guard() {
  python3 -m scripts.wotlk_mysql_benchmark --context "$CTX" --static \
    --pod "$STAGING_POD" --pod-uid "$STAGING_POD_UID" --claim "$V" --claim-uid "$CLAIM_UID" "$@"
}
staging_guard --check-storage staging >"$D/staging-accepted.json"
jq -e --arg v "$V" '.restore_handle==$v and .replica_nodes==["metal0","metal6","metal7"]' \
  "$D/staging-accepted.json"
k -n wotlk logs "$STAGING_POD" -c mysql >"$D/staging-startup.log"
```

Confirm the recorded Pod node is approved, the actual image ID is the expected amd64 image for the pinned digest, and the logs show startup from the restored files, completed InnoDB startup and port 0. Stop on restarts, unexpected initialization, corruption, forced recovery or upgrade. The runtime guard checks the approved Pod and storage identities, Service and EndpointSlice exclusion, realized Cilium denies, CSI attachment, RW replicas and headroom, socket-only server, disabled events and replication, durability and COMMIT instrumentation. Confirm root version and source UUID plus application socket authentication. Set `EXPECTED` from the previously approved private UUID receipt.

```bash
k -n wotlk exec -i "$STAGING_POD" -c mysql -- bash -s -- "$EXPECTED" \
  >"$D/staging-authentication.txt" <<'SQL_CHECK'
set -euo pipefail
test "$(cat /proc/1/comm)" = mysqld
client=(mysql --no-defaults --protocol=socket -BN)
identity=$(MYSQL_PWD="$MYSQL_ROOT_PASSWORD" "${client[@]}" -uroot \
  -e 'SELECT VERSION(), @@server_uuid, @@read_only, @@super_read_only')
[[ $identity == '8.0.46'$'\t'"$1"$'\t0\t0' ]]
[[ -n $MYSQL_USER && $MYSQL_USER != root && -n $MYSQL_PASSWORD ]]
for db in acore_auth acore_characters acore_playerbots acore_world; do
  account=$(MYSQL_PWD="$MYSQL_PASSWORD" "${client[@]}" -u"$MYSQL_USER" -D "$db" \
    -e "SELECT SUBSTRING_INDEX(CURRENT_USER(),'@',1), DATABASE()")
  [[ $account == "$MYSQL_USER"$'\t'"$db" ]]
  printf '%s authentication passed\n' "$db"
done
SQL_CHECK

production_health() {
  for app in wotlk-mariadb wotlk-authserver wotlk-worldserver; do
    k -n wotlk get pods -l "app=$app" -o json |
      jq -e '(.items | length)==1 and (.items[0] |
        (.metadata.deletionTimestamp | not) and
        any(.status.conditions[]; .type=="Ready" and .status=="True") and
        (.status.containerStatuses | length)>0 and
        all(.status.containerStatuses[]; .restartCount==0))' || return
  done
}
production_health >"$D/production-before-baseline.txt"
```

### MySQL 8.0 baseline

Run after independent runtime acceptance. Use only the guarded staging Pod and verify node CPU/memory headroom, actual replica filesystem headroom and the backup and maintenance window before each trial. The benchmark writes only disposable `wotlk_bench_*` schemas. Use the same node, replicas and settings across trials. Run each pair of `clients` (1, 8, 16) and `trial` (1, 2, 3) separately after checking headroom. Stop on guard failure, changed placement or resource pressure. Keep the reports private and record aggregate results in #2644.

```bash
clients=8
trial=1
staging_guard --check-storage staging >"$D/pre-baseline-${clients}c-run$trial.json"
cmp "$D/staging-accepted.json" "$D/pre-baseline-${clients}c-run$trial.json"
(set -o noclobber; staging_guard --clients "$clients" --transactions 2000 --warmup 200 \
  >"$D/benchmark-80-baseline-${clients}c-run$trial.json")
production_health >"$D/production-after-baseline-${clients}c-run$trial.txt"
```

If acceptance fails, stop before benchmarking. Use a reviewed GitOps scale-to-zero change and verify clean shutdown and detach before any further use of the claim. Retain the storage and deny policies.

### MySQL 8.0 O_DIRECT qualification

The fsync baseline was accepted on 23 December 2026 ACDT. All nine trials captured 150,000 measured COMMITs after 15,000 warm-up transactions, with zero redo log and buffer pool waits. Keep the owner's private `mysql80-baseline-20261223` receipts intact. O_DIRECT runtime acceptance and benchmark results are pending. [Baseline evidence](https://github.com/RovxBot/homelab-infra/issues/2644#issuecomment-7973415220)

The staging Pod template passes `--innodb-flush-method=O_DIRECT` to the pinned 8.0.46 server. The existing one-replica Recreate strategy stops the old Pod before starting its replacement. InnoDB uses direct I/O for data files and retains fsync for data and log flushes. Shared replica disks can still affect production latency during staging I/O. [MySQL 8.0 flush methods](https://dev.mysql.com/doc/refman/8.0/en/innodb-parameters.html#sysvar_innodb_flush_method)

#### Rollout and acceptance

Before the approved merge, create a fresh private `mysql80-o-direct.*` directory under the encrypted vault and set `D` to it. Source the Bash helpers from [Post-merge runtime acceptance](#post-merge-runtime-acceptance) with the approved `CTX`. Record production health and the old Pod identity. Compare it to the accepted baseline receipts and arrange to capture the old Pod's clean MySQL shutdown log during the rollout.

```bash
staging_identity() {
  k -n wotlk get pods -l homelab.cooked.beer/wotlk-mysql-staging=restore -o json |
    jq -e '
      select((.items | length)==1) | .items[0] |
      select(.metadata.deletionTimestamp==null and .spec.nodeName=="metal7" and
        any(.status.conditions[]; .type=="Ready" and .status=="True")) |
      . as $pod | .status.containerStatuses[] |
      select(.name=="mysql" and .ready and .restartCount==0 and
        (.containerID | length)>0 and (.imageID | length)>0) |
      {name: $pod.metadata.name, uid: $pod.metadata.uid, node: $pod.spec.nodeName,
       owner: $pod.metadata.ownerReferences, containerID, imageID, restartCount}
    '
}
production_health >"$D/production-before-o-direct.txt"
(set -o noclobber; staging_identity >"$D/pod-before-rollout.json")
```

After merge, run [Post-merge runtime acceptance](#post-merge-runtime-acceptance) with the reviewed merge SHA and the original restore PVC UID. Use the same O_DIRECT evidence directory and write production health to `production-after-o-direct-rollout.txt`. Require a clean old-server shutdown and one Ready replacement with a new Pod name, Pod UID and container ID. Verify metal7, the same image ID, the static claim and PV UIDs, the restored volume and healthy RW replicas on metal0, metal6 and metal7 against the baseline receipts. Require realized Cilium denies, socket-only access, disabled events and stopped replication, the expected source UUID and all four application socket authentications. Compare the base-table inventory to the accepted 528-table receipt. Check startup logs for direct-I/O errors or fallback in addition to the usual startup checks.

```bash
(set -o noclobber; staging_identity >"$D/pod-after-rollout.json")
jq -e --slurpfile old "$D/pod-before-rollout.json" \
  --arg pod "$STAGING_POD" --arg uid "$STAGING_POD_UID" '
  .name==$pod and .uid==$uid and .name!=$old[0].name and .uid!=$old[0].uid and
  .containerID!=$old[0].containerID and .imageID==$old[0].imageID
' "$D/pod-after-rollout.json"

staging_sql_config() {
  k -n wotlk exec "$STAGING_POD" -c mysql -- bash -ec '
    MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --no-defaults --protocol=socket -uroot -BN -e "
      SELECT VERSION(), @@GLOBAL.innodb_flush_method, @@GLOBAL.innodb_redo_log_capacity,
        @@GLOBAL.innodb_buffer_pool_size, @@GLOBAL.innodb_buffer_pool_instances,
        @@GLOBAL.innodb_io_capacity, @@GLOBAL.innodb_io_capacity_max,
        @@GLOBAL.innodb_log_writer_threads, @@GLOBAL.innodb_flush_log_at_trx_commit,
        @@GLOBAL.sync_binlog, @@GLOBAL.log_bin, @@GLOBAL.innodb_doublewrite;
      SHOW GLOBAL STATUS LIKE \"Innodb_redo_log_capacity_resized\";
    "
  '
}
expect_staging_sql_config() {
  diff -u <(printf '8.0.46\t%s\t104857600\t3221225472\t8\t200\t2000\t1\t1\t1\t1\tON\nInnodb_redo_log_capacity_resized\t104857600\n' "$1") "$2"
}
(set -o noclobber; staging_sql_config >"$D/sql-config-o-direct.tsv")
expect_staging_sql_config O_DIRECT "$D/sql-config-o-direct.tsv"
```

Stop on any mismatch and retain the receipts. Record independent runtime acceptance and get the owner's benchmark approval before starting trials.

#### O_DIRECT trials

Use the same nine client/trial combinations and the [baseline headroom gates](#mysql-80-baseline). Before each trial, require the accepted Pod/container identity, the guarded storage and network receipt, and the expected SQL configuration. Recheck identity, configuration and production health after each trial. The benchmark itself verifies placement and configuration consistency and applies its socket, replication, durability and instrumentation gates.

```bash
clients=8
trial=1
run="${clients}c-run$trial"
(
  set -o noclobber
  staging_identity >"$D/pre-o-direct-$run-pod.json"
  cmp "$D/pod-after-rollout.json" "$D/pre-o-direct-$run-pod.json"
  staging_guard --check-storage staging >"$D/pre-o-direct-$run-storage.json"
  cmp "$D/staging-accepted.json" "$D/pre-o-direct-$run-storage.json"
  staging_sql_config >"$D/pre-o-direct-$run-config.tsv"
  expect_staging_sql_config O_DIRECT "$D/pre-o-direct-$run-config.tsv"
  staging_guard --clients "$clients" --transactions 2000 --warmup 200 \
    >"$D/benchmark-80-o-direct-$run.json"
  staging_identity >"$D/post-o-direct-$run-pod.json"
  cmp "$D/pod-after-rollout.json" "$D/post-o-direct-$run-pod.json"
  staging_sql_config >"$D/post-o-direct-$run-config.tsv"
  expect_staging_sql_config O_DIRECT "$D/post-o-direct-$run-config.tsv"
  production_health >"$D/production-after-o-direct-$run.txt"
)
```

Validate the report's effective config and sample totals before aggregation. Compare per-concurrency TPS, mean COMMIT and mean trial p95/p99 with the linked fsync baseline. Record run spread, redo and buffer pool waits, checkpoint age, CPU/RSS and production health. Keep all raw evidence private.

#### Rollback to fsync

Stop trials and retain the variant receipts. Open a reviewed GitOps PR removing `--innodb-flush-method=O_DIRECT` from the staging Deployment and restoring the corresponding startup test expectation. Let Flux perform the same Recreate rollout on the existing static claim. Use a fresh private rollback evidence directory and repeat the rollout and acceptance checks with new Pod receipts. Save the SQL readback as `sql-config-fsync.tsv` and run `expect_staging_sql_config fsync "$D/sql-config-fsync.tsv"` before accepting rollback. If staging cannot restart safely, use the reviewed scale-to-zero path and verify shutdown and detach. The rollback restores the startup setting and retains the current staging data.

## 22 December 2026 — MySQL 8.4 staging qualification plan

This plan predates the static restore qualification. Use the post-merge procedure above for the MySQL 8.0 baseline. Any 8.4 trial requires separate review.

Owner activation and independent acceptance are pending. Diagnostics at 12:37 UTC showed production `wotlk-mariadb-0` Ready on metal4 with the 20 GiB retained claim `wotlk/wotlk-mysql-data`. The dormant Deployment was at zero replicas, but its old template referenced the same claim and ConfigMap in the same namespace. The staged GitOps change gives it a dedicated `wotlk-mysql-staging-config` and an unprovisioned claim name. The existing Flux inventory continues to own the production PVC and StorageClass. The staging Deployment remains at zero, has no Service, disables both MySQL TCP listeners and uses the existing Cilium deny-all selector. Leaving the staging namespace as `wotlk` lets it reuse the approved recovery workflow and read the restored MySQL account credentials from the existing Secret. The original 80 GiB source has been retired. [Retirement evidence](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7664684296)

### Candidate and local evidence

The Docker Official Image candidate is `mysql:8.4.13.1@sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea`. Its linux/amd64 manifest is `sha256:5f6879400661ce93f2d9080c9855cb8b3e2a65b1a509986abb21e78f44268b00`. The pinned binaries booted as 8.4.13 with update 8.4.13.1 and completed automatic data dictionary and server upgrades from a cleanly stopped 8.0.46 synthetic datadir. The synthetic table and row survived. Oracle supports the 8.0-to-8.4 path. Game schema, restored accounts and application clients still require qualification. [Official image](https://hub.docker.com/_/mysql) · [Oracle release notes](https://dev.mysql.com/doc/relnotes/mysql/8.4/en/news-8-4-13-1.html) · [Oracle upgrade paths](https://dev.mysql.com/doc/refman/8.4/en/upgrade-paths.html)

Trivy 0.77.0 scanned that amd64 manifest against the vulnerability DB updated at 07:12 UTC on 22 December. The 89 findings included 2 critical and 37 high. The two fixable critical findings were in bundled Python `certifi` (CVE-2026-144304) and Go stdlib embedded in `gosu` (CVE-2025-68121). The Oracle Linux package scan reported two low findings. Review applicability and exposure with the owner before accepting the candidate for activation. Resolve the image findings or record the owner's staging risk decision. Re-scan whichever exact digest is reviewed for each stage.

```bash
umask 077
trivy image --image-src remote --platform linux/amd64 --scanners vuln --format json \
  --output "$D/mysql-84-trivy.json" \
  docker.io/library/mysql@sha256:5f6879400661ce93f2d9080c9855cb8b3e2a65b1a509986abb21e78f44268b00
```

### Activate only after review and explicit owner approval

1. Wait for the scale-zero isolation PR to reconcile. Confirm the Deployment template refers to the dedicated ConfigMap and the unprovisioned claim, zero staging Pods are running, and old ReplicaSets that refer to the production claim have been pruned. Check production Ready and record the current production claim UID, PV claimRef UID and Longhorn CSI handle privately. Also verify the live imageID and SQL version privately if the migration plan relies on them.
2. Reuse the [disposable B2 workflow](#disposable-mysql-b2-qualification) and its [stage and binding helper](https://github.com/RovxBot/homelab-infra/blob/main/scripts/wotlk-b2-steps.sh). Use the same encrypted vault, explicit context, and unique `RUN=wotlk-b2-2498-<utc>-<nonce>` receipt format. Use `preflight_current` instead of historical `preflight` because the old source claim is absent. Select one exact, already-completed B2 backup with owner-approved provenance. Use the strict renderer when the full capture receipt exists. For the previously accepted practical path, use the reviewed restore-object steps and record missing lock, DDL or capture-era inventory evidence. Keep the Backup URL and receipts private.
3. Review dry-runs and create the isolated probe, StorageClass and PVC using the existing staged procedure. Set `restoreVolumeRecurringJob=disabled` on the temporary StorageClass and verify no inherited jobs. Record and compare the scratch claim UID, PV claimRef UID, CSI handle and Longhorn volume UID against production. Require Retain, a matching `fromBackup` URL, V1 ext4, three distinct healthy RW replicas and disk headroom above the existing 25% floor. Follow the 8.0 socket-only verifier and check the actual endpoint policy, no Service/EndpointSlice selection or listeners, completed recovery and all four schemas against the reviewed baseline for that backup. Authenticate with the restored application account. End the verifier gracefully with a recorded clean shutdown and verify detach before reusing the claim. If reattachment clears the engine's last-restored field, retain the prior engine receipt and verify the exact persistent `fromBackup` as in the accepted practical restore. [Practical restore readback](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7664513613)
4. Submit a follow-up GitOps activation PR changing only the staging Deployment to the exact verified claim `$RUN` and `replicas: 1`, using the existing 8.0 digest for the baseline. Keep the deny-all selector, socket-only command, dedicated ConfigMap and 3 GiB buffer pool. After reconciliation confirm the admitted Pod uses that PVC binding, runs on the approved node, starts from the restored files without initialization, and has active deny policy, no shared Service endpoints, no TCP listeners, disabled events and stopped replication. Validate compute headroom before each trial. Stop if placement, replicas, backup provenance or isolation differs from the reviewed inputs.
5. Before changing images, run [MySQL Shell Upgrade Checker](https://dev.mysql.com/doc/mysql-shell/8.4/en/mysql-shell-utilities-upgrade.html) from an approved Shell version that supports the target. Use the staging socket and the 8.0 staging config. Inspect schema engines, native-password account plugin use, definers and grants without exporting passwords or hashes. Fix any retired settings and require compatible root and application authentication before continuing. Run the 8.0 baseline, then use a reviewed GitOps scale-to-zero change and confirm clean shutdown. Change only the staging image to the reviewed 8.4 digest, restore one replica and recheck effective settings, schema/table parity, integrity and socket authentication. Test game login, world and account flows, and the pinned client jobs only in a separately reviewed isolated application harness. Keep production applications and recurring schedules pointed at production.
6. Allow one MySQL mount of the scratch claim at a time. After an 8.4 upgrade, returning to 8.0 requires restoring the same B2 point to a new independent claim. Never boot 8.0 over the upgraded datadir. After trials, return staging to zero and the unprovisioned placeholder via GitOps, then follow the guarded cleanup below. For the final readback in cleanup use `preflight_current` and compare the current production binding, remote backup and workload health. Preserve failed-run evidence and use explicit cleanup approval for the exact scratch objects.

### Commit benchmark and comparison

Run against the approved staging Pod only. Take the Pod UID and scratch claim UID from the approved receipts. Use the repository root and write the output to the encrypted vault. SQL runs over the socket with durable commits and readback of the settings under test. Each worker updates two rows in a small character or bot transaction and measures COMMIT through its own Performance Schema history. A report requires every expected timed COMMIT sample and distinct per-connection event IDs. The workload uses disjoint worker keys and disposable tables. Throughput includes client submission and timing-query overhead. Brief trials and low client counts can magnify that overhead. The sampler records server CPU, sampled RSS, checkpoint age, effective redo capacity and file-wait deltas. File waits include background I/O. After a failure, inventory any remaining `wotlk_bench_*` schemas privately before the guarded scratch cleanup.

```bash
umask 077
python3 -m scripts.wotlk_mysql_benchmark --context "$CTX" --pod "$POD" --pod-uid "$POD_UID" \
  --claim "$RUN" --claim-uid "$CLAIM_UID" --clients 8 --transactions 2000 --warmup 200 \
  >"$D/benchmark-84-baseline-8c-run1.json"
```

Capture the 8.0 production-equivalent settings from read-only evidence and record the 8.4 defaults separately. For each variant, use only the staging ConfigMap and get an observed clean stop before changing static settings. Allow resized redo to reach the configured capacity. Use the same MySQL node, independent claim, replica nodes and healthy state, resource limits, filesystem, dataset and CPU/memory conditions. Keep the durability settings in `zz-staging.cnf`. Capture baseline trials at 1, 8 and 16 clients, and repeat variant trials at the same concurrency and fixed warmup. Alternate the 8.4 reference with variants and run each at least three times. Tune transaction counts to keep comparable sustained trials within the client's 300-second statement-stream timeout. Record load and storage state, checkpoint age as a fraction of effective redo capacity, redo bytes per second, log and buffer wait deltas, TPS and the spread in tail latency. If load never drives checkpoint pressure, the trial cannot establish a redo capacity benefit. Hold changes that worsen tails, increase resource pressure or reduce throughput beyond observed run-to-run spread.

| 8.4 comparison | Settings to change for this trial |
| --- | --- |
| Redo capacity | `innodb_redo_log_capacity` at 104857600, 536870912 and 1073741824 bytes |
| Flush method | `innodb_flush_method` at `fsync` and `O_DIRECT`, read back the effective method |
| I/O capacity | `innodb_io_capacity=200` and `innodb_io_capacity_max=2000` versus measured 8.4 defaults |
| Buffer pool instances | Compare measured default with 1 and 2 instances, keep 3 GiB and check effective memory |
| Log writer threads | `innodb_log_writer_threads=ON` and `OFF` |

#### Local smoke results

One 22 December run per setting used the pinned image binaries on the same local tmpfs with synthetic data, 8 clients, 100 warmup and 1,000 measured transactions per client. Each run captured all 8,000 commits. There were zero redo and buffer-pool allocation waits. These short uncapped runs exercised collection and startup settings. Staging Longhorn latency and sustained checkpoint behaviour are pending.

| Setting | TPS | COMMIT avg / p95 / p99 ms | Redo/binlog file wait ms | Redo generated MiB | Peak sampled checkpoint age MiB | CPU cores | RSS MiB |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 8.0.46 defaults | 45752 | 0.032 / 0.049 / 0.078 | 24.8 | 12.0 | 14.3 | 6.58 | 678 |
| 8.4 defaults | 57267 | 0.028 / 0.044 / 0.065 | 18.3 | 11.8 | 31.9 | 6.23 | 785 |
| Redo 100 MiB | 56249 | 0.028 / 0.044 / 0.061 | 23.1 | 12.3 | 14.3 | 6.33 | 758 |
| Redo 512 MiB | 55557 | 0.029 / 0.043 / 0.063 | 37.1 | 12.3 | 14.3 | 6.39 | 748 |
| Redo 1 GiB | 54180 | 0.032 / 0.045 / 0.067 | 61.9 | 12.3 | 14.3 | 6.37 | 750 |
| fsync | 56923 | 0.028 / 0.043 / 0.063 | 24.0 | 12.3 | 14.3 | 6.33 | 748 |
| O_DIRECT | 56077 | 0.029 / 0.044 / 0.066 | 22.4 | 12.3 | 14.3 | 6.31 | 743 |
| I/O capacity 200 / 2000 | 53331 | 0.030 / 0.048 / 0.078 | 23.3 | 12.3 | 14.3 | 6.27 | 744 |
| Buffer pool 1 instance | 57063 | 0.028 / 0.043 / 0.066 | 22.2 | 12.3 | 14.2 | 6.35 | 742 |
| Buffer pool 2 instances | 52947 | 0.031 / 0.049 / 0.084 | 24.5 | 12.3 | 14.3 | 6.16 | 728 |
| Log writers OFF | 69000 | 0.015 / 0.025 / 0.033 | 21.1 | 12.3 | 14.3 | 6.47 | 731 |
| Log writers ON | 51205 | 0.031 / 0.052 / 0.091 | 25.6 | 12.1 | 14.1 | 6.34 | 745 |

Local defaults were 100 MiB redo and log writers ON in both versions. 8.0 used fsync, I/O capacity 200/2000 and eight instances. 8.4 used O_DIRECT, I/O capacity 10000/20000 and four instances. CPU visibility and filesystem support may change the observed defaults on staging. [MySQL 8.4 default changes](https://dev.mysql.com/doc/refman/8.4/en/mysql-nutshell.html)

### Worldserver and Playerbots inventory

| Area | Repository settings or supplied live observations |
| --- | --- |
| Worldserver | Pinned to metal4 for OCI connectivity. Observed 2.51 cores and 11.31 GiB. Requests 2 CPU and 4 GiB, limits 6 CPU and 16 GiB. |
| Saves and DB workers | `PlayerSaveInterval=900000` ms (15 minutes). Login, world, character and Playerbots DB pools each use one worker and one sync thread. Scheduled bootstrap, realm upsert and auction cleanup use the pinned 8.0 client. Inventory the authserver, worldserver and registration clients and their connector/auth support before migration. |
| Map and AI | `MapUpdate.Threads=5`, `MapUpdateInterval=10` ms. Playerbots enabled, random-bot autologin on, configured 2,000–3,800 random bots. `RandomBotUpdateInterval=20` seconds, `ReactDelay=100` ms, dynamic reaction delay on, `GlobalCooldown=500` ms and `PassiveDelay=10000` ms. Actual bot counts and AI timing require sampled runtime data. |
| Auction house | Shared auction house, one auction worker, seller and buyer enabled, 1-minute cycles, 500 listings per sell cycle and 25,000 neutral target. Observed 36,608 auctions, 36,601 unbid. |
| MSPT | `Metric.Enable=0`. Update-time recording uses a 300,000 ms interval and 100 ms minimum. Upstream `.server info` exposes mean update time, subject to confirmation on the deployed Worldserver build. Collect it alongside slow-update logs, bot/player counts, CPU throttling, memory and DB tails. Gatus checks availability. |

The reported production baseline was roughly 2 GiB across 528 tables, 87 million queries over 10 days, 18 peak connections, a 3 GiB buffer pool with 99.996% hit rate and 26.7% free, and no wait-for-free or redo waits. Character COMMIT was 20.263/91.201/239.883 ms and Playerbots COMMIT 21.207/104.713/229.087 ms (mean/p95/p99). Logs contributed about 73% of accumulated file-wait time. Production MySQL is remote from its three replicas on metal0/metal6/metal7. Preserve the 3 GiB pool and compare commit tails under equivalent placement and workload.

For later application experiments, correlate periodic saves and auction scans with commit and MSPT spikes. Evaluate staggering saves or coalescing redundant writes within the existing persistence window. Measure DB worker queue delay before adjusting concurrency, and correlate per-map CPU and AI update time with slow ticks before revisiting thread counts or scheduling. Verify player and bot functionality, population and save guarantees in any future change.

### Auction query isolation

The observed digest examined around 367 million rows across 14,259 executions (about 25,700 rows per execution). The [module query](https://github.com/NathanHandley/mod-ah-bot-plus/blob/f685832994c825f90aa5a3dc0e1620aa568e875b/src/AuctionHouseBot.cpp#L1659) projects `id` and uses the same bot GUID list for both `NOT IN` filters. Confirm the query and list from the deployed build privately. With 36,601 of 36,608 rows unbid, `lastbid=0` alone has negligible selectivity. The covering index may still save data-page reads or get useful itemowner ranges. Its maintenance adds storage and write cost.

On the validated scratch server, save the actual exclusions as a private JSON array of integer GUIDs. Run the comparison outside the commit trials. It copies only the auction table into a new disposable schema, compares table-scan and index plans and validates the exact result IDs internally. The index remains invisible by default during the comparison and the cloned table is dropped after success. Use representative list sizes, compare actual examined rows and repeated timings, and measure insert/update/delete cost in separate cloned-table trials before recommending the index.

```bash
python3 -m scripts.wotlk_mysql_benchmark --context "$CTX" --pod "$POD" --pod-uid "$POD_UID" \
  --claim "$RUN" --claim-uid "$CLAIM_UID" --auction-exclusions "$D/auction-bot-guids.json" \
  >"$D/auction-private.json"
```

Synthetic 8.4 test on 36,608 rows with the supplied no-bid skew and 30 synthetic bot GUIDs returned the same 25,620 IDs. The table scan visited 36,608 rows and the chosen covering range scan visited 25,620. Median EXPLAIN ANALYZE time over five trials was 4.50 ms before the index, 4.52 ms with it invisible, 3.32 ms with it eligible and 3.44 ms forced. Actual distribution, row width, cache state and index maintenance cost may change the outcome. Keep the actual GUID list and raw plans private.

## 13 December 2026 — practical recovery accepted, original retirement approved

The [practical B2 recovery exercise and cleanup](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7664513613) restored the exact completed full backup to an independent 20 GiB volume, verified MySQL 8.0.46, matching server identity, all 528 restored base tables (28/144/30/326), application authentication and three healthy RW replicas on distinct nodes. The temporary restore was removed and the completed B2 backup preserved. The original capture lock receipt and continuous DDL coverage were unavailable; this proves practical recoverability, not formal application-consistent capture or capture-era inventory equivalence.

The [owner approved permanent original-volume retirement](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7664521971). Remove the old PVC and old PV retention-only declarations from both Kustomize roots, leaving the existing live prune-disabled annotations and Retain policy intact. Reconcile both Flux roots and verify the old objects still exist, the old volume is detached/unreferenced, replacement healthy, and B2 intact. Only then perform guarded deletion of the exact old PVC, released PV, and detached Longhorn volume using UID/resourceVersion preconditions. Do not remove remote backups, backup volumes, targets, or schedules. Measure actual reclaimed disk capacity afterward. No blind rollback to the old database after production writes.

The following cutover and receipt-based restore procedure is historical for this migration. Its scripts assume both original and replacement claims exist; after retirement do not run them unchanged for future restores. This document does not claim retirement has been executed.

## MySQL cutover and application restoration accepted

Independent recovery acceptance on 12 December 2026 at 20:41 ACDT verified 527 tables across four databases and three healthy read-write replicas on each Longhorn volume. [Recovery acceptance evidence](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7649732380)

[Phase 1](https://github.com/RovxBot/homelab-infra/pull/2509) was [accepted on 12 December 2026](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7650158229). Staging MySQL shut down cleanly in 1.71 seconds and the replacement volume detached. Production remained ready on the original volume with three read-write replicas.

[Phase 2 PR #2510](https://github.com/RovxBot/homelab-infra/pull/2510) reconciled production MySQL onto `wotlk-mysql-data` with subPath `mysql` at `/var/lib/mysql`. Verification confirmed the replacement server identity, all 527 tables, authentication and grants, three healthy read-write replacement replicas, and enforcement of the production database network policy. The original volume is detached and retained. Both PVs remain Bound with Retain. The original production MySQL graceful shutdown log remains outstanding. [Phase 2 acceptance evidence](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7652145058)

[Phase 3](https://github.com/RovxBot/homelab-infra/pull/2512) restored the applications after the owner acknowledged the shutdown evidence gap. [Runtime checks](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7662382737) and [owner acceptance](https://github.com/RovxBot/homelab-infra/issues/2498#issuecomment-7662453943) are recorded. Writes have resumed. Retain the original volume. Switching back would require reconciliation. That phase left the six WotLK and two Longhorn schedules suspended. The current WotLK schedule and acceptance steps are tracked in [Scheduled worldserver restart](https://github.com/RovxBot/homelab-infra/blob/main/WOTLK.md#scheduled-worldserver-restart).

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

The socket verification script chooses the first base table in each restored schema, reads it under the application account and suppresses all row output. Require one native OK per base table and an exact match between the list of checked tables and the independently verified baseline. Report the per-schema counts from `$D/counts` after the match succeeds.


Run only after all endpoint, engine and recovery gates pass.

```bash
[[ $(k -n wotlk get pod "$RUN" -o jsonpath='{.metadata.uid}') == "$(jq -er .metadata.uid "$D/verifier.created")" ]]
{ printf 'set -- %q\n' "$EXPECTED"; cat scripts/wotlk_mysql_verify_restore.sh; } |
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
