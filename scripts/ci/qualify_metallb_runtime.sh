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
cat > "$work/kind.yaml" <<'YAML'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
  - role: control-plane
  - role: worker
YAML
kind create cluster --name "$cluster" --kubeconfig "$work/kubeconfig" --image "$node" --config "$work/kind.yaml" --wait 90s
k apply -f "$rendered/guard.yaml"
k apply -f "$rendered/namespace.yaml"
# Require the guard to reject direct Pods before installing any workload.
cat > "$work/denied.yaml" <<'YAML'
apiVersion: v1
kind: Pod
metadata:
  name: denied-direct-pod
  namespace: metallb-system
spec:
  containers:
    - name: speaker
      image: quay.io/metallb/speaker:v0.16.1@sha256:16561e96531e1852d5c229ad7fae6e994dcfa983ff7f4de6b6208b34a4e2ddbc
YAML
deadline=$((SECONDS+30))
while :; do
  if ! k create --dry-run=server -f "$work/denied.yaml" > "$work/guard.log" 2>&1; then
    if grep -q 'metallb-pods' "$work/guard.log"; then break; fi
    cat "$work/guard.log" >&2
    exit 1
  fi
  if (( SECONDS >= deadline )); then
    echo "MetalLB Pod guard did not become effective" >&2
    exit 1
  fi
  sleep 1
done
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
# Treat a not-yet-populated status.conditions as pending, not a failure.
deadline=$((SECONDS+60))
while :; do
  state=$(k get -f "$work/crds.yaml" -o json | python3 -c '
import json, sys
doc = json.load(sys.stdin)
items = doc.get("items", [doc])
conditions = [(d.get("status") or {}).get("conditions") or [] for d in items]
if any(c["type"] == "NamesAccepted" and c["status"] == "False" for cs in conditions for c in cs):
    print("Rejected")
elif len(conditions) == 9 and all(any(c["type"] == "Established" and c["status"] == "True" for c in cs) for cs in conditions):
    print("Established")
else:
    print("Pending")
')
  case "$state" in
    Established) break ;;
    Rejected) echo "CRD names rejected" >&2; exit 1 ;;
    Pending) ;;
    *) exit 1 ;;
  esac
  if (( SECONDS >= deadline )); then echo "CRDs not established" >&2; exit 1; fi
  sleep 1
done
k apply -f "$work/chart.yaml"
sa=system:serviceaccount:metallb-system:metallb-controller
k auth can-i get pods -n metallb-system --as="$sa"
k auth can-i list pods -n metallb-system --as="$sa"
for verb in watch create patch delete; do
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
if ! k -n metallb-system rollout status daemonset/metallb-speaker --timeout=240s; then
  k -n metallb-system describe pods
  k -n metallb-system logs -l app.kubernetes.io/component=speaker --all-containers=true --tail=100 || true
  exit 1
fi
k -n metallb-system get daemonset/metallb-speaker -o json | python3 -c '
import json, sys
s = json.load(sys.stdin)["status"]
assert s["desiredNumberScheduled"] == s["numberReady"] == s["updatedNumberScheduled"] == 2, s
'
k -n metallb-system get secret/metallb-memberlist -o name
# Test on the actual admitted speaker shape, with the actual DaemonSet
# controller identity, so denials cannot be explained by writer mismatch.
k -n metallb-system get daemonset/metallb-speaker -o json > "$work/speaker-ds.json"
python3 - "$work" <<'PY_SPEAKER'
import copy, json, sys
from pathlib import Path
work = Path(sys.argv[1])
ds = json.loads((work / "speaker-ds.json").read_text())
template = ds["spec"]["template"]
pod = {"apiVersion": "v1", "kind": "Pod",
       "metadata": {"name": "speaker-admission-test", "namespace": "metallb-system",
                    "labels": template["metadata"]["labels"],
                    "ownerReferences": [{"apiVersion": "apps/v1", "kind": "DaemonSet",
                        "name": ds["metadata"]["name"], "uid": ds["metadata"]["uid"],
                        "controller": True, "blockOwnerDeletion": True}]},
       "spec": template["spec"]}
(work / "allowed-speaker.json").write_text(json.dumps(pod))
for name, change in (
    # Kubernetes rejects privileged=true with allowPrivilegeEscalation=false
    # before admission policy evaluation. Use a structurally valid attack
    # fixture so the denial must come from the MetalLB guard.
    ("privileged", lambda p: p["spec"]["containers"][0]["securityContext"].update(
        privileged=True, allowPrivilegeEscalation=True)),
    ("privilege-escalation", lambda p: p["spec"]["containers"][0]["securityContext"].update(
        allowPrivilegeEscalation=True)),
    ("extra-cap", lambda p: p["spec"]["containers"][0]["securityContext"]["capabilities"]["add"].append("NET_ADMIN")),
    ("host-file", lambda p: p["spec"]["volumes"].append({"name": "host", "hostPath": {"path": "/"}})),
    ("command", lambda p: p["spec"]["containers"][0].update(command=["/bin/sh"])),
    ("host-pid", lambda p: p["spec"].update(hostPID=True)),
):
    bad = copy.deepcopy(pod)
    change(bad)
    (work / f"denied-{name}.json").write_text(json.dumps(bad))
PY_SPEAKER
actor=system:serviceaccount:kube-system:daemon-set-controller
k --as="$actor" create --dry-run=server -f "$work/allowed-speaker.json"
for file in "$work"/denied-*.json; do
  if k --as="$actor" create --dry-run=server -f "$file" > "$work/denied.log" 2>&1; then
    echo "Unsafe speaker admitted: $file" >&2; exit 1
  fi
  grep -q 'metallb-pods' "$work/denied.log" || { cat "$work/denied.log" >&2; exit 1; }
