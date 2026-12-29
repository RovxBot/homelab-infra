#!/usr/bin/env bash
# An isolated Kubernetes runtime check; never use the user's kubeconfig.
set -euo pipefail
rendered="$(realpath "${1:?render output directory required}")"
work=$(mktemp -d)
cluster="metallb-$(basename "$work" | tr '[:upper:]' '[:lower:]' | tr -cd '[:alnum:]' | tail -c 10)"
node=kindest/node:v1.34.0@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
cleanup() {
  kind delete cluster --name "$cluster" --kubeconfig "$work/kubeconfig"
  rm -rf "$work"
}
trap cleanup EXIT
k() { kubectl --kubeconfig "$work/kubeconfig" --context "kind-$cluster" "$@"; }
kind create cluster --name "$cluster" --kubeconfig "$work/kubeconfig" --image "$node" --wait 90s
k apply -f "$rendered/namespace.yaml"
k apply -f "$rendered/rbac.yaml"
# Establish CRDs before the controller can start.
python3 - "$rendered/rendered.yaml" "$work" <<'PY'
import sys
from pathlib import Path
import yaml
docs = [d for d in yaml.safe_load_all(Path(sys.argv[1]).read_text()) if d]
work = Path(sys.argv[2])
(work / "crds.yaml").write_text(yaml.safe_dump_all(d for d in docs if d["kind"] == "CustomResourceDefinition"))
(work / "chart.yaml").write_text(yaml.safe_dump_all(d for d in docs if d["kind"] != "CustomResourceDefinition"))
PY
k apply -f "$work/crds.yaml"
k wait --for=condition=Established --timeout=60s -f "$work/crds.yaml"
k apply -f "$work/chart.yaml"
sa=system:serviceaccount:metallb-system:metallb-controller
k auth can-i get pods -n metallb-system --as="$sa"
for verb in list watch create patch delete; do
  if k auth can-i "$verb" pods -n metallb-system --as="$sa"; then
    echo "Unexpected controller Pod permission: $verb" >&2
    exit 1
  fi
done
if k auth can-i get pods -n default --as="$sa"; then
  echo "Unexpected cross-namespace Pod read" >&2
  exit 1
fi
if ! k -n metallb-system rollout status deployment/metallb-controller --timeout=180s; then
  k -n metallb-system describe pods
  k -n metallb-system logs deployment/metallb-controller --all-containers=true --tail=200 || true
  k -n metallb-system logs deployment/metallb-controller --all-containers=true --previous --tail=200 || true
  exit 1
fi
# Ready probes alone do not establish that the reconcilers and cert rotation
# work. Verify the actual owned state resource, webhook CA, and endpoint.
k -n metallb-system wait --for=create configurationstate/controller --timeout=90s
k wait --for=jsonpath='{.webhooks[0].clientConfig.caBundle}' validatingwebhookconfiguration/metallb-webhook-configuration --timeout=90s
k -n metallb-system wait --for=jsonpath='{.subsets[0].addresses[0].ip}' endpoints/metallb-webhook-service --timeout=90s
k -n metallb-system get configurationstate/controller -o json | python3 -c '
import json, sys
owners = json.load(sys.stdin)["metadata"].get("ownerReferences", [])
assert any(o["kind"] == "Pod" and o["name"].startswith("metallb-controller-") and o["uid"] for o in owners), owners
'
k -n metallb-system logs deployment/metallb-controller --tail=-1 > "$work/controller.log"
if grep -Ei 'forbidden|unable to get own pod|failed to create k8s client' "$work/controller.log"; then
  exit 1
fi
resources=$(k -n metallb-system get daemonsets,ipaddresspools,l2advertisements,bgpadvertisements,bgppeers -o name)
test -z "$resources"
loadbalancers=$(k get services -A -o json | python3 -c 'import json, sys; print("\n".join(s["metadata"]["name"] for s in json.load(sys.stdin)["items"] if s["spec"]["type"] == "LoadBalancer"))')
test -z "$loadbalancers"
echo "Controller startup, owner reference, webhook, restricted PSA and pod RBAC passed without pool/VIP."
