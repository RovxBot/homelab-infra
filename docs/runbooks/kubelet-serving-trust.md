# Metal5 kubelet serving trust qualification

- Intended Wiki pages are [Talos Linux](https://github.com/RovxBot/homelab-infra/wiki/Talos-Linux) and, for collector acceptance, [Monitoring and Alerts](https://github.com/RovxBot/homelab-infra/wiki/Monitoring-and-Alerts).
- Tracking issue [#2343](https://github.com/RovxBot/homelab-infra/issues/2343). Related capacity gate [#2341](https://github.com/RovxBot/homelab-infra/issues/2341).
- Status is draft. The suspended metal5 fixture is prepared for review. Disposable runtime and production timing remain unmeasured.

## Target and evidence

For the separate Zabbix pilot through the Kubernetes Metrics API, see the [resource utilisation runbook](zabbix-kubernetes-utilisation.md). The direct kubelet certificate gate below applies to direct collection.

The November 29 metal8 observations and proposed procedure remain historical. The direct-resource source was blocked by serving TLS trust, both automatic approvers failed SAN ownership review, and the disposable v1.13.3 timing trial did not run. The 30/60/120-second window remains a no-go pending measurements. [Source qualification](https://github.com/RovxBot/homelab-infra/pull/2357), [serving trust review](https://github.com/RovxBot/homelab-infra/pull/2358), [recovery evidence](https://github.com/RovxBot/homelab-infra/pull/2359).

The December 19 operator baseline identifies metal5 as a Talos v1.12.8 worker with Kubernetes v1.34.1, a healthy kubelet, anonymous authentication disabled, webhook authentication and authorization enabled, TLS 1.3 minimum, client rotation enabled and serving bootstrap unset. The operator verified all three Talos management endpoints, two Ready Kyverno admission controllers on metal3 and metal5, and five Longhorn replicas on metal5. Reconcile these inputs against a fresh owner-side baseline before any separately approved live window. Keep the exact production InternalIP, Node UID and approved SAN inventory in the protected operator record.

The [canary fixture](../../ops/kubelet-serving-trust/canary) grants its dedicated ServiceAccount only `get nodes/metrics` on metal5 and schedules only on the metal5 hostname. The probe uses the scheduled Pod's `status.hostIP`. Before any future activation, compare the fresh Node UID and addresses to the independent owner inventory and resolve which host IP the downward API will project. Recheck `spec.nodeName`, Node UID and `status.hostIP` when accepting the Job result. Bind the exact CSR to the Node and approved DNS/IP sets, separately match the API-stamped requester username/UID/groups/extra, and compare PKCS#10 signature, key, subject, signer, usages and requested lifetime. Re-fetch the Node and check the same CSR UID, resourceVersion and full spec/status at any future attended approval gate. Node UID and requester UID are distinct. Check the installed leaf against the issued leaf, including trusted chain, validity, server usage and the exact IP SAN. Any drift requires a stop and fresh review.

The Job remains suspended outside production Flux. Its projected API-audience Pod token and CA support strict direct TLS to TCP 10250. Check the accepted TokenReview audience and full CA bundle against the active signer before any future run. The kubelet performs TokenReview and authorization from the node. The Job itself needs only the local kubelet connection. Acceptance requires fresh `/metrics/resource` with `resource_scrape_error=0`, 403 for `/pods` and `/stats/summary`, and 401 for the anonymous request. Check effective authorization denial for other-node metrics, `nodes/proxy`, list, Secrets and CSRs. Require a real other-node 403 only against an independently trusted endpoint. The RBAC subresource covers the kubelet metrics paths.

## Network and admission review

Cilium desired state uses default enforcement, Geneve, legacy host routing and L7 proxying. In the rendered production graph, the three Zabbix Cilium policies select the server, frontend and MCP identities. None select the canary Pod, and the graph contains no Zabbix Kubernetes NetworkPolicy or Cilium clusterwide policy. This repository review found no need to add a network rule. Before any separate activation, inspect effective selectors and observe the actual destination identity on the Pod-to-local-InternalIP:10250 flow. A connection timeout or policy drop supplies no evidence about authorization. [Cilium default enforcement](https://docs.cilium.io/en/stable/security/policy/intro/), [Cilium host identity](https://docs.cilium.io/en/stable/security/policy/layer3/#access-to-from-local-host).

If later evidence shows egress isolation blocks that flow and Cilium identifies the destination as the local host, review a namespace-scoped Cilium policy with both the canary workload label and `io.cilium.k8s.policy.serviceaccount: kubelet-resource-canary` in the endpoint selector and a single `toEntities: [host]` egress rule for TCP 10250. This selects the scheduled node's host identity, including local host-network listeners on that port. Check the possible impact of enabling egress enforcement on that endpoint. Verify the allowed kubelet path, denied remote-node and unrelated-port paths, and rollback in a disposable fixture before proposing a Flux change. Keep node placement and the exact address checks in force. Do not broaden to cluster/remote-node egress, alter Cilium settings, or share another Zabbix identity.

The Zabbix namespace enforces restricted Pod Security v1.34. The Job template carries the owner label, non-root IDs, RuntimeDefault seccomp, dropped capabilities, read-only root filesystem, disabled privilege escalation and only projected/ConfigMap volumes. Offline workload CEL validation covers the rendered canary. Actual admission is a later gate. In an isolated admission fixture, check both the suspended Job and the resulting Pod shape against restricted PSA and the installed Kyverno policies without creating a production Job or adding an exception.

## Disposable Talos v1.12.8 rollback rehearsal

Use an isolated amd64 VM fixture with a control plane and worker, Talos v1.12.8 on both nodes, the exact v1.12.8 CLI and Kubernetes v1.34.1. Provision on a network with no route to production Talos or Kubernetes APIs. Generate fresh credentials, use a unique fixture hostname such as `trust-fixture-worker-1`, and record its own IP, Node UID and CA. Take a clean fixture snapshot for independent trials. Use unprivileged sample workloads and a prequalified Metrics API path with verified TLS. If a representative monitoring path cannot be reproduced, record that limitation and leave its timing gate open. For each run record which Cilium, load, monitoring and storage conditions the fixture reproduces. [Talos v1.12 QEMU setup](https://docs.siderolabs.com/talos/v1.12/platform-specific-installations/local-platforms/qemu), [Talos CLI](https://docs.siderolabs.com/talos/v1.12/reference/cli), [Talos kubelet configuration](https://docs.siderolabs.com/talos/v1.12/reference/configuration/v1alpha1/config#kubelet).

### Stage and dry-run

Use two independently authenticated terminals on the **same fixture operator host** with the same monotonic clock. For each trial set `LAB_DIR` to a new absolute private directory outside the checkout. Put only the fixture credentials in `$LAB_DIR/talosconfig` and `$LAB_DIR/kubeconfig`. Set `LAB_TALOS_CONTEXT`, `LAB_KUBE_CONTEXT`, `LAB_ENDPOINT`, `LAB_IP` and `LAB_NODE_UID` from the isolated fixture inventory. Run from the reviewed repository root with Bash, GNU timeout, jq and Python with PyYAML. Repeat the identity and access checks in the recovery terminal.

```bash
set -euo pipefail
umask 077
: "${LAB_DIR:?}" "${LAB_TALOS_CONTEXT:?}" "${LAB_KUBE_CONTEXT:?}" "${LAB_ENDPOINT:?}" "${LAB_IP:?}" "${LAB_NODE_UID:?}"
lab_node=trust-fixture-worker-1
lab_tl() {
  local deadline="$1"
  shift
  timeout --kill-after=1s "$deadline" talosctl --talosconfig "$LAB_DIR/talosconfig" \
    --context "$LAB_TALOS_CONTEXT" --endpoints "$LAB_ENDPOINT" --nodes "$LAB_IP" "$@"
}
lab_k() {
  timeout --kill-after=1s 5s kubectl --kubeconfig "$LAB_DIR/kubeconfig" \
    --context "$LAB_KUBE_CONTEXT" --request-timeout=4s "$@"
}
lab_tl 5s version
lab_k get node "$lab_node" -o json | jq -e --arg uid "$LAB_NODE_UID" --arg ip "$LAB_IP" '
  .metadata.uid == $uid and .status.nodeInfo.architecture == "amd64" and
  .status.nodeInfo.kubeletVersion == "v1.34.1" and
  any(.status.addresses[]; .type == "InternalIP" and .address == $ip)
'
lab_tl 5s get kubeletspec -o yaml > "$LAB_DIR/kubelet-before.yaml"
lab_tl 5s get machineconfig v1alpha1 -o yaml > "$LAB_DIR/before-resource.yaml"
lab_tl 5s get machineconfig persistent -o yaml > "$LAB_DIR/before-persistent.yaml"
```

Before proceeding, verify the CLI and target version, independently check the management address belongs to that fixture worker, and inspect the effective authentication, authorization, client rotation, TLS minimum, baseline serving behavior and kubelet health. Save the complete unredacted **fixture-only** MachineConfig from the authenticated read, including any auxiliary documents. Talos v1.12.8 reports the MachineConfig as a YAML string in the resource's `spec`. Require matching active and persistent configs before staging. [Talos v1.12.8 MachineConfig resource](https://github.com/siderolabs/talos/blob/v1.12.8/pkg/machinery/resources/config/machine_config.go).

```bash
python3 - "$LAB_DIR" <<'PY'
from pathlib import Path
import sys
import yaml

directory = Path(sys.argv[1])
resource, = yaml.safe_load_all((directory / 'before-resource.yaml').read_text())
persistent, = yaml.safe_load_all((directory / 'before-persistent.yaml').read_text())
raw = resource['spec']
assert isinstance(raw, str) and isinstance(persistent['spec'], str)
configs = list(yaml.safe_load_all(raw))
assert configs == list(yaml.safe_load_all(persistent['spec']))
config, = (doc for doc in configs if doc.get('version') == 'v1alpha1' and 'machine' in doc)
assert config['machine']['type'] == 'worker'
assert 'serverTLSBootstrap' not in config['machine']['kubelet'].get('extraConfig', {})
(directory / 'rollback.yaml').write_text(raw)
PY
talosctl machineconfig patch "$LAB_DIR/rollback.yaml" \
  --patch "@$PWD/ops/kubelet-serving-trust/canary/talos-bootstrap.patch.yaml" \
  --output "$LAB_DIR/candidate.yaml"
python3 - "$LAB_DIR" <<'PY'
from pathlib import Path
import sys
import yaml

directory = Path(sys.argv[1])
expected = list(yaml.safe_load_all((directory / 'rollback.yaml').read_text()))
config, = (doc for doc in expected if doc.get('version') == 'v1alpha1' and 'machine' in doc)
machine = config['machine']
machine['kubelet'].setdefault('extraConfig', {})['serverTLSBootstrap'] = True
candidate = list(yaml.safe_load_all((directory / 'candidate.yaml').read_text()))
updated, = (doc for doc in candidate if doc.get('version') == 'v1alpha1' and 'machine' in doc)
# Talos v1.12.8 omits the zero-value registries mapping when serializing a patch.
if machine.get('registries') == {} and 'registries' not in updated['machine']:
    del machine['registries']
assert candidate == expected
PY
for lab_config in rollback candidate; do
  talosctl validate --config "$LAB_DIR/$lab_config.yaml" --mode metal \
    > "$LAB_DIR/$lab_config-validation.txt" 2>&1
  lab_tl 10s apply-config --mode no-reboot --dry-run --file "$LAB_DIR/$lab_config.yaml" \
    > "$LAB_DIR/$lab_config-dry-run.txt" 2>&1
done
```

Inspect both outputs privately. Rollback dry-run against the baseline should be a no-op. Candidate dry-run must show only `serverTLSBootstrap: true` and no reboot. Re-read the complete baseline immediately before starting and compare it semantically to `rollback.yaml`. Capture Node readiness/pressure, workload readiness/restarts, networking, strictly verified baseline serving behavior or its verified trust failure, and advancing Metrics API timestamps. Establish any native monitoring health signals before timing. Inventory existing CSRs and require a clean pending serving-CSR baseline.

### Run bounded apply and restore trials

1. Use an independent watcher rather than waiting for the apply CLI to finish before observing the cluster. In both terminals define the monotonic marker below. Start the same trial clock before submitting the fixture apply. Record API completion, persisted candidate, effective kubelet config, service recovery, first new CSR, readiness, metrics and monitoring as separate milestones. A healthy apply trial observes the new matching CSR pending and restores with no approval. Stop earlier for unexpected CSR/identity, config or health changes, or by T+30s if the expected pending state cannot be established.
2. Repeat from clean fixture state with an early abort while the request is pending and with an apply timeout or lost response. For the ambiguous-result trial, record whether the server actually received or persisted the request. A command killed before dispatch does not qualify lost-response recovery. The recovery terminal starts the exact complete restore immediately upon abort, regardless of the apply CLI result.
3. Re-read the complete live config and compare it semantically with the saved config, including the absence of `serverTLSBootstrap`. Confirm effective kubelet reconciliation, no reboot, saved serving behavior, the same worker identity, restored workload/network health and at least two advancing fresh Metrics API samples. Check native monitoring recovery where instrumented. Observe long enough to detect a delayed candidate apply overwriting the restore. Treat a restore timeout, late overwrite, unexpected issued certificate, missing required evidence or missed deadline as a failed trial and recover through the fixture console or snapshot. Record an issued or installed cert as a separate outcome because config restoration does not revoke it or guarantee the old leaf.

```bash
lab_mark() {
  python3 -c 'import sys, time; print(sys.argv[1], time.monotonic_ns())' "$1" >> "$LAB_DIR/clock.tsv"
}
```

In the apply terminal, after staging and baseline checks, start the clock and submit the fixture change.

```bash
lab_mark apply-start
if lab_tl 10s apply-config --mode no-reboot --file "$LAB_DIR/candidate.yaml" > "$LAB_DIR/apply.txt" 2>&1; then
  lab_mark apply-returned
else
  lab_mark apply-failed-or-unknown  # Signal the recovery terminal immediately.
fi
```

In the recovery terminal, run the complete restore independently at the stop condition.

```bash
lab_mark restore-start
if lab_tl 10s apply-config --mode no-reboot --file "$LAB_DIR/rollback.yaml" > "$LAB_DIR/restore.txt" 2>&1; then
  lab_mark restore-returned
else
  lab_mark restore-failed-or-unknown
fi
lab_tl 5s get machineconfig v1alpha1 -o yaml > "$LAB_DIR/restored-resource.yaml"
lab_tl 5s get machineconfig persistent -o yaml > "$LAB_DIR/restored-persistent.yaml"
lab_tl 5s get kubeletspec -o yaml > "$LAB_DIR/kubelet-restored.yaml"
python3 - "$LAB_DIR" <<'PY'
from pathlib import Path
import sys
import yaml

directory = Path(sys.argv[1])
expected = list(yaml.safe_load_all((directory / 'rollback.yaml').read_text()))
for name in ('restored-resource.yaml', 'restored-persistent.yaml'):
    resource, = yaml.safe_load_all((directory / name).read_text())
    assert isinstance(resource['spec'], str)
    assert list(yaml.safe_load_all(resource['spec'])) == expected
PY
```

Mark completion only after the independent health, freshness and recovery checks complete.

```bash
lab_mark recovery-verified
```

Repeat under documented idle and representative load from the clean baseline. For every trial retain sanitized version, topology, parity, load, timeout and timing data, including failures and worst-case restore plus recovery. Compare recovery to the 60-second reserve and total time to 120 seconds, including CLI timeouts, watcher cadence and operator handoff. Pre-stage any schedule revision based on measured variation and obtain review before a future window. The historical T+30s actual CSR review and T+60s issuance/install/recovery milestones still require their own qualification. This rehearsal leaves requests pending and provides no evidence for signing, installation, post-issuance restore, renewal or production timing. Tear down the fixture VMs, disks, temporary workloads/RBAC and generated credentials after preserving required sanitized evidence. Verify cleanup before closing the rehearsal.

## Production gates

- Require ChatGPT review and separate owner authorization. The owner prepares the exact complete current metal5 config and rollback, validates the one-field candidate and no-reboot dry-run, checks fresh Node/CSR identity and trust, and verifies independently authenticated recovery from the second terminal. Management endpoint reachability is one part of that recovery preflight.
- Establish the current workloads, Cilium/kube-proxy, Metrics API, Zabbix/Gatus and the full Longhorn placement for affected volumes against #2341. Require three healthy replicas on distinct nodes, no active rebuild and the applicable verified backup/restore evidence. The five reported replicas and Ready admission controllers alone cannot establish safe interruption. Include the metal5 kubelet-restart incident in the [capacity review](https://github.com/RovxBot/homelab-infra/issues/2341).
- If a future authorized production trial misses a cutoff or loses health, stop issuance work and restore the exact pre-staged metal5 config in authenticated no-reboot mode immediately. Verify config, effective kubelet, monitoring and workload/storage recovery within the approved window. A timeout leaves write outcome unknown. If recovery misses the approved limit or the live state drifts, invoke the protected incident procedure. Keep PKI and storage intact. Any later collector activation needs a separate reviewed Flux change with a prepared revert that removes its Job and metrics grant.
- Direct source acceptance, real projected-token rotation, serving renewal, native Zabbix rate/reset and history acceptance, collector resource measurements and build-peak/N-1 evidence remain open. Retain both November approver rejections and existing monitoring until separately qualified.
