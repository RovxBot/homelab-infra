# Kubernetes resource utilisation in Zabbix

- Intended Wiki page is [Monitoring and Alerts](https://github.com/RovxBot/homelab-infra/wiki/Monitoring-and-Alerts).
- Tracking issue [#2341](https://github.com/RovxBot/homelab-infra/issues/2341). Previous profile and source qualification [#2343](https://github.com/RovxBot/homelab-infra/issues/2343).
- Status is draft. The owner supplied a read-only baseline with fresh node metrics for eight nodes and available Pod/container metrics. Native import, server activation and production acceptance are pending.

## Readings and coverage

Use **Monitoring → Latest data**, host `cooked-k8s`, and the item tag `component: actual-usage`. Graph numeric items from history when investigating gaps. Check **Last check** and the coverage items before using a last value. Existing CPU/memory requests, limits and allocatable readings are inventory and reservation figures.

| Scope | Actual CPU and memory | Utilisation denominator |
| --- | --- | --- |
| Cluster | Sum of all eight node samples, including system usage | Sum of cluster allocatable resources |
| Node | NodeMetrics CPU in cores and memory working set in bytes | That node's allocatable resources |
| Namespace | Sum of complete Pod container samples in the namespace | Share of cluster allocatable resources |
| Logical workload | Sum of complete Pod container samples for the controlling workload within its namespace | Share of cluster allocatable resources |

CPU is averaged over the source window. Memory is working set. Node and cluster percentages can exceed 100% because usage includes system consumption and the denominator is allocatable. Namespace and workload percentages measure their share of cluster allocatable, independent of workload requests, limits or quotas. Node totals include activity outside the attributed Pod totals. The Metrics Server maintainers recommend its data for autoscaling. Use this pilot for sampled operational visibility. The 30-second source resolution and 60-second poll can miss short spikes and short-lived jobs. Capacity and N-1 qualification remain under #2341. [Metrics API](https://kubernetes.io/docs/reference/external-api/metrics.v1beta1/) · [Kubernetes quantities](https://kubernetes.io/docs/reference/kubernetes-api/definitions/quantity-resource/) · [Metrics Server v0.9.2 use cases](https://github.com/kubernetes-sigs/metrics-server/tree/v0.9.2#use-cases)

The collector checks list version, kind, completeness, unique identities, quantity units, UTC timestamps and the reported CPU window before making each reading available. A sample may be at most 90 seconds old, up to five seconds ahead of the Zabbix server clock, and have a positive window of up to 90 seconds. The window must begin after or at creation of the current node/Pod and the start of each reported container. Running regular and init containers must match the actual metric names exactly. An extra container without matching inventory, such as an ephemeral container, makes the Pod reading incomplete. Running terminating Pods still count. Completed Pods and unscheduled Pending Pods are outside this cohort. Scheduled Pending Pods enter coverage and may legitimately have a gap. An idle namespace has no usage sample.

The namespace/workload join uses Pod namespace, name and KSM UID internally. Metrics Server identifies the Pod by name and namespace, so the creation and start time checks protect against joining old samples after replacement. KSM parent ownership is joined by namespace and owner name, with no parent UID on the exported relationship. ReplicaSet and Job parent links produce Deployment and CronJob totals. A standalone controller retains its own kind/name. Unowned Pods use the Pod UID. Check incomplete attribution and cache timing during rollouts or object replacement. If a Pod metric has no matching inventory or a Pod owner cannot be resolved, the affected rollups are suppressed. Namespace totals can still be valid when only owner attribution is missing. [KSM Pod inventory](https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/workload/pod-metrics.md) · [KSM Job inventory](https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/workload/job-metrics.md)

A missing, malformed, stale or partial usage sample leaves a history gap. Coverage records 0 for incomplete or idle scopes and 1 for complete scopes during successful snapshot processing. A missing allocatable value suppresses the affected percentages while preserving independently valid usage. The cluster aggregate requires exactly eight inventoried nodes and a complete set of matching samples. A complete measured zero is valid. The health item plus missing-node, missing-Pod, unmatched-Pod and unattributed-Pod counts distinguish source/coverage loss from low usage. The opt-in warning opens after five minutes without health data or three consecutive unhealthy samples and recovers after three fresh healthy samples.

## Transport review

The existing Zabbix 8.0 server runs one external check per minute. It makes parallel `LIST` requests to `https://kubernetes.default.svc/apis/metrics.k8s.io/v1beta1/nodes` and `/pods` under the same API group. The server already uses `zabbix/zabbix-api-reader` for `/livez` and `/readyz`. The new role rule grants exactly `list` on `metrics.k8s.io` nodes and pods, cluster-wide. The check opens the rotating Pod-bound token and API CA files each time. It uses a mode-0600 Wget configuration in the existing memory-backed scratch volume, with hostname and CA verification, no proxy and no redirects. No token is stored in Zabbix or sent to kube-state-metrics. Responses are bounded and kept out of database history. [Zabbix external checks](https://www.zabbix.com/documentation/8.0/en/manual/config/items/itemtypes/external)

The additional request uses the existing private, CA-verified kube-state-metrics Service on TCP 8080. It filters by resource type and projects the inventory used to detect missing Pod/container samples, resolve owners and align allocatable capacity with the numerator in the same Zabbix poll. Zabbix keeps its existing separate scrape for inventory items. The new API requests use the existing Kubernetes Service path, translated from 443 to API server TCP 6443. The Zabbix connectivity candidates already describe these two paths and remain outside Flux. Confirm effective Cilium policies and translated flows in acceptance. The change needs neither direct egress to Metrics Server or the kubelets nor additional core Kubernetes RBAC. [Zabbix connectivity candidates](../../infra/zabbix/policies/monitoring.yaml) · [KSM resource filtering](https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/README.md#resource-filtering)

The pinned server image's GNU Wget requires a regular configuration file. The collector gives the KSM request a separate empty mode-0600 file in the private request directory and removes it with the other request files on exit. The observed 2,050,204-byte KSM transfer streams through the filter. The 256 KiB file limit applies to the retained inventory. Measure the filtered byte count during acceptance to confirm production headroom. [Collector follow-up tracking](https://github.com/RovxBot/homelab-infra/issues/2341)

Metrics Server's Deployment uses `--kubelet-insecure-tls`. The registered APIService has `insecureSkipTLSVerify: true`. These settings leave the kubelet server hop and the API aggregator-to-Metrics Server hop without server identity verification. The Zabbix client verifies the Kubernetes API endpoint only. Treat this inherited source integrity limitation as an explicit owner acceptance gate for this pilot. [Pinned Metrics Server configuration](../../infra/metrics-server/components.yaml) · [Direct kubelet serving trust](kubelet-serving-trust.md)

## Import and acceptance

1. Obtain owner approval for the GitOps rollout and the separate Zabbix import. Record the installed cluster template UUID, relevant item IDs and last history clocks, host linkage, existing preprocessed state and API health, and baseline DB and Zabbix queue rates. Export the current cluster template with its manual changes. Review the only new API permissions and the bounded server script. Let Flux reconcile the reviewed revision and confirm the hashed ConfigMap mount, server readiness after its single-replica restart, API health and existing inventory recovery. This rollout makes the collection executable. The initial Zabbix import leaves its poll disabled.
2. Generate and preview the native import on the owner workstation from the reviewed revision. The pinned source is hash-checked by the builder. Include `--stackrox` when the existing cluster profile includes the StackRox enrollment items. Confirm the preview preserves installed IDs, existing host links and independently managed monitoring. Stop on unrelated changes or a template UUID mismatch.

   ```bash
   work=$(mktemp -d)
   gzip -dc scripts/tests/fixtures/zabbix/template_kubernetes_cluster-8.0.0.yaml.gz > "$work/source.yaml"
   python3 scripts/zabbix/build_kubernetes_profile.py --utilisation \
     --source "$work/source.yaml" --output "$work/profile.yaml" --report "$work/changes.json"
   sha256sum "$work/profile.yaml"
   ```

3. In **Data collection → Templates → Import**, use `profile.yaml`, select **Update existing** and **Create new** for the applicable configuration, and leave every **Delete missing** option off. Review the preview and import into the existing template. Verify the four cluster and four namespace usage/percentage definitions retain their UUIDs and inherited IDs. Node usage lives on the existing cluster host with node discovery. The vendor exporter-based node definitions and Deployment-only discovery keep their preexisting settings. Logical workload discovery includes Deployments and other controllers under one identity per logical workload. Do not unlink templates or create another host. Preview a repeat import before activation to check deduplication. For subsequent reimports the generated master and coverage trigger are disabled by default. Plan to restore the approved enable state after readback.
4. Verify the server service account's effective `list` access for Metrics API nodes and all-namespace pods. Check denial for `get` and `watch` on Metrics API objects, core pods/nodes, Secrets and `nodes/proxy`. From the existing server path, verify both API lists and the filtered inventory over strict TLS. Verify rejection of the wrong CA or hostname using an approved client check that does not send the production token. Verify the API health checks and original KSM scrape still work, including after a projected-token rotation. Keep token values and raw responses out of evidence.
   An owner with impersonation rights can check effective authorization using the following commands with the approved Kubernetes context. The first two results must be `yes` and the rest must be `no`.

   ```bash
   zabbix_can_i() {
     kubectl auth can-i --as=system:serviceaccount:zabbix:zabbix-api-reader \
       --as-group=system:authenticated --as-group=system:serviceaccounts \
       --as-group=system:serviceaccounts:zabbix "$@"
   }
   zabbix_can_i list nodes.metrics.k8s.io
   zabbix_can_i list pods.metrics.k8s.io --all-namespaces
   zabbix_can_i get nodes.metrics.k8s.io
   zabbix_can_i watch pods.metrics.k8s.io --all-namespaces
   zabbix_can_i list nodes
   zabbix_can_i list pods --all-namespaces
   zabbix_can_i get secrets -n zabbix
   zabbix_can_i get nodes --subresource=proxy
   ```

5. Enable only `kube.metrics.snapshot` on the cluster template. Check advancing results for at least three consecutive one-minute samples, eight node rows, cluster totals, a namespace, a Deployment and a non-Deployment workload. Compare source timestamps, CPU cores, working set bytes, allocatable and calculated percentages with near-simultaneous Diagnostics samples. Use the same inventory and explain source-window and scrape-time differences. Check any expected gaps around Pod starts, completed jobs and restarts. Verify a bad/partial snapshot with the offline inputs or native preprocessing test UI and confirm dependent values are discarded. Do not induce a production source outage. Enable the coverage warning only after accepting the sample and notification behavior. Keep the inherited CPU/memory threshold triggers disabled during the pilot.
6. Record fresh sample and coverage counts, observed API/KSM response sizes and latency, Zabbix poller and preprocessing utilization, queue, DB growth and retained history. Compare Zabbix and database resource use with the prior baseline across representative normal and game-build windows. Confirm existing items continue advancing. Disable the pilot if it causes sustained queueing, repeated timeout/size failures, unexplained missing coverage or growth above the agreed budget.

## Polling and storage estimate

At the historical cohort of eight nodes, 26 namespaces and 101 logical workloads, budget **685 active numeric series** (four readings and one coverage item per scope, five more diagnostic items). Four cluster and 104 namespace series already have item definitions and are re-enabled. The remaining **577 numeric series** are new at that cohort, plus one external master and two discovery rules. Dynamic workload count and lost-item retention affect installed item count. Node and workload identities are disabled on a valid discovery that omits them and deleted after 100 days by Zabbix housekeeping.

Two Metrics API requests per minute add 120 requests/hour and the inventory adds 60 HTTPS requests/hour to the existing KSM service. There are at most three concurrent requests for a poll. The poll has a 12-second deadline and no retries. Plan for response and preprocessing costs of a full PodMetrics list plus filtered inventory; compare actual sizes/latency at activation. The 4 MiB scratch is memory-backed and the master stores no response history. No Pod or container history series are created. [Historical cohort and disposable DB cost evidence](../../infra/zabbix/evidence/2026-11-29-resource-utilisation-wiki.patch)

In an offline Duktape run at that cohort with 172 Pods and 201 containers, the snapshot included about 1.3 kB of node metrics, 39 kB of Pod metrics and 121 kB of filtered inventory. Preprocessing took about 51 ms on the workstation. These synthetic inputs omit ordinary production metadata and the discarded KSM series, so they do not establish live transfer size or end-to-end latency.

At full coverage, 685 values/minute is about 11.4 values/sec or 986,400 history rows/day. Seven days of history at a planning rate of 100 bytes/row including indexes is about **0.64 GiB retained** (94 MiB/day of inserts). The 544 actual/percentage series could add 544 hourly trend rows/hour, about **0.18 GiB** over 90 days at 160 bytes/row. This budgets about **0.82 GiB** for retained rows. Check global retention overrides, WAL, bloat, backups, existing data and storage replica overhead separately. These are estimates, pending measurement on the existing server.

## Rollback

Disable the coverage trigger and `kube.metrics.snapshot` in Zabbix. Verify new usage timestamps stop and existing state and API checks keep advancing. Keep history and item identities. If rolling back the profile definitions, preview the owner's pre-import export with **Delete missing** off and keep the pilot master and trigger disabled. Then revert the focused GitOps change through a reviewed PR to remove the metrics list grant and script entry point and restore the prior scratch bound. Verify Flux has reconciled the revert, the server is Ready, the service account no longer has either Metrics API list permission and the original health and inventory histories advance. No DB restore or template unlink-and-clear is required.
