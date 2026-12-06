# Disposable Longhorn policy qualification

This fixture is for a separately approved disposable cluster. Use an explicit lab kubeconfig and context for every command. Match the production Talos version, Kubernetes 1.34.1, all three control-plane API origins, Cilium 1.19.6 with Geneve, legacy host routing and kube-proxy, and Longhorn 1.13.0 V1. Install the pinned snapshot controller and CSI CRDs. Use at least four eligible lab storage nodes so a replacement replica can land on a node distinct from the three initial placements.

## Preflight

- Confirm the Kubernetes API CA fingerprint and cluster identity with the reviewer. Verify authenticated literal-IP Kubernetes and Talos access, including the independent remote administrative route. Capture the exact last-known-good rendered policies and their owning resources offline. Agree on the stop deadline, I/O recovery limit and a recovery owner.
- Tag only eligible **lab** Longhorn nodes and disks `storage-qualification`. Label two lab clients with `homelab.cooked.beer/storage-qualification-node=a` and `b`. Use fresh disks and verify no production PV, credentials, repository, network or backup target is reachable from the fixture.
- Create the lab-only `storage-qualification` BackupTarget with an independently scoped B2 bucket or prefix and a dedicated test key. Confirm the resulting volumes select it. Use separate write/read keys where practicable, store secrets out of band and verify target scope before any backup, retention or restore operation. Keep restored data and native backup content until review.
- Record policy inventories, endpoint identities and direct management reads. Use a baseline with matching Longhorn settings and a policy-free storage fixture, then a separately rendered test overlay that changes one direction and endpoint group at a time. Verify active endpoint policy and verdict collection. A non-isolating candidate render is a connectivity hypothesis. Include any other policies selecting the same endpoints when evaluating the effective rules.

## Prepare clients and byte comparison

Render this directory with Kustomize and review the Namespace, StorageClass and claims. Apply only to the confirmed lab. Use the client template to place the Pods individually. Pass distinct, DNS-safe names and the intended fixture node/claim to each render. For example:

```bash
sed -e 's/FIXTURE_CLIENT/rwo-a/g' -e 's/FIXTURE_NODE/a/g' \
    -e 's/FIXTURE_CLAIM/qualification-rwo/g' client.yaml
```

Review the rendered Pod before submitting it. Use the same template for RWX clients on nodes A and B, and for each new restore claim. Verify access to the mounted directory as UID 1000 and the intended filesystem or NFS mount source before writing. Keep the reference bytes on the independent workstation. For the example below, `lab_kubectl` is a local shell function bound to the verified lab kubeconfig and context, `client` is the selected fixture Pod name and `checkpoint` is a unique run and operation label.

```bash
set -euo pipefail
python3 payload.py "$checkpoint" > "$checkpoint.expected"
lab_kubectl -n storage-qualification exec -i "$client" -- \
  sh -c 'set -e; cat > /data/checkpoint.bin; sync' < "$checkpoint.expected"
lab_kubectl -n storage-qualification exec "$client" -- cat /data/checkpoint.bin \
  > "$checkpoint.actual"
cmp "$checkpoint.expected" "$checkpoint.actual"
sha256sum "$checkpoint.expected" "$checkpoint.actual"
```

Repeat the read and comparison from other clients and restore claims without writing there first. Preserve separate references for pre-snapshot and newer bytes, and compare both streams and lengths. Use separate per-client files for concurrent RWX writers, close and sync the writers at a snapshot checkpoint, and keep an advisory lock test active during export failover.

## Test sequence and evidence

