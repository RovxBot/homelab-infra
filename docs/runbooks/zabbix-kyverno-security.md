# Kyverno security monitoring in Zabbix

- Intended Wiki page: [Zabbix Security Operations](https://github.com/RovxBot/homelab-infra/wiki/Zabbix-Security-Operations)
- Tracking: [Kyverno monitoring #2139](https://github.com/RovxBot/homelab-infra/issues/2139), [approved architecture #2340](https://github.com/RovxBot/homelab-infra/issues/2340), [Zabbix MCP #2472](https://github.com/RovxBot/homelab-infra/issues/2472)
- Status: implemented in the repository. Production import and independent acceptance are pending.

## Signals and ownership

The **Homelab Security - Kyverno** template is an additive extension for the Zabbix 8.0.0 host `cooked-k8s`. Zabbix owns the collection and scheduling warnings below. Kyverno and the independent assurance and reporting jobs remain the sources for policy decisions and exception evidence. Review findings in the authorized source.

| Signal | Collection and interpretation |
| --- | --- |
| Admission requests and denials | Per-Pod cumulative sums of the currently exposed request series. Denials are operational statistics. A single API operation can invoke several webhooks. |
| CEL validating-policy outcomes | Per-Pod cumulative sums for `pass`, `fail`, `warn`, `error` and `skip`. Evaluations and evaluation errors are separate from admission decisions. A zero means zero observed in the populated snapshot for that outcome. |
| Latency | Weighted cumulative mean from paired histogram sums and counts for admission review and individual validating-policy evaluations. Units are seconds. |
| Process and coverage | KSM Pod UID, address, controller ownership, readiness and creation time. Per-Pod Kyverno version and process start constrain response identity. Coverage expects fresh valid snapshots from every discovered ready Pod and enough ready Pods to satisfy the deployment. |
| Reporting integrity | `kyverno_breaker_total{circuit_name="admission reports"}` counts checks. `kyverno_breaker_drops_total` for that circuit counts calls that fail open and skip report creation. `kyverno_events_dropped_total` counts event generator drops. Each absent indicator is displayed as `-1`, including a never-observed drop series. |
| Policy assurance execution | KSM CronJob presence, suspension, creation, last schedule and last successful completion. Status timestamps survive Job TTL. Independent assurance output establishes inventory and exception findings. |

Pinned Kyverno 1.20.0 sources define these semantics. [Admission metrics](https://github.com/kyverno/kyverno/blob/f666af06e9bd310c7e730f1523c0430e90371a89/pkg/metrics/admission.go), [validating-policy metrics](https://github.com/kyverno/kyverno/blob/f666af06e9bd310c7e730f1523c0430e90371a89/pkg/metrics/vpol.go), [breaker metrics](https://github.com/kyverno/kyverno/blob/f666af06e9bd310c7e730f1523c0430e90371a89/pkg/metrics/breaker.go), [breaker behavior](https://github.com/kyverno/kyverno/blob/f666af06e9bd310c7e730f1523c0430e90371a89/pkg/breaker/breaker.go), [admission breaker setup](https://github.com/kyverno/kyverno/blob/f666af06e9bd310c7e730f1523c0430e90371a89/cmd/kyverno/main.go), [event metric](https://github.com/kyverno/kyverno/blob/f666af06e9bd310c7e730f1523c0430e90371a89/pkg/metrics/events.go).

For an operator dashboard, place the three problem types first. Show discovered and desired replica counts, per-Pod coverage and process start beside the latest snapshot timestamp. Use separate panels for denials and evaluation errors. Label totals and latency as cumulative, display the interval confidence, and link the assurance completion timestamp to the independent job evidence.

### Counter continuity and freshness

The interval-confidence item is **unknown**. Each eligible snapshot can describe only the series currently present on its Pod. A new series may already have a nonzero cumulative count. A disappearing series or a reset can hide activity even if the sum increased. Pod replacement changes the item identity. A restart or missed scrape interrupts the coverage baseline. The native calculation has no per-series prior-sample state for over 700–900 labeled policy series per replica, so interval rejection counts, latency percentiles and evaluation or drop rate alarms are deferred. The process comparison in coverage qualifies telemetry availability.

Invalid HTTP responses or missing, malformed and duplicated required rows interrupt snapshot updates. A newly started Pod may need traffic before the admission and validating-policy instruments expose complete series. Last values in Latest data retain their old timestamp during an outage. Use the snapshot timestamp, per-Pod coverage and cluster problems when interpreting them. Requalify the version check and labels before upgrading Kyverno. A valid KSM response establishes scrape freshness. KSM serves informer caches, so if cached objects are suspected, verify informer health and compare the Deployment, ReplicaSets, Pods and CronJob status against authorized Kubernetes reads.

## Collection path and footprint

The profile uses the same TLS kube-state-metrics server and 60-second cadence as the existing cluster profile, with its own resource-filtered poll for Pods, ReplicaSets, Deployments and CronJobs. This keeps the export independently importable with Zabbix's same-template master-item references. The query uses objects already collected by KSM. [KSM resource filtering](https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/pkg/metricshandler/metrics_handler.go), [Zabbix dependent items](https://www.zabbix.com/documentation/8.0/en/manual/config/items/itemtypes/dependent_items).

KSM connects ready Pod UIDs through their controlling ReplicaSets to the `kyverno-admission-controller` Deployment. The template polls each selected address separately over HTTP TCP 8000, with redirects disabled. It accepts IPv4 addresses in the repository's Cilium Pod pool `10.245.0.0/16` and excludes host-network addresses and terminating Pods. KSM's TLS and trusted controller ownership are the discovery trust boundary. The metrics response is unauthenticated, unencrypted and carries no attested Pod UID. The process start is checked against the Pod creation timestamp. Treat data from this path as scoped operational telemetry.

The repository's Kyverno and Zabbix connectivity candidates are outside the production graph. Confirm the real path from the `zabbix-server` Pod using its existing `zabbix-api-reader` identity during independent acceptance. If an active policy blocks this path, record the translated identities and bring a separate reviewed allow rule for that source to the Kyverno admission controller identity on TCP 8000, with the corresponding ingress or egress direction only where enforced. Preserve existing Cilium enforcement, L7 proxy, boundaries and permissions. Stop the import if the network preflight fails.

There are 11 fixed items, one dependent LLD rule and 17 items per discovered UID/address. Two ready replicas yield 45 active profile items and about 0.75 item updates per second, excluding the LLD rule. Four slots cap active items at 79 during a surge. Discovery stops on invalid or oversized input. A retired UID/address is disabled after successful rediscovery and its items expire after one day. A failed KSM poll cannot advance LLD, so previous pollers may continue until valid state returns. Source and coverage freshness still expire. The normalized masters retain compact summaries for one hour, derived items for one day, and no trends. Temporary input is limited to 12 million characters and 16,000 selected samples per scrape. Recheck history, queue, preprocessing CPU and memory at normal load and during rollout before broadening coverage.

## Warning thresholds

These are initial operational settings for the hourly CronJob and two-replica deployment. Review them against measured production cadence and expected rollout behavior.

| Host macro | Default | Purpose |
| --- | --- | --- |
| `{$KYVERNO.MIN.REPLICAS}` | `2` | Minimum desired admission replicas, in addition to the requirement to cover every discovered ready replica. |
| `{$KYVERNO.FRESH}` | `95` seconds | Maximum age of the last sample and maximum gap between adjacent baseline samples. Keep above the 60-second poll and below the expected span of a missed poll. |
| `{$KYVERNO.STALE}` | `3m` | Native no-data timeout for fixed sources and derived coverage checks. Zabbix evaluates no-data conditions periodically. |
| `{$KYVERNO.VOTE.AGE}` | `95s` | Maximum age of a Pod's coverage evaluation when calculating host coverage. |
| `{$KYVERNO.ASSURANCE.MAX.AGE}` | `4500` seconds | Hourly successful completion target plus 15 minutes. |
| `{$KYVERNO.ASSURANCE.RUN.GRACE}` | `420` seconds | Time allowed for the latest scheduled run, including its 180-second active deadline and collection lag. |

The KSM source warning takes precedence when discovery stops updating. Replica coverage warns after three negative evaluations or no coverage data. Recovery requires a stable KSM cohort, three fresh coverage evaluations and three adjacent valid same-process samples per covered Pod. The assurance warning opens on missing, suspended or overdue execution. Recovery requires fresh, corroborated values and a success timestamp at or after the latest scheduled start. A newer run still within its grace window cannot close an open assurance problem using an earlier success.

## Generate and preview

Use a checkout of the reviewed commit with Python 3 and PyYAML available.

```sh
python3 scripts/zabbix/build_kyverno_profile.py --output /tmp/homelab-security-kyverno.yaml
```

1. Before an approved production import, record the existing `cooked-k8s` template links, KSM item identity and cadence, existing discovery and counts. Verify the TLS KSM endpoint and per-Pod HTTP path from the actual Zabbix server. Confirm the resource filter returns Deployment, ReplicaSet, Pod and CronJob samples using existing read permissions. Keep responses private.
2. In **Data collection → Templates → Import**, choose the YAML export. Enable **Create new** and **Update existing** for templates, items, discovery rules and triggers. Use **Create new** only for template groups so an existing shared group keeps its identity. Leave **Delete missing** off for every row. Inspect the preview for only the named template and its objects. Abort on changes to existing monitoring objects.
3. Link the profile to `cooked-k8s` after approval. Keep the existing template links and settings. Check the default TLS URL and any recorded threshold overrides. Review action routing for `scope=security-operations` before enabling notifications.
4. Observe at least three uninterrupted 60-second Pod polls and three coverage evaluations after discovery. Check both UIDs, independent URLs, process start, snapshot timestamps and positive coverage. Compare privately against the existing observer during ordinary traffic. Check that source, coverage and assurance problems match current evidence. Verify that the existing KSM master, monitoring history and template links remain present.
5. Exercise negative and recovery cases in the disposable fixture first. For production acceptance, record an approved or naturally occurring replica replacement, confirm fresh recovery and verify the retained UID keeps its original item history. Compare durable CronJob status with a freshly successful assurance run. Record Zabbix queue depth, preprocessing utilization and history growth at ordinary cadence. Keep the work pending if the only evidence is dashboard readback or cached status.

## Rollback

Export the profile and capture relevant Zabbix event IDs before an approved rollback. Disable the profile's discovery and HTTP collection on `cooked-k8s` if they affect server capacity. For a persistent rollback, unlink **only** the newly added profile using **Unlink** to retain inherited entities and their history, then disable the retained `security.kyverno.*` discovery, items and triggers. Use the captured inventory to check that existing monitoring still polls. Avoid **Unlink and clear** and delete-missing imports. Disable any profile-specific action that was enabled for the trial. A rollback suppresses monitoring by operator choice and does not establish recovery.

## Disposable qualification

```sh
python3 -m unittest discover -s scripts/tests -p 'test_zabbix_kyverno.py'
python3 scripts/tests/fixtures/zabbix/qualify_kyverno.py
```

The fixture imports exact YAML into pinned Zabbix 8.0.0, links it alongside the repository's Kubernetes profile and uses isolated TLS KSM-shaped data and three separate synthetic Pod HTTP endpoints. The runtime tests then use five-second polls and shorter freshness windows. They exercise Zabbix's own parser, LLD, calculated items and problem/recovery events. The fixture deletes its containers, network, temporary database and TLS material on exit. The resource snapshots are spot measurements at accelerated test cadence.

### 13 December 2026 ACDT

The exact YAML export used for native qualification had SHA-256 `1e686d6c18249e7871560bebcb01e8dfc25691e2025dafa153f7ad2a9eae0ccb`. Import and reimport produced 17 prototypes and 45 active items for two replicas with 880 policy result series each. The existing Kubernetes template retained its 36 item IDs and seeded KSM history. At five-second polling, the Zabbix server spot measurements were 197.9 MiB before the profile and 300.1 MiB with both replicas. PostgreSQL measured 160.9 MiB and 170.9 MiB at the same checkpoints.
