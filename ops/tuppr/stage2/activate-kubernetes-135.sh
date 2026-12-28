#!/usr/bin/env bash
# Run only after reviewed merge + green CI, as cluster administrator on Arch.
# Usage: bash activate-kubernetes-135.sh <reviewed-main-merge-sha>
set -euo pipefail
umask 077
REV="${1:?provide reviewed main merge SHA}"
[[ "$REV" =~ ^[0-9a-f]{40}$ ]]
k() { kubectl --context entra@homelab --request-timeout=60s "$@"; }
DIR="$(cat "$HOME/.talos-upgrade-path")"
[[ -d "$DIR" ]]
WORK="$(mktemp -d "$DIR/kubernetes-135.XXXXXX")"
BASE="https://raw.githubusercontent.com/RovxBot/homelab-infra/$REV/ops/tuppr/stage2"
PLAN=stage3-kubernetes-135
SA=system:serviceaccount:system-upgrade:tuppr

freeze() {
  k get kustomizations,helmreleases -A -o json |
    jq -e '[.items[] | select(.spec.suspend != true) |
      (.kind + "/" + .metadata.namespace + "/" + .metadata.name)]
      | sort | . == ["HelmRelease/system-upgrade/tuppr","Kustomization/flux-system/tuppr"]'
  k get cronjobs -A -o json | jq -e 'all(.items[]; .spec.suspend == true)'
}
echo "=== STAGE 2 / FREEZE / STORAGE ==="
freeze
k get talosupgrades -o json | jq -e '(.items | length == 2) and
  all(.items[]; .status.phase == "Completed")'
k get kubernetesupgrades -o json | jq -e '.items | length == 0'
k -n system-upgrade get jobs -o json | jq -e '.items | length == 0'
k get nodes -o json | jq -e '(.items | length == 8) and all(.items[];
  .status.nodeInfo.osImage == "Talos (v1.13.14)" and
  .status.nodeInfo.kubeletVersion == "v1.34.1" and
  .spec.unschedulable != true and
  any(.status.conditions[]; .type == "Ready" and .status == "True"))'
k -n longhorn-system get volumes.longhorn.io -o json |
  jq -e '(.items | length == 47) and all(.items[];
    .status.state == "detached" and .status.robustness != "faulted")'
for ns_ds in kube-system/cilium longhorn-system/longhorn-manager; do
  k -n "${ns_ds%/*}" get ds "${ns_ds#*/}" -o json |
    jq -e '.status | .desiredNumberScheduled == 8 and .numberReady == 8 and .updatedNumberScheduled == 8'
done
k -n default get service kubernetes -o json |
  jq -e '.spec.clusterIP == "10.96.0.1" and any(.spec.ports[]; .port == 443 and .protocol == "TCP")'
for ip in 10.70.60.5 192.168.1.199; do
  k --server="https://$ip:6443" get --raw=/readyz; echo
done
for ip in 10.70.60.10 10.70.60.12 10.70.60.13; do
  talosctl -e "$ip" -n "$ip" etcd status
done
talosctl -e 10.70.60.10 -n 10.70.60.10 etcd members

echo "=== LIVE PLATFORM VERSIONS ==="
k -n kube-system get ds cilium -o json | jq -e 'any(.spec.template.spec.containers[]; .image | contains(":v1.19.6@"))'
k -n longhorn-system get ds longhorn-manager -o json | jq -e 'any(.spec.template.spec.containers[]; .image | contains("longhorn-manager:v1.13.0"))'
k -n flux-system get ns flux-system -o json | jq -e '.metadata.labels["app.kubernetes.io/version"] == "v2.9.0"'
echo "=== FRESH RECOVERY POINT ==="
talosctl -e 10.70.60.10 -n 10.70.60.10 etcd snapshot "$WORK/etcd.snapshot"
test -s "$WORK/etcd.snapshot"
(cd "$WORK"; sha256sum etcd.snapshot > SHA256SUMS; sha256sum -c SHA256SUMS)
echo "Retained recovery point: $WORK"

echo "=== RECONCILE ONLY TUPPR ==="
k -n flux-system get gitrepository tuppr -o json |
  jq -e '.spec | has("secretRef") | not'