done
speaker_sa=system:serviceaccount:metallb-system:metallb-speaker
k auth can-i list pods -n metallb-system --as="$speaker_sa"
if k auth can-i get secrets -n default --as="$speaker_sa"; then
  echo "Unexpected cross-namespace speaker secret access" >&2; exit 1
fi
# The actual v0.16.1 speakerlist emits this only after joining a peer.
# Both speakers being Ready alone does not establish a working memberlist.
deadline=$((SECONDS+90))
while :; do
  k -n metallb-system logs -l app.kubernetes.io/component=speaker --tail=-1 > "$work/speaker.log"
  if grep -q 'memberlist join successfully' "$work/speaker.log"; then break; fi
  if (( SECONDS >= deadline )); then
    cat "$work/speaker.log" >&2
    echo "No successful two-node memberlist join" >&2; exit 1
  fi
  sleep 3
done
if grep -Ei 'memberlist traffic will not be encrypted' "$work/speaker.log"; then exit 1; fi
if grep -Ei 'forbidden|unable to get own pod|failed to create k8s client' "$work/speaker.log"; then exit 1; fi
resources=$(k -n metallb-system get ipaddresspools,l2advertisements,bgpadvertisements,bgppeers -o name)
test -z "$resources"
loadbalancers=$(k get services -A -o json | python3 -c 'import json, sys; print("\n".join(s["metadata"]["name"] for s in json.load(sys.stdin)["items"] if s["spec"]["type"] == "LoadBalancer"))')
test -z "$loadbalancers"
echo "Controller and two native speakers, memberlist secret, webhook, admission guard and RBAC passed without pool/VIP."
# Qualify the actual GitOps pool against the running pinned controller and
# webhook in this disposable cluster only. No advertisement or Service.
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
k create namespace media
k apply -f "$repo/infra/metallb/pool/pool.yaml"
k -n metallb-system wait --for=jsonpath='{.status.availableIPv4}'=10 ipaddresspool/vlan60-jellyfin --timeout=90s
k -n metallb-system get ipaddresspool/vlan60-jellyfin -o json | python3 -c '
import json, sys
pool = json.load(sys.stdin)
status = pool["status"]
assert status["assignedIPv4"] == 0 and status["availableIPv4"] == 10, status
assert pool["spec"]["autoAssign"] is False, pool["spec"]
'
test -z "$(k -n metallb-system get l2advertisements,bgpadvertisements,bgppeers -o name)"
test -z "$(k get services -A -o json | python3 -c 'import json, sys; print("\n".join(s["metadata"]["name"] for s in json.load(sys.stdin)["items"] if s["spec"]["type"] == "LoadBalancer"))')"
echo "Reserved pool accepted: ten available, zero assigned, no advertisements or VIP Services."
# Exercise real allocation and the exact advertisement CRD in the disposable
# cluster, without advertising a production address on any host interface.
# The physical production workers must not exist in this test cluster.
k get nodes -o json | python3 -c '
import json, sys
assert not {n["metadata"]["labels"].get("kubernetes.io/hostname")
            for n in json.load(sys.stdin)["items"]} & {"metal4","metal5","metal6","metal7","metal8"}
'
k apply -k "$repo/infra/metallb/pool"
k kustomize "$repo/infra/media-internal/lan" > "$work/lan-rendered.yaml"
python3 - "$work/lan-rendered.yaml" "$work/lan-service.yaml" <<'PY_LAN'
import sys, yaml
from pathlib import Path
service, = [d for d in yaml.safe_load_all(Path(sys.argv[1]).read_text())
            if d and d["kind"] == "Service"]
assert service["metadata"]["name"] == "jellyfin-lan-https"
Path(sys.argv[2]).write_text(yaml.safe_dump(service))
PY_LAN
k apply -f "$work/lan-service.yaml"
k -n media wait --for=jsonpath='{.status.loadBalancer.ingress[0].ip}'=10.70.60.21 service/jellyfin-lan-https --timeout=90s
k -n metallb-system wait --for=jsonpath='{.status.assignedIPv4}'=1 ipaddresspool/vlan60-jellyfin --timeout=90s
k -n media get service jellyfin-lan-https -o json | python3 -c '
import json, sys
s = json.load(sys.stdin)
assert s["spec"]["externalTrafficPolicy"] == "Local"
assert s["spec"]["allocateLoadBalancerNodePorts"] is False
assert len(s["spec"]["ports"]) == 1 and s["spec"]["ports"][0]["port"] == 443
assert not s["spec"]["ports"][0].get("nodePort")
assert s["status"]["loadBalancer"]["ingress"][0]["ip"] == "10.70.60.21"
'
k -n metallb-system get ipaddresspool vlan60-jellyfin -o json | python3 -c '
import json, sys
s = json.load(sys.stdin)["status"]
assert s["assignedIPv4"] == 1 and s["availableIPv4"] == 9, s
'
k -n media delete service jellyfin-lan-https
k -n metallb-system wait --for=jsonpath='{.status.assignedIPv4}'=0 ipaddresspool/vlan60-jellyfin --timeout=90s
k -n metallb-system delete l2advertisement vlan60-jellyfin
echo "Dedicated Jellyfin VIP allocation and release passed; physical L2 remains a production qualification."
