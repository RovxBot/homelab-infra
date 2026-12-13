# Longhorn local snapshot lifecycle

**Draft** for [#2499](https://github.com/RovxBot/homelab-infra/issues/2499) · Intended Wiki destination [Longhorn Maintenance](https://github.com/RovxBot/homelab-infra/wiki/Longhorn-Maintenance)

The proposed automation is suspended and has no live qualification. The historical
two-point procedure below remains separate. Do not run it to prepare the canary.
No part of this proposal authorizes retirement, scheduler activation or B2 changes.

## Proposed policy and scope

The chart default and the Gitea, Zabbix and WotLK retain classes request three
replicas. The default and Gitea inherit hard node separation. Gitea also inherits
the default backup target. Keep existing immutable classes intact. Check rendered
Longhorn classes and direct Volume manifests in Repo Checks and audit effective
Volume settings at runtime. Require three distinct nodes, no degraded creation,
25% free space, 100% overprovisioning and one rebuild per node. Report and
correct drift separately through review. Non-Longhorn storage needs independent
recovery evidence.

The existing weekly SystemBackup uses [the native always policy](https://github.com/longhorn/longhorn-manager/blob/v1.13.0/controller/system_backup_controller.go#L755-L792).
It enumerates volumes without app labels, except standby and linked clones.
The worker inventories every volume. A volume with no claim information or a
verified WotLK binding emits `excluded`. Global recovery, health and policy
checks still apply. Partial, stale, missing or released bindings block the run.
For a reported binding use named GETs on the Bound PVC and PV. Require matching
namespace, claim name and UID, PV name, Longhorn CSI driver and handle. Pin both
object UIDs and the Longhorn Volume UID through replanning and convergence.
The summary separates planned, excluded and blocked volumes. An exclusion
does not demonstrate cleanup coverage. [#2498](https://github.com/RovxBot/homelab-infra/issues/2498)
completed with a verified B2 recovery and [#2522](https://github.com/RovxBot/homelab-infra/pull/2522)
retired the original database claim. The WotLK exclusion stays in effect until
a separate reviewed change removes it.

For a normal chain retain the newest verified weekly source directly under the
head. Keep every manual, maintenance, labelled, annotated or unpaired point too.
No new maintenance snapshot is necessary for this path. Only earlier native
system-backup pairs with matching snapshot name, owner and Completed remote
evidence qualify. For each pair, the ready Snapshot CR's `status.creationTime`
must match `created` on the named engine snapshot exactly, including fractional
seconds. On the completed Longhorn v1.13 backup, `status.snapshotCreatedAt`
records backup initialization and `status.backupCreatedAt` records completion
as established in [#2521](https://github.com/RovxBot/homelab-infra/pull/2521).
Require capture ≤ initialization ≤ completion. The retained source must be
the head's parent and its actual capture must fall within 24 hours and at or
after creation of the Ready weekly archive. The global freshness and health
gates still apply. CSI references, pending removal, hidden physical layers or
ambiguous identities block work. Extra protected history can exceed the
one-source target. Investigate growth without relaxing provenance checks.

Longhorn v1.13 [recurring snapshot-delete and cleanup](https://longhorn.io/docs/1.13.0/snapshots-and-backups/scheduling-backups-and-snapshots/)
cannot jointly enforce recovery identity, references and capacity. Count limits
can halt capture. Rebuild cleanup handles system layers and recurring-job cleanup
handles its own backup snapshots. Leave those [native settings](https://github.com/longhorn/longhorn-manager/blob/v1.13.0/types/setting.go#L1231-L1251)
alone. Require trim deletion, on-demand backup cleanup and backup-deletion
cleanup off. Native purge must be enabled. Use the [Snapshot controller](https://github.com/longhorn/longhorn-manager/blob/v1.13.0/controller/snapshot_controller.go#L477-L500)
for one preconditioned CR deletion at a time. Never edit replica files.

## Required order and exclusion

The suspended Sunday times (04:15 capture, 05:00 remote retention and 23:00
local cleanup, UTC) are incompatible with unattended operation. Enabling them
together can erase the older Backup CR before local planning. Keep all three
suspended. The local worker requires both other CronJobs suspended and inactive
at inventory and before deletion. It rechecks the older Backup UID and resource
version. This guard cannot exclude manually launched Jobs or external writers.

For an approved isolated trial enforce a single maintenance window with no
other writers. Before unattended activation implement the following shared
exclusion across capture, cleanup, retention and maintenance in separate review.

1. Acquire one exclusive window for the cycle. Complete capture, verify the
   Ready weekly archive and record each exact Completed recovery point.
2. While its predecessor Backup CR still exists, run local cleanup. Require
   physical convergence, unchanged retained identities and a successful
   coverage report for that archive UID. Record all exclusions, holds and
   unpaired history. Block remote retirement for any unresolved predecessor.
3. Only a separately approved remote worker may consume that exact successful
   cycle record under the same exclusion. Revalidate the archive, retained
   backup UIDs and absence of outstanding local work. Reject missing, failed,
   stale or replayed records. Release exclusion only after verification.
   Preserve evidence and halt on interruption. No remote operation is part
   of this change.

## Legacy chains

Inventory unmatched and manual points separately. For each proposed exception
submit a review naming one volume UID and one snapshot UID and resource version,
its reason, ownership, physical parent and children, CSI checks and all retained
UIDs. Require owner release of holds, a completed exact B2 point with verified
restore, healthy replicas, headroom and exclusive maintenance. After explicit
approval use a separately reviewed single-object procedure with UID and version
preconditions. Verify physical convergence, retained data and replica health
before considering another proposal. Never feed this inventory to the weekly
worker or run a bulk historical plan. Lost provenance cannot be reconstructed
from a name.

## Read-only inventory and disposable canary

The suspended production worker requires a real, fresh weekly cycle to plan
production cleanup. An independent reviewer can use existing recovery points
for read-only inventory once the worker is available for review. Run with a
read-only identity and omit `--apply`. A stale archive or incomplete cycle
can still yield monitor output, but planning must stop at the write gates.
Record the actual capture, initialization and completion separately for
any inspected Snapshot/Engine/Backup pair. Keep #2498 recovery points intact.

```sh
python3 scripts/longhorn-local-cleanup.py --volume "$REVIEWED_HANDLE"
```

The proposed canary qualifies native single-Snapshot purge on Longhorn v1.13.
Use an isolated qualification cluster with no production workloads or credentials,
three distinct storage nodes, and a separate backup target and credentials scoped
to a disposable B2 bucket or prefix. Keep capture, local cleanup and remote
retention suspended. Production-worker planning, write gating and Lease behavior
are covered by the simulated worker tests. End-to-end production qualification
requires a later, naturally scheduled and separately approved real weekly cycle.

1. After approval for the isolated trial, provision a disposable, unlabelled
   V1 PVC and write known checksummed data. Record the context, PVC/PV UIDs,
   Longhorn volume handle and UID, engine, replica nodes and initial disk free
   bytes. Verify three healthy active copies on distinct nodes, idle controllers
   and a quiet maintenance window. Require the production floor of 25% physical
   free space plus 110% of logical volume size on each replica disk.
2. Create two distinct manual Longhorn snapshots of only that canary volume
   and request a native on-demand volume backup of each, changing and
   checksumming the data between points. Create a separate local hold snapshot
   between the two backed-up points. Use ordinary canary names and leave all
   weekly metadata untouched. Require both exact backups in the isolated
   target to be Completed at 100% without errors. Record their UIDs, URLs,
   snapshot identities and ordered timestamps. Restore the exact retained
   backup to a separate isolated PVC and compare its checksum. Leave both
   remote backups available through the exercise.
3. Use an isolated trial identity with read access and Kubernetes Snapshot
   `delete` limited by RBAC `resourceNames` to the single old canary Snapshot
   CR in `longhorn-system`. Give it no delete-collection, backup, SystemBackup,
   PVC or volume mutation rights and no production access. Verify the permission
   boundary before use. For the target and retain set, check the Snapshot CRs
   against the named engine layers, including exact capture identity. Verify
   the latest point is the head's parent, both the old Snapshot and Backup
   have no CSI references, and no unexpected or already removed layers exist.
   Record the old Snapshot UID and resource version after these checks.
4. Under the single-writer window, submit a server-side dry run with the
   recorded preconditions. After specific approval for that target, recheck
   the evidence and submit the same request without `dryRun` in the body. Run the
   command only with the isolated, resource-scoped trial credentials. The
   controller performs physical purge after the real deletion request.

   ```sh
   : "${ISOLATED_CONTEXT:?}" "${OLD_CANARY_SNAPSHOT:?}" "${OLD_UID:?}" "${OLD_RESOURCE_VERSION:?}"
   snapshot_api="/apis/longhorn.io/v1beta2/namespaces/longhorn-system/snapshots"
   jq -n --arg uid "$OLD_UID" --arg rv "$OLD_RESOURCE_VERSION" \
     '{apiVersion:"v1",kind:"DeleteOptions",dryRun:["All"],preconditions:{uid:$uid,resourceVersion:$rv}}' |
     kubectl --context "$ISOLATED_CONTEXT" delete --raw "${snapshot_api}/${OLD_CANARY_SNAPSHOT}" -f -
   ```

5. Require the old CR and physical layer to disappear, purge to be idle
   and error-free, and the head parent, hold snapshot, retained UIDs and
   both remote backup identities to stay intact. Verify three healthy
   replicas, disk headroom and unchanged data checksums. Repeat with a
   distinct disposable PVC initially detached, with three healthy retained
   copies and a complete engine tree. Require native attachment to settle
   back to detached. A missing stopped-engine tree or uncertain result blocks
   acceptance. Stop on any failure and follow the recovery checks below.

## Production qualification after the canary

Require independent review of the canary, isolated restore, alert delivery and
storage and N−1 headroom before considering activation. Respect
[#2432](https://github.com/RovxBot/homelab-infra/issues/2432) and
[#2341](https://github.com/RovxBot/homelab-infra/issues/2341).
In a separately approved qualification window after a real weekly cycle,
review the rendered Job for the exact approved handle, with `--volume` and
without `--apply` first. Verify Kyverno admission, DNS and translated API
identities, and denials for backup mutation, secret access, exec and volume
writes. Require proven coverage and the competing-worker Lease check before
serial existing-volume trials. Repeating a successful trial must plan zero
deletions. Review unattended operation and shared exclusion separately from
the serial trials. Record dated evidence, reviewed Git SHA, data verification,
disk minima, retained counts, backup continuity and exceptions in #2499.

## Monitoring and recovery

A missing or incomplete capture blocks cleanup. Inspect Job failures and JSON events for coverage,
backup age, disk margins, protected counts and verified purges. Alert on failed
or missing runs, incomplete coverage, stale recovery points, rising chains and
disk pressure through existing monitoring before activation. Log output alone
does not establish notification delivery. Activation requires a tested alert
integration, disposable attached and detached trials and proof that a held
Lease survives repeated Flux reconciles and prevents a competing cleanup.
The current Lease covers local workers only. These gates remain open. Export evidence before Job expiry.

For a failed or interrupted run, keep the schedule suspended through Git.
Do not force a second purge. A named Lease serializes deletes across Jobs and
remains held on uncertain results. Confirm no worker is alive, check the exact
target, controller events, physical tree, purge status, original attachment
state, replica health, disk margins and unchanged backup and retained UIDs.
Escalate unresolved purges for separate recovery review. Only after independent
verification and approval, release the recorded holder with a resourceVersion
and holder-checked update through the reviewed recovery process. Replan from
current state in dry-run mode. Never replay an old deletion list. Suspending
the Job cannot cancel native purge or recover a deleted snapshot. Recovery
requires a verified backup on a separate volume.

## Historical manual two-point procedure

Local snapshots provide quick rollback. Completed volume backups store their
data independently in B2, so retaining months of local history is unnecessary.
Radarr and Sonarr each had 34 local points from December 2025 onward, with
snapshot chains consuming roughly 28 GiB and 27 GiB per replica. This contributes
to disk pressure and lengthens maintenance.

The historical manual policy retains two recent snapshots per volume. Older local historical
versions are intentionally retired, including points without a retained B2
backup. Do not archive those older versions. This procedure only retires local
points; remote latest-only retention follows [the B2 policy](longhorn-b2-lifecycle.md).
This historical procedure requires a separate review and explicit approval.
Future cleanup requires the same backup, replica-health and CSI-reference gates.

For the initial cleanup:

1. Verify fresh Completed backups for every current volume and the one-time
   SystemBackup Ready, following [the backup runbook](longhorn-volume-backups.md).
   The isolated Gatus backup restore passed SQLite integrity checking.
2. Complete engine upgrades to the running manager's default engine first.
   Every attached volume must have at least three healthy RW replicas on
   distinct nodes, with no rebuild, restore or migration in progress. Each
   replica disk must have temporary space for native snapshot coalescing.
   The helper initially allows one additional volume plus 10%. On constrained
   replicas it reads allocated blocks with `stat`, then bounds the extra space
   needed to fill each removed parent before Longhorn replaces its child.
   It retains the 10% margin and does not edit any replica file.
3. Process exactly one volume at a time after this PR is merged. For example:

   ```sh
   volume=pvc-49027cc6-2e4d-474b-99d5-be64f0d48c3b
   python3 scripts/longhorn-prune-snapshots.py "$volume" \
     --snapshot-name "post-upgrade-20261001-$volume"
   python3 scripts/longhorn-prune-snapshots.py "$volume" \
     --snapshot-name "post-upgrade-20261001-$volume" \
     --apply --retire-older-history
   ```

4. The helper takes a new maintenance snapshot and retains it alongside the
   latest completed backup snapshot. It refuses to delete a selected point
   referenced by CSI VolumeSnapshotContent and waits for native compaction to
   finish, checking volume health throughout. The backup's snapshot capture time
   must be within 24 hours; an old snapshot backed up today is insufficient.
   Long chains can require multiple native purge passes. The helper allows
   up to three hours on the selected volume and requires its physical snapshot
   tree to contain only the two retained points and the current volume head.
   A resumed run cannot treat already-retired CRs as proof of physical cleanup.
   On an initially detached volume, the helper waits through native snapshot
   attachment transitions while checking its three retained healthy copies and
   keeping every other volume's checks strict. It retires already-marked parent
   CRs through the native controller and waits for the volume to detach again
   with the same physical three-layer tree. It never manually attaches, forcibly
   detaches, or accepts a transition as successful compaction.
5. Verify the two retained points are ready, the selected older points are gone,
   and healthy replicas and B2 recovery points remain. Stop on any error before
   processing another volume. Snapshot retirement cannot be undone unless a
   corresponding remote backup exists; never manually remove replica files.
6. Reassess disk space. If metal5 now exceeds the 25% free-space minimum with
   margin, no replica evacuation is needed. If pressure remains, use a separate
   reviewed native disk evacuation that builds replacements before removing
   source copies.

Previously, operators used this reviewed procedure to
keep local history bounded. Do not add an unattended global `snapshot-delete`
job: it affects all snapshot kinds beyond its count, including manual and CSI
snapshots, without this helper's safety gates. Maintenance that needs more than
two local points must adjust the retention policy through review first. This
procedure does not create data backups or change remote backup retention.

References: [snapshot retention](https://longhorn.io/docs/1.13.0/snapshots-and-backups/scheduling-backups-and-snapshots/),
[space management](https://longhorn.io/kb/space-consumption-guideline/), and
[native snapshot deletion](https://longhorn.io/docs/1.13.0/snapshots-and-backups/setup-a-snapshot/).
The V1 allocation calculation follows [the 1.11.1 native purge implementation](https://github.com/longhorn/longhorn-engine/blob/v1.11.1/pkg/sync/rpc/server.go).
