#!/usr/bin/env bash
# Exercise the rendered resources with native PSA and the production Cilium CRD.
set -euo pipefail
cd "$(dirname "$0")/../../.."
work=$(mktemp -d)
cluster="internal-dns-$(basename "$work" | tr '[:upper:]' '[:lower:]' | tr -cd '[:alnum:]' | tail -c 10)"
node=kindest/node:v1.34.0@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
cleanup() {
  kind delete cluster --name "$cluster" --kubeconfig "$work/kubeconfig"
  rm -r "$work"
}
trap cleanup EXIT
k() { kubectl --kubeconfig "$work/kubeconfig" --context "kind-$cluster" "$@"; }

# This matches the chart digest in infra/cilium/ocirepository.yaml at phase one.
crd=https://raw.githubusercontent.com/cilium/cilium/v1.19.6/pkg/k8s/apis/cilium.io/client/crds/v2/ciliumnetworkpolicies.yaml
curl -fsSL --retry 2 --max-time 60 "$crd" -o "$work/cnp.yaml"
printf '%s  %s\n' 1b1738a904de1152c43078e6a873440aea100f30f10ce5ed4e8622524c13fa43 "$work/cnp.yaml" | shasum -a 256 -c -
cat > "$work/kind.yaml" <<'YAML'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
networking:
  serviceSubnet: 10.96.0.0/12
YAML
kind create cluster --name "$cluster" --kubeconfig "$work/kubeconfig" --image "$node" --config "$work/kind.yaml" --wait 90s
k create -f "$work/cnp.yaml"
k wait --for=condition=Established crd/ciliumnetworkpolicies.cilium.io --timeout=30s
k apply -k infra/internal-dns/foundation
k apply --dry-run=server --validate=strict -k infra/internal-dns/resolver
kubectl kustomize infra/internal-dns/resolver | python3 -c '
import copy
import sys
from pathlib import Path

import yaml

deployment = next(doc for doc in yaml.safe_load_all(sys.stdin) if doc["kind"] == "Deployment")
template = deployment["spec"]["template"]
pod = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {"name": "admission-check", "namespace": "internal-dns", "labels": template["metadata"]["labels"]},
    "spec": template["spec"],
}
work = Path(sys.argv[1])
(work / "pod.yaml").write_text(yaml.safe_dump(pod))
denied = copy.deepcopy(pod)
denied["spec"]["hostPID"] = True
(work / "denied.yaml").write_text(yaml.safe_dump(denied))
' "$work"

k create --dry-run=server --validate=strict -f "$work/pod.yaml"
if k create --dry-run=server --validate=strict -f "$work/denied.yaml" > "$work/denied.log" 2>&1; then
  echo 'Expected PSA to reject the control Pod using hostPID' >&2
  exit 1
fi
if ! grep 'violates PodSecurity "restricted:latest".*hostPID' "$work/denied.log"; then
  cat "$work/denied.log" >&2
  exit 1
fi
printf '%s\n' 'Cilium CRD schema, resolver resource schemas and native restricted Pod admission passed.'