k -n flux-system annotate gitrepository tuppr reconcile.fluxcd.io/requestedAt="$(date -Is)" --overwrite
k -n flux-system wait gitrepository/tuppr --for="jsonpath={.status.artifact.revision}=main@sha1:$REV" --timeout=300s
k -n flux-system wait gitrepository/tuppr --for=condition=Ready --timeout=300s
k -n flux-system annotate kustomization tuppr reconcile.fluxcd.io/requestedAt="$(date -Is)" --overwrite
k -n flux-system wait kustomization/tuppr --for="jsonpath={.status.lastAppliedRevision}=main@sha1:$REV" --timeout=300s
k -n flux-system wait kustomization/tuppr --for=condition=Ready --timeout=300s
k -n system-upgrade rollout status deployment/tuppr --timeout=180s
k -n system-upgrade wait ciliumnetworkpolicy/tuppr-kubernetes-upgrade-api --for=condition=Valid --timeout=120s
k wait mutatingpolicy/tuppr-kubernetes135-job-hardening --for='jsonpath={.status.conditionStatus.ready}=true' --timeout=120s
freeze

echo "=== CREATE ONLY SUSPENDED PLAN / ADMISSION DRY RUN ==="
curl -fsSL "$BASE/kubernetes-135.yaml" -o "$WORK/plan.yaml"
curl -fsSL "$BASE/kubernetes-job-dry-run.yaml" -o "$WORK/job.yaml"
yq '.' "$WORK/plan.yaml" | jq -e '
  .kind == "KubernetesUpgrade" and .metadata.name == "stage3-kubernetes-135" and
  .metadata.annotations["tuppr.home-operations.com/suspend"] == "true" and
  .spec.kubernetes == {"version":"v1.35.12","endpoint":"https://10.96.0.1:443"} and
  .spec.talosctl.image.tag == "v1.13.14"'
k --warnings-as-errors create --dry-run=server -f "$WORK/plan.yaml" -o name
k create -f "$WORK/plan.yaml"
UID_VALUE="$(k get kubernetesupgrade "$PLAN" -o jsonpath='{.metadata.uid}')"
yq '.' "$WORK/job.yaml" | jq --arg uid "$UID_VALUE" '.metadata.ownerReferences[0].uid = $uid' > "$WORK/job.json"
k --as="$SA" create --dry-run=server -f "$WORK/job.json" -o json |
  jq -e '.spec.template |
    .metadata.labels["homelab.cooked.beer/tuppr-kubernetes-api"] == "v1.35.12" and
    .spec.automountServiceAccountToken == false and
    .spec.containers[0].resources.limits.cpu == "1" and
    .spec.containers[0].image == "ghcr.io/siderolabs/talosctl:v1.13.14@sha256:b5dcfbb7c52fc889298863e7c4808ea480990b9efd3f09e0901d1da7ec3823c2"'
# A different target must not receive the mutation or be admitted unpinned.
jq '.spec.template.spec.containers[0].args[3] = "--to=v1.35.13"' "$WORK/job.json" > "$WORK/negative.json"
if k --as="$SA" create --dry-run=server -f "$WORK/negative.json" -o name > "$WORK/negative-result.txt" 2>&1; then
  echo "FAIL: unapproved Job dry run accepted; plan remains suspended" >&2
  exit 1
fi
cat "$WORK/negative-result.txt"
# An API transport / authorization failure is not an admission rejection.
grep -Eiq 'admission (webhook|policy).*denied|denied the request|violat(ed|ion).*policy' "$WORK/negative-result.txt"
k -n system-upgrade get jobs -o json | jq -e '.items | length == 0'
freeze
echo "Review etcd output (3 healthy members, same leader, no errors). Confirm existing backups/config checksums."
echo "Talos upgrade-k8s also reconciles bootstrap manifests: confirm they do not re-enable frozen workloads."
read -rp "Confirm reviewed merge, green CI, recovery safeguards and activate Kubernetes v1.35.12? [y/N] " ANSWER
[[ "$ANSWER" == "y" ]] || { echo "Plan left suspended."; exit 0; }
k annotate kubernetesupgrade "$PLAN" tuppr.home-operations.com/suspend-
echo "Watch reconnects may be needed during API component rollouts."
kubectl --context entra@homelab get kubernetesupgrade "$PLAN" -w