| Test | Action and pass condition |
| --- | --- |
| Attach and cold start | Provision both claims, start the CSI and manager components from the reviewed baseline and mount on A. Record PV handle, attachment tickets, node, engine, replica modes and actual mount paths. Require all three healthy replicas on distinct nodes and exact readback. Demonstrate authenticated local and remote API access, admission writes to disposable Longhorn resources through each API server and normal denied admission. |
| RWO move | Quiesce the writer and remove only the lab client on A. Wait for unpublish/unmount and detachment, then mount the same claim on B. Observe the new attachment, no stale ownership or dual writer, and exact data. Repeat with a non-replica client node when possible. |
| RWX move and export failover | Mount concurrently on different nodes. Cross-read both writers' files and verify locking. Recreate one lab client on a different node. Interrupt only the fixture share-manager and observe a replacement export on a different node, recovery-backend DNS and lock reclaim. Clients must resume I/O and byte comparisons within the agreed limit. Verify the node-originated TCP 2049 path for local and remote client placement. Then stop both mounts and confirm cleanup/detachment. |
| Rebuild | With a fresh verified lab backup and adequate spare capacity, remove one fixture replica through the native lab administrative path. Observe degraded status, a replacement on the spare node, progress on the newly allocated data and sync paths, and three healthy read/write replicas on distinct nodes. Continue bounded I/O and compare exact content afterward. Repeat for RWO and RWX, one volume at a time. |
| Expansion | Increase each disposable PVC to 2 GiB while one intended client is mounted. Verify PVC/PV capacity, controller and node resize, expanded filesystem (or export) and a fresh write plus pre-expansion byte comparison. If the pinned RWX path requires a remount, record that behavior and qualify the remount. |
| CSI snapshot and clone | Quiesce writers and sync checkpoint S. Create a lab-only VolumeSnapshotClass for `driver.longhorn.io` with `type: snap` and `deletionPolicy: Retain`. Create one VolumeSnapshot per source PVC and require readyToUse and a matching Longhorn snapshot handle. Write checkpoint T to the source. Provision new claims from the VolumeSnapshots with the same access modes and adequate size. Each restore must expose S while the original still exposes T. |
| B2 backup and restore | Back up a named, verified fixture snapshot for each access mode. Require a completed native backup, recorded snapshot timestamp and visible remote recovery point. Restore from the exact recorded backup into a new Longhorn volume and new PV/PVC using the pinned restore procedure. Qualify credentials, independent remote listing and HTTPS data transfer on the actual manager/instance-manager nodes. Mount with the original access mode and compare against the saved checkpoint. Include a clean recovery lab using the dedicated test repository, with no access to the source volumes. |
| Failed connectivity | In the lab, record known-open controls and their endpoint identities before isolating a manager/API or webhook leg, an instance-manager peer leg, RWX recovery or mount, and B2 egress in separate runs. Use an endpoint-specific fault with a working direct management route. Require a matching verdict and expected operation failure or bounded retry. Unrelated controls must remain healthy. For node-origin paths that bypass workload enforcement, use a reviewed lab node/network fault and capture both endpoints. |
| Interrupted recovery | Interrupt a fixture rebuild and a B2 restore after measured progress, one at a time. Preserve source and recovery versions. Record partial state and verify readback before retrying. Confirm the partial restore is never accepted for use, then resume or create a new restore per the native procedure. Require three healthy replicas, a successful fresh restore and exact bytes. |
| Restore the policy boundary | Restore the exact lab last-known-good overlay and remove only the known fault or test policy identities. Read back API state, Cilium policy revision and endpoint verdicts from an independent connection. Confirm admission, DNS, off-site backup, mount, I/O, lock and byte checks recover within the deadline. Rehearse the previously reviewed interruption, Flux, DNS and fail-closed webhook scenario separately. |

Capture ACDT timestamps, source and destination node/endpoint/Service identities and translated ports, policy revision, verdict, actual operation result, volume/backup IDs, elapsed time and file digests. A timeout, unexplained path, unavailable direct recovery route, inconsistent bytes, an unplanned attachment or an unexpected loss of replicas fails the trial. Stop fault injection, restore the offline policy boundary and escalate to the recovery owner. Clean up only inventoried fixture identities after review, using native storage cleanup and separate approval for retained backup evidence.
