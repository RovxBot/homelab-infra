# Longhorn local snapshot lifecycle

**Proposed** for [#2499](https://github.com/RovxBot/homelab-infra/issues/2499) · Intended Wiki destination [Longhorn Maintenance](https://github.com/RovxBot/homelab-infra/wiki/Longhorn-Maintenance)

## Permanent policy

Every Longhorn application volume has three healthy replicas on distinct nodes and Backblaze B2 recovery coverage. Snapshots are temporary working points for backup and rebuild, not indefinite local archives. Use Longhorn native controllers instead of another custom scheduled deletion worker.

- `replica-soft-anti-affinity=false`: hard node separation for inherited policies.
- `auto-cleanup-snapshot-after-on-demand-backup-completed=true`: the v1.13 controller requests removal of the source Snapshot CR when a non-recurring backup transitions to Completed. Native SystemBackup volume captures use this path. Existing already-completed backups are not retroactively cleaned by the transition hook. A deliberately backed-up manual snapshot is subject to this setting too.
- `auto-cleanup-recurring-job-backup-snapshot=true`: native recurring volume backups retain their latest source as needed.
- `auto-cleanup-system-generated-snapshot=true`: native rebuild snapshot cleanup.

A deleted Snapshot CR is not evidence that all physical blocks are reclaimed; native coalescing and pruning can take time. Keep the 25% disk floor, 100% overprovisioning, three replicas, and rebuild concurrency one. Do not alter remote retention or enable the suspended backup or retention schedules in this change.

## Existing legacy history

Use existing completed recovery points; do not initiate another fleet backup solely for cleanup. Inventory each volume's current claim, exact latest Completed 100% default B2 backup, current replica health, physical disk headroom, snapshots and CSI references. Treat protected/manual/CSI points separately; do not use a blanket count-based snapshot-delete job. Older unneeded backup snapshots may be removed serially by native Snapshot CR deletion after reviewing the exact names/UIDs and confirming no active backup, restore, rebuild or migration references them. Stop on failure and verify physical convergence and healthy replicas before moving to another volume. Preserve all remote backup history. The owner accepted existing recovery coverage for this bounded legacy cleanup; do not represent it as a newly qualified system archive. If a volume lacks a verified recovery point, skip it.

The earlier [two-point maintenance procedure](https://github.com/RovxBot/homelab-infra/blob/a5876d147127cf82eb044e6dc610b90a72700d81/docs/runbooks/longhorn-snapshot-retention.md) is historical. Its helper expects the latest backup source to remain local and creates another maintenance snapshot; do not run it unchanged under the new native policy.

## Acceptance and cleanup

Confirm Flux applies the four settings and current volume protection remains healthy. After the separately reviewed capture-resumption change, keep remote retention suspended; the weekly capture uses a 15-minute starting deadline to avoid stale catch-up runs. Observe the next normal backup completion and native source Snapshot removal; no duplicate cluster-wide capture or separate test cluster required. Record actual results and exceptions in #2499. Remove temporary resources and one-off artifacts after the operation; retain maintained tests, concise recovery evidence and the current runbook.

References: [Longhorn v1.13 settings](https://longhorn.io/docs/1.13.0/references/settings/), [backup-controller completion hook](https://github.com/longhorn/longhorn-manager/blob/v1.13.0/controller/backup_controller.go#L1247-L1267), [SystemBackup volume capture](https://github.com/longhorn/longhorn-manager/blob/v1.13.0/controller/system_backup_controller.go#L983-L1040).
