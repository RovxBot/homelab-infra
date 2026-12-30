# Platform upgrade for Flux Brotli remediation

- Intended Wiki destination [Flux GitOps](https://github.com/RovxBot/homelab-infra/wiki/Flux-GitOps#controller-maintenance), with links from [Talos Linux](https://github.com/RovxBot/homelab-infra/wiki/Talos-Linux).
- Tracking [#2636](https://github.com/RovxBot/homelab-infra/issues/2636) and platform maintenance [#2639](https://github.com/RovxBot/homelab-infra/issues/2639). Cilium compatibility is tracked in [#2344](https://github.com/RovxBot/homelab-infra/issues/2344), with the [Cilium Wiki page](https://github.com/RovxBot/homelab-infra/wiki/Cilium) as its intended publication destination.
- Status **draft**. Planning approved. Each production stage requires separate owner approval.

## Versions and upstream support

Baseline observed on 20 December 2026 at approximately 06:01 UTC through Homelab MCP Diagnostics and compared with main at `a6ee47f1`.

| Component | Observed | Proposed | Upstream evidence |
| --- | --- | --- | --- |
| Talos | 1.12.8 on metal0, metal2, metal3, metal5, metal6 and metal7. 1.13.3 on metal4 and metal8. | 1.14.8 while 1.14 is community supported. Six nodes first take 1.12.12, then all eight take 1.13.14, then 1.14.8. Recheck GA and support before approval. | Both installed minors list Kubernetes 1.35. The OS upgrade restores community support. 1.12 and 1.13 have passed their community support dates. 1.14 also supports the current Kubernetes 1.34 during the transition. [1.12 matrix](https://docs.siderolabs.com/talos/v1.12/getting-started/support-matrix), [1.14 matrix](https://docs.siderolabs.com/talos/v1.14/getting-started/support-matrix), [adjacent upgrades and 1.14.8 requirements](https://docs.siderolabs.com/talos/v1.14/configure-your-talos-cluster/lifecycle-management/upgrading-talos), [1.12.12](https://github.com/siderolabs/talos/releases/tag/v1.12.12), [1.13.14](https://github.com/siderolabs/talos/releases/tag/v1.13.14), [1.14.8](https://github.com/siderolabs/talos/releases/tag/v1.14.8) |
| Kubernetes | 1.34.1 on three API servers, all eight kubelets and kube-proxy. Containerd 2.2.4 on all nodes. CoreDNS 1.12.4. | 1.34.13 as the final source-minor patch, then 1.35.12. | 1.34 reached EOL 27 October. 1.35.12 was the latest listed patch on 20 December. Maintenance begins 28 December and EOL is 28 February 2027. Use a single minor hop and recheck the patch and support window before execution. [1.34](https://kubernetes.io/releases/1.34/), [1.35](https://kubernetes.io/releases/1.35/), [skew and order](https://kubernetes.io/releases/version-skew-policy/), [Talos procedure](https://docs.siderolabs.com/kubernetes-guides/advanced-guides/upgrading-kubernetes) |
| Flux | 2.9.0 bundle. Source, Kustomize and Notification 1.9.1, Helm 1.6.1. | 2.10.2 bundle. Source and Kustomize 1.10.3, Notification 1.10.2, Helm 1.7.3. | The release line declares 1.35–1.37 and the 1.35 floor is 1.35.2. 2.10.2 hardens artifact fetching. The latest published 2.9 bundle found was 2.9.6, whose Kustomize image still carries vulnerable Brotli. [2.10.0 floor](https://github.com/fluxcd/flux2/releases/tag/v2.10.0), [2.10.2 release](https://github.com/fluxcd/flux2/releases/tag/v2.10.2), [Flux GA and support](https://fluxcd.io/blog/2026/10/flux-v2.10.0/), [2.9.6](https://github.com/fluxcd/flux2/releases/tag/v2.9.6) |
| Cilium | 1.19.6 | 1.19.12 bridge, then 1.20.6. See the 30 December checkpoint below. | The tagged 1.19 matrix ends at 1.34. 1.20.6 tests 1.33–1.36. Upstream qualifies adjacent minors from the latest source patch. [1.19.12 matrix](https://github.com/cilium/cilium/blob/v1.19.12/Documentation/network/kubernetes/requirements.rst), [1.20.6 matrix](https://github.com/cilium/cilium/blob/v1.20.6/Documentation/network/kubernetes/requirements.rst), [1.20 upgrade notes](https://github.com/cilium/cilium/blob/v1.20.6/Documentation/operations/upgrade-current.inc) |
| Longhorn | 1.13.0 | 1.13.0 | The release requires Kubernetes 1.34 or later. Keep managers and data engines on their current pins. [Requirements](https://longhorn.io/docs/1.13.0/deploy/install/#kubernetes-version), [maintenance and Kubernetes upgrades](https://longhorn.io/docs/1.13.0/maintenance/maintenance/) |
| Kyverno | 1.20.0, chart 3.10.0 | 1.20.0, chart 3.10.0 | Supports Kubernetes 1.34–1.37. Keep CEL, PSA and explicit exceptions. [Kyverno 1.20 release](https://kyverno.io/blog/2026/11/12/announcing-kyverno-release-1.20/) |
| StackRox | 5.0.1 operator HelmRelease. Live Central, Sensor, Collector and Scanner V4 pods Ready with repository-pinned operand digests. | 5.0.1 subject to compatibility gate. | The upstream release links Red Hat's RHACS documentation. Its support matrix does not list self-managed Talos. Obtain upstream confirmation or an applicable upstream test record for these operands on Kubernetes 1.35 and the target Talos kernel. Record operational validation separately from vendor support. [StackRox 5.0.1](https://github.com/stackrox/stackrox/releases/tag/5.0.1), [RHACS support matrix](https://access.redhat.com/kb/7045053), [local runbook](stackrox.md) |
| Metrics Server | 0.9.2 | 0.9.2 | 0.9.x supports Kubernetes 1.34 and later. Verify metrics API responses. Kubelet serving trust remains deferred. [0.9.2 matrix](https://github.com/kubernetes-sigs/metrics-server/blob/v0.9.2/README.md#compatibility-matrix) |

Use this release set as the dated candidate. Sidero lists 1.15 GA as tentatively
23 December and ends community support for 1.14 at 1.15 GA. If that occurs
before production acceptance, requalify the OS destination and adjacent hops
under #2639 before proceeding. Likewise requalify if the Kubernetes window
crosses 1.35 EOL. Plan the next supported Kubernetes minor before that date.
The selected single minor hop minimizes the work preceding the CVE fix.

## Evidence and entry gates

- Eight Kubernetes nodes Ready without reported memory, disk or PID pressure.
  Three API server mirror pods Ready on metal0, metal2 and metal3. That shows
  API server pod readiness. Direct etcd membership, leader, alarms and quorum
  checks are pending.
- Eight Cilium agents, two Cilium operators, two CoreDNS pods, five Kyverno
  controller pods and four Flux controllers Ready. The Flux root observed
  main at `a6ee47f1`. One of 53 Flux Kustomizations, `zabbix-mcp`, was not
  Ready. Resolve it or record its verified independence and obtain owner
  acceptance of the baseline before a rollout. No new reconciliation failure
  is acceptable.
- Eight Longhorn nodes and all 12 disks Ready and schedulable. The lowest raw
  free-space ratio was about 37%. Of 44 volumes, 37 attached were healthy and
  seven detached reported unknown robustness. All 44 request three replicas.
  Check actual placement and modes, detached copies, disk reservations and
  N-1 headroom before any drain. Keep the 25% floor, 100% overprovisioning,
  three distinct replicas, no degraded provisioning and rebuild concurrency 1.
- 42 volume backup timestamps were dated 20 December UTC. WoTLK MySQL last
  reported 13 December and the StackRox Scanner DB timestamp was empty. The
  scheduled backup Job still had one active pod. Use [#2432](https://github.com/RovxBot/homelab-infra/issues/2432)
  for the Ready 12 December system archive receipt and
  [#2498](https://github.com/RovxBot/homelab-infra/issues/2498) for the verified
  WoTLK restore. Check the terminal 20 December archive, exact Completed B2
  records, recovery scope for the missing or older entries, and an existing
  qualified off-cluster etcd snapshot with valid recovery credentials. A
  Longhorn archive covers a separate boundary from etcd. Reuse the ordinary
  capture and established recovery evidence. Record any residual risk and
  owner decision under #2639 before scheduling. Capacity evidence is tracked
  in [#2341](https://github.com/RovxBot/homelab-infra/issues/2341).
- The published [Talos](https://github.com/RovxBot/homelab-infra/wiki/Talos-Linux)
  and [disaster recovery](https://github.com/RovxBot/homelab-infra/wiki/Disaster-Recovery)
  procedures put machine configuration and recovery assets in the private
  repository. Owner confirms direct certificate-authenticated LAN or
  WireGuard access, console access, per-node installer schematics and boot
  modes, NVIDIA and storage extensions, and supported config on each hop.
  Keep configuration and credentials in that repository and approved escrow.
- [Renovate](https://github.com/RovxBot/homelab-infra/wiki/Renovate) excludes
  generated Flux bootstrap. [#2492](https://github.com/RovxBot/homelab-infra/pull/2492)
  and [#2493](https://github.com/RovxBot/homelab-infra/pull/2493) change auxiliary
  job pins. This procedure has no dependency on those PRs.

Use an owner administration terminal with the certificate-based recovery
kubeconfig and explicit Talos context. Set the endpoint variables from the
private inventory. Confirm the context and exact nodes before any write.

```bash
: "${KUBE_CONTEXT:?}" "${TALOS_CONTEXT:?}"
: "${CP0:?}" "${CP2:?}" "${CP3:?}"
k() { kubectl --context "$KUBE_CONTEXT" "$@"; }
k get nodes -o wide
k get --raw='/readyz?verbose'
k -n kube-system get pod -l component=kube-apiserver -o wide
for cp in "$CP0" "$CP2" "$CP3"; do
  talosctl --context "$TALOS_CONTEXT" -e "$cp" -n "$cp" etcd status
  talosctl --context "$TALOS_CONTEXT" -e "$cp" -n "$cp" etcd members
  talosctl --context "$TALOS_CONTEXT" -e "$cp" -n "$cp" etcd alarm list
done
k -n longhorn-system get volumes.longhorn.io,engines.longhorn.io,replicas.longhorn.io
k -n longhorn-system get backuptargets.longhorn.io,systembackups.longhorn.io
k -n longhorn-system get backups.longhorn.io -o custom-columns='NAME:.metadata.name,STATE:.status.state,PROGRESS:.status.progress,VOLUME:.status.volumeName,SNAPSHOT:.status.snapshotCreatedAt'
k -n longhorn-system get volumes.longhorn.io -o custom-columns='VOLUME:.metadata.name,BACKUP:.status.lastBackup,AT:.status.lastBackupAt'
k get pdb -A
flux --context "$KUBE_CONTEXT" get kustomizations -A
flux --context "$KUBE_CONTEXT" get helmreleases -A
```

Require all three etcd members healthy with a leader, no alarms and no
material lag. Confirm three RW modes on distinct nodes for attached Longhorn
engines, three retained healthy copies for detached volumes, successful B2
readback, no active backup, rebuild, restore or migration, and sufficient
capacity for any displaced storage and pods. Keep the peer nodes in service.
Use the verified N-1 placement and PodDisruptionBudget analysis to choose the
worker canary. Check the GPU node's singleton service impact before its turn.

## Owner-approved production stages

### Cilium compatibility on Kubernetes 1.35

**30 December 2026 checkpoint.** The owner-approved live baseline was eight
Ready nodes on Talos 1.13.14 and Kubernetes 1.35.12, eight Ready Cilium 1.19.6
agents, 60/60 Ready Flux Kustomizations and 11/11 Ready HelmReleases.
Reuse the [version and readiness evidence](https://github.com/RovxBot/homelab-infra/issues/2639#issuecomment-8209608696),
[VLAN60 service acceptance](https://github.com/RovxBot/homelab-infra/issues/2829),
and [MetalLB and private HTTPS acceptance](https://github.com/RovxBot/homelab-infra/issues/2812)
as the before state. The remainder of this runbook retains the earlier
platform maintenance plan.

The stable Cilium target is 1.20.6, whose upstream test matrix includes
Kubernetes 1.35. The Talos 1.13 matrix lists Kubernetes 1.35 and separately
records the end of Talos 1.13 community support.
[Cilium requirements](https://docs.cilium.io/en/stable/network/kubernetes/requirements/),
[Talos matrix](https://docs.siderolabs.com/talos/v1.13/getting-started/support-matrix).

The owner reported the [#2640](https://github.com/RovxBot/homelab-infra/pull/2640)
prerequisite deployed and healthy on 30 December. The HelmRelease was Ready
on `1.19.12+cd2e63a9666b`, with 8/8 updated Ready agents, 2/2 Ready operators
and 8/8 Ready kube-proxy pods. Initial peer health and Flux dependency errors
cleared without intervention, and `scripts/cilium-primary-health.sh` passed.
[#2641](https://github.com/RovxBot/homelab-infra/pull/2641) stages the adjacent
upgrade with `upgradeCompatibility: "1.19"`, the original primary-CNI minor.
The 1.20.6 rollout and workload policy qualification remain pending.

#### Before approving the merge

Review the [tagged 1.20 upgrade notes](https://github.com/cilium/cilium/blob/v1.20.6/Documentation/operations/upgrade-current.inc)
and [1.20.6 release notes](https://github.com/cilium/cilium/releases/tag/v1.20.6).
The source uses a chart-generated CNI configuration, portmap and separate
kube-proxy. The source review found no CiliumNodeConfig manifests, legacy
proxylib rules, mutual authentication or `toServices` rules in the workload
and infrastructure trees. The candidate render has Cilium Gateway API
disabled. If the live inventory differs, check the CiliumNodeConfig v2 API,
custom CNI compatibility with CNI 1.0.0, the Gateway API 1.6.1 requirement
when Cilium manages Gateway API, and Service/EndpointSlice backing for any
egress rule that combines `toServices` with `toPorts`. Check the generated
conflist and portmap binary on all eight nodes after rollout.

```bash
k -n kube-system get configmap cilium-config -o yaml
k api-resources --api-group=cilium.io
k api-resources --api-group=gateway.networking.k8s.io
k get crd ciliumnodeconfigs.cilium.io -o jsonpath='{.spec.versions[*].name}{" stored="}{.status.storedVersions[*]}{"\n"}'
k get ciliumnodeconfigs,ciliumnetworkpolicies -A -o yaml
k get ciliumclusterwidenetworkpolicies -o yaml
```

The chart adds agent list/watch and operator reads for CiliumDatapathPlugin
and CRD update permission scoped to its CRD. Datapath plugins render
disabled. Review the other upstream RBAC changes for BGP, service accounts
and removal of legacy Endpoints watches. The 1.20.6 release tightens access
to `/var/run/cilium`. Check agent health commands and Collector telemetry
during acceptance.

Run the required upstream preflight in the owner-approved window. Render
the verified 1.20.6 chart with the PR's values into a temporary manifest and
check that it contains only the preflight service account, role, binding,
DaemonSet and Deployment. Review the temporary role, which includes
cluster-wide Secret reads. Set `CILIUM_CHART` to the verified chart archive,
`CILIUM_VALUES` to the PR's `spec.values` YAML and `CILIUM_PREFLIGHT` to the
temporary output path. Confirm the preflight objects are absent before
creating them.

```bash
helm template cilium-upgrade-preflight "$CILIUM_CHART" -n kube-system \
  --kube-version 1.35.12 -f "$CILIUM_VALUES" --skip-crds \
  --set preflight.enabled=true,agent=false,operator.enabled=false > "$CILIUM_PREFLIGHT"
```

```bash
k create -f "$CILIUM_PREFLIGHT"
k -n kube-system rollout status ds/cilium-pre-flight-check --timeout=15m
k -n kube-system rollout status deploy/cilium-pre-flight-check --timeout=15m
k -n kube-system get ds/cilium-pre-flight-check deploy/cilium-pre-flight-check
k -n kube-system logs deploy/cilium-pre-flight-check -c cnp-validator
```

Require 8/8 preflight pods and 1/1 validator Ready. On failure, retain logs
and events and hold the merge. Clean up the approved temporary objects in
either case with `k delete -f "$CILIUM_PREFLIGHT" --wait --timeout=5m` and
verify absence with `k get -f "$CILIUM_PREFLIGHT" --ignore-not-found`.
The production preflight, CI and owner approval gate the merge.

#### Reconcile and verify with kubectl

Use the context-pinned `k` function defined above. Flux reconciles main
automatically after merge. To request reconciliation during the approved
window, run the following blocks in order. Acknowledge each request and
check the reported revision before continuing. See the [Flux reconciliation
annotations](https://fluxcd.io/flux/components/source/gitrepositories/#triggering-a-reconcile).

```bash
request=$(date +%s)
k -n flux-system annotate gitrepository/flux-system --overwrite reconcile.fluxcd.io/requestedAt="$request"
k -n flux-system wait gitrepository/flux-system --for="jsonpath={.status.lastHandledReconcileAt}=$request" --timeout=2m
k -n flux-system get gitrepository/flux-system -o jsonpath='{.status.artifact.revision}{"\n"}'
```

Require the Git source to report the reviewed main merge SHA or a known
descendant that retains the upgrade.

```bash
request=$(date +%s)
k -n flux-system annotate kustomization/cilium --overwrite reconcile.fluxcd.io/requestedAt="$request"
k -n flux-system wait kustomization/cilium --for="jsonpath={.status.lastHandledReconcileAt}=$request" --timeout=20m
k -n flux-system get kustomization/cilium
k -n flux-system get kustomization/cilium -o jsonpath='{.status.lastAppliedRevision}{"\n"}'
k -n flux-system get ocirepository/cilium -o jsonpath='{.spec.ref.digest}{"\n"}'
```

Require the new digest in the OCIRepository spec. Flux automatically
reconciles the changed OCI source and HelmRelease. Check current status
and conditions, including source signature verification.

```bash
k -n flux-system get ocirepository/cilium -o wide
k -n flux-system get ocirepository/cilium -o jsonpath='{.metadata.generation}{" observed="}{.status.observedGeneration}{" revision="}{.status.artifact.revision}{"\n"}{range .status.conditions[*]}{.type}{"="}{.status}{" "}{.reason}{"\n"}{end}'
k -n kube-system get helmrelease/cilium -o jsonpath='{.metadata.generation}{" observed="}{.status.observedGeneration}{" chart="}{.status.history[0].chartVersion}{" release="}{.status.history[0].status}{"\n"}{range .status.conditions[*]}{.type}{"="}{.status}{" "}{.reason}{"\n"}{end}'
k -n kube-system rollout status ds/cilium --timeout=15m
k -n kube-system rollout status deploy/cilium-operator --timeout=15m
k -n kube-system get ds/cilium ds/kube-proxy deploy/cilium-operator -o wide
k -n kube-system get ds/kube-proxy -o jsonpath='{.spec.template.spec.containers[*].command}{" "}{.spec.template.spec.containers[*].args}{"\n"}'
k -n kube-system get pods -l k8s-app=cilium -o wide
k -n kube-system get configmap/cilium-config -o yaml
k get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io -A
```

Require the OCI artifact revision to include
`sha256:f80f4a768cbf51123d989f9efcb3185143b8e372d5913a4c8ac70c090b414708`
with `Ready=True`, `SourceVerified=True` and a current observed generation. Require the HelmRelease to be Ready for the
current generation with a deployed chart revision of `1.20.6+f80f4a768cbf`.
Confirm 8/8 updated Ready agents, 2/2 updated Ready operators and 8/8 Ready
kube-proxy with nftables. For each agent pod, run
`k -n kube-system exec POD -c cilium-agent -- cilium-dbg status` and
`k -n kube-system exec POD -c cilium-agent -- cilium-health status`.
Read the generated conflist on each agent with
`k -n kube-system exec POD -c cilium-agent -- cat /host/etc/cni/net.d/05-cilium.conflist`
and confirm the CNI version and portmap entry. Use the existing
`scripts/cilium-primary-health.sh` procedure for the on-node portmap binary
check when Talos access is available.

Repeat representative scoped allowed and denied flows from #2350, including
translated source identities. Reuse the existing
[LAN HTTPS](jellyfin-lan-https.md#recorded-qualification) and
[VLAN60](vlan60-restoration.md) evidence to select targeted DNS, ClusterIP,
hostPort, MetalLB, Cloudflare, WireGuard, storage and admission smoke tests.
Check that L7 connections recover and that StackRox retains all-node
Collector coverage and records a fresh representative network event under
#2344. Keep new workload policy batches gated on 1.20.6 acceptance.

If the rollout stalls, peer errors persist or an approved flow regresses,
hold further changes and capture Flux events, agent and operator logs and
the failing path. Flux retries the reviewed revision in place. An
owner-approved revert to the 1.19.12 pin uses GitOps and requires checking
CRD and stored-version compatibility first. A chart revert alone does not
prove recovery. Recheck the same revision, rollout and traffic gates.

### Talos with Kubernetes still on 1.34.1

Owner approves each OS hop and its canary. Complete the six-node 1.12.12
pass, then the eight-node 1.13.14 pass, then the eight-node 1.14.8 pass.
Use a reviewed worker canary, then metal0, metal2 and metal3 serially once
the canary is accepted, then the remaining workers serially. Skip a node
during the first pass only if it is already on 1.13.3. Re-run storage and
quorum gates per node and hop. Use matching source-version clients for OS
upgrades. The private per-node worksheet must specify the signed installer
digest and reachable Talos IP for each execution. Verify the schematic's
extensions and target architecture. Review the 1.13 machine configuration
transition, 1.14 kube-proxy config migration and etcd version change.
Before 1.14.8, migrate an affected multipathd ExtensionServiceConfig to
the upstream EtcFileConfig form in the private configuration. Prove the
required services, storage paths and extensions on the canary.

```bash
: "${NODE:?}" "${NODE_IP:?}" "${TALOS_ENDPOINT:?}" "${INSTALLER_REF:?}"
k get pods -A --field-selector "spec.nodeName=$NODE" -o wide
scripts/cilium-primary-health.sh --node "$NODE"
k drain "$NODE" --ignore-daemonsets --dry-run=server --timeout=15m
```

The server dry-run checks admission and surfaces evictions or local storage
that require review. Talos performs the actual cordon and drain as part of
the upgrade. Stop if eviction, PDB, Longhorn, emptyDir or local-data impact
is unresolved. This path uses Talos's built-in drain and leaves protections
in place. The owner must allow any expected transient reduction to two
available replicas on affected volumes. If all three must stay available
through the outage, stop and qualify placement that satisfies that gate.

```bash
talosctl --context "$TALOS_CONTEXT" -e "$TALOS_ENDPOINT" -n "$NODE_IP" \
  upgrade --image "$INSTALLER_REF" --wait --timeout 45m
k wait "node/$NODE" --for=condition=Ready --timeout=15m
k get "node/$NODE" -o wide
talosctl --context "$TALOS_CONTEXT" -e "$TALOS_ENDPOINT" -n "$NODE_IP" version
scripts/cilium-primary-health.sh --node "$NODE"
```

After each node verify it is schedulable, direct API and Talos health,
three healthy etcd members, Cilium, Longhorn storage and every affected
volume back to three healthy distinct replicas, plus affected workload
smoke checks. Stop before the next node if a check fails or a rebuild is
still active.

### Kubernetes

Use talosctl 1.14.8 and verified component images. Reconcile intended Talos
bootstrap ownership before attempting this step. Talos 1.13+ server-side
applies bootstrap and extra manifests and can acquire field ownership.
Review the dry-run and actual private manifest inventory, including
CoreDNS and kube-proxy, for overlap with Flux. Stop on any overlap until
ownership is resolved. Use no-prune and keep manifest force disabled.
Review cgroup v2 on all nodes (cgroup v1 support was removed), kube-proxy
mode (IPVS deprecated), the target changelog, API deprecation metrics and
served APIs, feature gates, admission and new Pod Security defaults. No
repository use of the removed flowcontrol v1beta3 API was found. Review
live clients separately. [1.35 release notes](https://v1-35.docs.kubernetes.io/blog/2025/12/17/kubernetes-v1-35-release/),
[1.35.12 changelog](https://github.com/kubernetes/kubernetes/blob/v1.35.12/CHANGELOG/CHANGELOG-1.35.md)

Run once per version pair from a healthy control plane. For each pair run
the dry-run first, inspect it, and obtain owner approval for the actual
command. Talos discovers control planes and workers, updates the API
servers and control-plane components serially, then synchronizes bootstrap
manifests. Pass one healthy bootstrap endpoint to the CLI and verify the
discovered inventory. Defer the kubelet pass to the upstream manual
one-node procedure so the operator can hold for Longhorn health after every
restart. Complete full acceptance before advancing to the next pair.

```bash
# First window. Use 1.34.13 -> 1.35.12 in the second window.
FROM=1.34.1
TO=1.34.13
talosctl --context "$TALOS_CONTEXT" -e "$CP0" -n "$CP0" upgrade-k8s \
  --from "$FROM" --to "$TO" --upgrade-kubelet=false --manifests-no-prune --dry-run
```

```bash
# Run only after the owner approves the dry-run for this exact pair.
talosctl --context "$TALOS_CONTEXT" -e "$CP0" -n "$CP0" upgrade-k8s \
  --from "$FROM" --to "$TO" --upgrade-kubelet=false --manifests-no-prune
k get --raw='/readyz?verbose'
k get nodes -o wide
k -n kube-system get pods -l 'component in (kube-apiserver,kube-controller-manager,kube-scheduler)' -o wide
k -n kube-system rollout status ds/kube-proxy --timeout=10m
k -n kube-system rollout status deploy/coredns --timeout=10m
```

After all API servers report the target, upgrade kubelets on metal0,
metal2 and metal3 serially, then the accepted worker canary and remaining
workers serially. Set `NODE`, `NODE_IP` and the approved `KUBELET_REF`
(standard image `ghcr.io/siderolabs/kubelet:v${TO}` with the node's
required variant and approved digest if pinned). Repeat the storage,
quorum and workload gate from the Talos stage between nodes.

Kubernetes requires a drain for a kubelet minor upgrade. For 1.34.13 to
1.35.12, run the dry-run and review outstanding eviction risks before
the owner authorizes the drain and patch for this node.

```bash
: "${NODE:?}" "${NODE_IP:?}" "${KUBELET_REF:?}"
k drain "$NODE" --ignore-daemonsets --dry-run=server --timeout=15m
# Run after drain approval in the minor-version window.
k drain "$NODE" --ignore-daemonsets --timeout=15m
```

Select the patch for the node's active configuration form. Both forms use
strategic merge and preserve the rest of the node configuration.

Dedicated Talos 1.14 kubelet document

```bash
talosctl --context "$TALOS_CONTEXT" -e "$CP0" -n "$NODE_IP" patch mc --mode=no-reboot -p \
  "$(printf 'apiVersion: v1alpha1\nkind: KubeletConfig\nimage: %s\n' "$KUBELET_REF")"
```

Legacy machine configuration

```bash
talosctl --context "$TALOS_CONTEXT" -e "$CP0" -n "$NODE_IP" patch mc --mode=no-reboot -p \
  "$(printf 'machine:\n  kubelet:\n    image: %s\n' "$KUBELET_REF")"
```

```bash
k wait "node/$NODE" --for="jsonpath={.status.nodeInfo.kubeletVersion}=v$TO" --timeout=10m
k wait "node/$NODE" --for=condition=Ready --timeout=10m
# Run uncordon only if the approved minor drain cordoned this node.
k uncordon "$NODE"
```

Run `scripts/cilium-primary-health.sh --node "$NODE"` after the waits and
any required uncordon. Then verify Longhorn redundancy and the affected
workloads before the next kubelet.

```bash
# After all eight kubelets have passed.
k get apiservice v1beta1.metrics.k8s.io
k get --raw='/apis/metrics.k8s.io/v1beta1/nodes' | jq -e '.items | length == 8'
k top nodes
```

Check direct etcd status, all three API servers and all eight kubelets at
the approved patch, eight kube-proxy and Cilium agents, DNS, Longhorn
replica recovery, Gatus and application paths. Repeat CEL/PSA allowed and
denied server dry-runs using the existing policy cases. Confirm StackRox
Sensor contact, eight Collectors, Central and Scanner V4, plus a fresh
successful image scan. Record exact Talos-owned add-on versions observed.
Synchronize the owner-approved private machine configuration inputs with
the accepted version so future provisioning cannot replay stale pins.

### Flux on the accepted Kubernetes 1.35 patch

Follow the [upstream Flux upgrade sequence](https://github.com/fluxcd/flux2/discussions/5572).
Before promotion inventory live Flux CRD stored versions and consumers.
The repository search found no Flux Alert, Provider or ImageRepository
resources and no remote credential audience key to migrate. Check live
resources and any remote sources, tenant object identity and token-request
permission uses. 2.10 removes default `serviceaccounts/token` creation
permission. Qualify any actually required identity with a scoped RBAC change
before rollout. The image reflector DB change applies if that component is
used. The generated bundle contains the same four controllers. Upstream narrows
notification webhook ingress to TCP 9292 and adds SubjectAccessReview
creation for its authorization flow. Verify the affected webhook and
metrics paths after rollout. Keep
namespace security, no-cross-namespace references and no remote bases.

After owner approval of the live resource migration, run the 2.10.2 CLI
precheck and migration with the approved cluster-admin context. This is a
live write and requires its own gate. Review any target-only API conversions
before applying them, and keep Git resources compatible with the deployed
controllers through the transition.

```bash
flux --version
flux --context "$KUBE_CONTEXT" check --pre
k get crd -o json | jq -r '.items[] | select(.spec.group | endswith(".toolkit.fluxcd.io")) | [.metadata.name,(.status.storedVersions | join(","))] | @tsv'
flux --context "$KUBE_CONTEXT" migrate
```

Approve and merge #2638 only after CI, compatibility and migration gates
pass. Confirm ordinary GitOps reconciliation, or trigger the approved sync
in the window.

```bash
flux --context "$KUBE_CONTEXT" reconcile kustomization flux-system -n flux-system --with-source
for controller in source-controller kustomize-controller helm-controller notification-controller; do
  k -n flux-system rollout status "deploy/$controller" --timeout=10m
done
flux --context "$KUBE_CONTEXT" check
flux --context "$KUBE_CONTEXT" get sources all -A
flux --context "$KUBE_CONTEXT" get kustomizations -A
flux --context "$KUBE_CONTEXT" get helmreleases -A
k -n flux-system get pods -l app=kustomize-controller -o json | \
  jq -r '.items[] | .metadata.name as $pod | .status.containerStatuses[] | [$pod,.image,.imageID,.ready] | @tsv'
```

The root must observe the exact approved main commit. Require current
observed generations, allowed and denied policy behavior, successful
artifact delivery, successful Helm reconciles, SOPS consumers and workload
smoke checks. Migrate any discovered deprecated notification objects in
Git and storage under explicit owner approval once the new CRDs serve v1.
Check the field changes for summary, interval and proxy or TLS secrets.

## Image and StackRox acceptance

The old controller index `sha256:ae1a90c0c76d518618c5e2a64b82b6476c8213aa7a2b17ec8b94828f0230a6b8`
contains `brotli-libs 1.2.0-r0` in its linux/amd64 filesystem. The proposed
upstream 1.10.3 image index is
`sha256:1602681c9415de22d3dd9164b9e12713716e82856e1010c383b5f6dd3d5ccf4d`.
Its linux/amd64 manifest is
`sha256:2df270a6b7fcb10c0a09982d04436ff2c75d4ea02f5e91ba78d6d6cf81e79c68`.
The platform manifest points to config digest
`sha256:64668577d1f4f469ad6b262fe29a538195ca1aa4b55e74689d639568d39cb702`.
Registry filesystem inspection confirmed `brotli-libs 1.2.1-r0`.
Trivy 0.77.0 with the 20 December database found zero OS matches for the
tracked CVE and zero critical OS findings for that exact candidate digest.
This is predeployment registry evidence. [Alpine advisory](https://security.alpinelinux.org/vuln/CVE-2026-111497)

After rollout, match the Deployment pin and every Ready pod's runtime
image ID to the signed-off platform manifest or its config digest. In
StackRox Central select the enrolled cooked-k8s deployment and its newly
observed controller image. Confirm Scanner V4 has fresh definitions and
the successful scan timestamp follows rollout. If the deployed record is
stale, use the authorized StackRox scan action for the verified platform
digest and inspect its component inventory. Use the following only after
owner approval if Central needs a forced rescan. `ROX_ENDPOINT` and `ROX_API_TOKEN` come from the approved private
client configuration, and the output contains private scan details.

```bash
umask 077
scan_result=$(mktemp)
roxctl -e "${ROX_ENDPOINT:?}" image scan --force --include-snoozed \
  --output=legacy-json \
  --image ghcr.io/fluxcd/kustomize-controller@sha256:2df270a6b7fcb10c0a09982d04436ff2c75d4ea02f5e91ba78d6d6cf81e79c68 \
  > "$scan_result"
jq -e '
  (.scan.components | any(.name == "brotli-libs" and .version == "1.2.1-r0"))
  and ([.scan.components[]?.vulns[]? | select(.cve == "CVE-2026-111497")] | length == 0)
' "$scan_result"
```

Require `brotli-libs` at `1.2.1-r0` or the approved fixed version, with no
`CVE-2026-111497` on that image and no suppression or coverage gap that
could explain the result. Verify the deployed Homepage Assets digest from
[#2637](https://github.com/RovxBot/homelab-infra/pull/2637) the same way.
Record sanitized digest, timestamp, package and finding results in #2636.
Keep raw exports private. Keep #2636 open through owner acceptance of both
deployed images.

## Stop and recover

- For a Cilium failure, halt further stages and use independent Talos/API
  access and the [Cilium maintenance procedure](https://github.com/RovxBot/homelab-infra/wiki/Cilium).
  Flux retries in place. Before any owner-approved Git revert, check CRD and
  policy compatibility. The previous pin is 1.19.6 for the bridge and the
  accepted 1.19.12 pin for the minor. Both are outside the Kubernetes 1.35
  test matrix. For a minor-stage failure, prefer a qualified 1.20 forward fix
  when feasible. Preserve connectivity and enforcement controls.
- For an OS failure, halt maintenance on every other node. Use the console
  and direct Talos access to inspect boot and services while preserving the
  healthy etcd majority and Longhorn replicas. A bootloader fallback is
  different from a supported downgrade after data or config migrations.
  Review the specific Talos and etcd versions with the owner before
  authorizing any recovery mutation. If a member must be recovered, use the
  private failure-specific procedure with the surviving quorum. Restore
  only under separate approved recovery with the verified snapshot and
  application backups.
- For a Kubernetes failure, preserve functioning members, identify the
  exact failed phase and correct the cause. With owner approval rerun the
  same supported command to complete the target after confirming actual
  versions and skew. Use the existing disaster recovery procedure after
  quorum loss. Kubernetes version reversal is outside this runbook.
- For a Flux failure, prefer a compatible forward fix when CRD storage or
  clients have advanced. Review a Git revert of the entire pinned bundle
  only after checking stored versions, live object fields and downgrade
  compatibility, and obtain owner approval. Confirm Flux can apply the
  revert and report the expected revision and health. If self-management
  is unavailable, use the owner-approved bootstrap recovery procedure
  through direct API access. Reverting to the old controller restores CVE
  exposure. Keep remediation open.

## Shared application images

The 30 December 2026 application batch under [#2828](https://github.com/RovxBot/homelab-infra/issues/2828) updates all seven NGINX Unprivileged consumers and the stable LinuxServer Sonarr image to builds with `brotli-libs 1.2.1-r0`. Trivy verified the package and the absence of CVE-2026-111497 on both candidate manifests. Inspect the running image IDs and check the existing media HTTPS, MCP TLS, Pod Report, Invoice Ninja, wger and Sonarr health endpoints after Flux reconciliation. Check the deployed digests in StackRox using the acceptance procedure above.

Gatus v5.38.0 reduces other Go dependency findings. Its embedded Go Brotli module is v1.2.1, below the v1.2.7 fix for the separate Go denial-of-service advisory. Track a subsequent stable Gatus release that contains the fix. [Alpine advisory](https://security.alpinelinux.org/vuln/CVE-2026-111497) · [Go Brotli maintainer advisory](https://github.com/andybalholm/brotli/security/advisories/GHSA-c9gr-gmg4-2vqv)
