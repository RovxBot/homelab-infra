#!/usr/bin/env bash
# Exercise the staged policies in a throwaway kind cluster with the repository's Cilium chart.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d)
cluster="assurance-$(basename "$work" | tr '[:upper:]' '[:lower:]' | tr -cd '[:alnum:]' | tail -c 10)"
image=python:3.15-alpine@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd
chart=oci://quay.io/cilium/charts/cilium@sha256:b8d600c542c97dc8652429e12487ecce922d73de9785505457a8f653833e75f9
node=kindest/node:v1.34.0@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
trap 'kind delete cluster --name "$cluster" --kubeconfig "$work/kubeconfig"; rm -r "$work"' EXIT
k() { kubectl --kubeconfig "$work/kubeconfig" --context "kind-$cluster" "$@"; }
cat > "$work/kind.yaml" <<'YAML'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
networking:
  disableDefaultCNI: true
  podSubnet: 10.245.0.0/16
YAML
kind create cluster --name "$cluster" --kubeconfig "$work/kubeconfig" --image "$node" --config "$work/kind.yaml"
helm --kubeconfig "$work/kubeconfig" install cilium "$chart" -n kube-system --wait --timeout 5m \
  --set kubeProxyReplacement=false --set policyEnforcementMode=default --set l7Proxy=true \
  --set "tunnelProtocol=${CILIUM_TUNNEL_PROTOCOL:-vxlan}" --set ipam.mode=cluster-pool \
  --set 'ipam.operator.clusterPoolIPv4PodCIDRList={10.245.0.0/16}' --set operator.replicas=1
if ! k -n kube-system rollout status deployment/coredns --timeout=90s; then
  k -n kube-system get events --field-selector type=Warning
  k -n kube-system logs daemonset/cilium --tail=20
  exit 1
fi
k create namespace kyverno
k create namespace zabbix
k -n kyverno create serviceaccount kyverno-policy-assurance
k -n zabbix create serviceaccount zabbix-api-reader

pod() {
  local ns=$1 name=$2 sa=$3 label=$4
  shift 4
  k -n "$ns" run "$name" --image="$image" --restart=Never --labels="$label" \
    --overrides="{\"spec\":{\"serviceAccountName\":\"$sa\",\"automountServiceAccountToken\":false}}" \
    --command -- "$@"
}
pod zabbix server zabbix-api-reader app=zabbix-server python -m http.server 10051
pod zabbix other default app=other python -m http.server 10051
pod zabbix frontend default app=zabbix-frontend sleep 600
pod kyverno assurance kyverno-policy-assurance app.kubernetes.io/name=kyverno-policy-assurance sleep 600
pod kyverno wrong-label kyverno-policy-assurance app=test sleep 600
pod kyverno wrong-account default app.kubernetes.io/name=kyverno-policy-assurance sleep 600
k -n zabbix expose pod server --name=zabbix-server --port=10051
k -n zabbix wait --for=condition=Ready pod --all --timeout=120s
k -n kyverno wait --for=condition=Ready pod --all --timeout=120s
unrelated=$(k -n zabbix get pod other -o jsonpath='{.status.podIP}')
target=zabbix-server.zabbix.svc

probe() {
  k -n "$1" exec "$2" -- python -c '
import socket
import sys
peer = socket.getaddrinfo(sys.argv[1], int(sys.argv[2]), 0, socket.SOCK_STREAM)[0][4]
try:
    with socket.create_connection(peer, timeout=2):
        pass
except (TimeoutError, ConnectionRefusedError):
    sys.exit(4)
' "$3" "$4"
}
denied() {
  local result=0
  probe "$@" || result=$?
  test "$result" -eq 4
}

probe kyverno wrong-label "$target" 10051
probe kyverno wrong-account "$target" 10051
probe kyverno assurance "$unrelated" 10051
k apply -f "$root/infra/kyverno/assurance-zabbix/connectivity.yaml"
# The API policy object and the endpoint's realized BPF policy converge asynchronously.
for _ in {1..12}; do
  if denied kyverno wrong-account "$target" 10051; then
    break
  fi
  sleep 2
done
probe kyverno assurance "$target" 10051
probe kyverno assurance kubernetes.default.svc 443
probe zabbix frontend "$target" 10051
denied kyverno wrong-account "$target" 10051
denied kyverno wrong-label "$target" 10051
denied kyverno assurance "$unrelated" 10051

k delete -f "$root/infra/kyverno/assurance-zabbix/connectivity.yaml"
for _ in {1..12}; do
  if probe kyverno wrong-account "$target" 10051; then
    break
  fi
  sleep 2
done
probe kyverno wrong-account "$target" 10051
probe kyverno assurance "$unrelated" 10051
printf '%s\n' 'Cilium DNS, translated Kubernetes API, sender and frontend paths passed. Wrong identities and unrelated egress denied. Policy removal restored baseline.'
