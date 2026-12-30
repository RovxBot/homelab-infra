# Preserve Longhorn networking during the minor upgrades

Proposed Wiki page **Longhorn upgrades**. The CSI change is tracked in
[PR #2493](https://github.com/RovxBot/homelab-infra/pull/2493) and is implemented
in GitOps, pending deployment verification.

This Talos cluster uses Cilium and V1 iSCSI volumes. Longhorn 1.12.1 introduces
internal ingress NetworkPolicies by default. Its instance-manager policy permits
selected Longhorn pods but omits the node-hosted iSCSI initiator. The upstream
advisory documents attachment and detachment failures on CNIs that enforce these
policies. Kubernetes server-side validation cannot detect this traffic failure.

Set `networkPolicies.restrictInternalTraffic: false` before moving from 1.11.1
to 1.12.1, and retain it for 1.13.0. This preserves the cluster's existing working
network behavior through the upgrade. It is separate from `networkPolicies.enabled`,
which controls the UI frontend policy. The preview renders no internal policies
for either target chart, keeps manager `maxUnavailable: 1`, and preserves the
current StorageClass parameters and control-plane tolerations.

Enabling these policies later requires testing the actual Talos/Cilium traffic
paths. Do not copy the advisory's example link-local CIDR without observed CNI
flows. Any later restriction should be a separate reviewed change, with volume
attachment and RWX recovery checks on a disposable test volume first.

References: [the upstream V1 iSCSI advisory](https://longhorn.io/kb/troubleshooting-volume-attachment-stuck-cni-networkpolicies/)
and [the Helm opt-out guidance](https://longhorn.io/docs/1.13.0/important-notes/#internal-network-policies).

## CSI controller Secret access

Keep `csi.allowControllerSecretAccess: false` while Longhorn StorageClasses,
PVs and snapshot configurations have no controller-side Secret dependencies.
The 2026-12-30 live inventory found five Longhorn StorageClasses with no Secret
parameters and 39 Longhorn PVs with no CSI Secret references. All existing
provisioner deletion Secret annotations had empty values.

After Flux reconciles the HelmRelease, verify it is Ready and check that both
objects report `NotFound`:

```sh
kubectl get clusterrole longhorn-csi-secret-role
kubectl get clusterrolebinding longhorn-csi-secret-bind
```

If a controller-side Secret dependency is discovered, review a GitOps revert
of this value separately from any chart version rollback. Restoring the value
to `true` grants the controller cluster-wide Secret reads.

[Longhorn CSI controller Secret access](https://longhorn.io/docs/1.13.1/important-notes/#optional-restriction-of-csi-controller-secret-access)
