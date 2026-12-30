# Kyverno security monitoring in Zabbix

- Intended Wiki page: [Zabbix Security Operations](https://github.com/RovxBot/homelab-infra/wiki/Zabbix-Security-Operations)
- Tracking: [Kyverno monitoring #2139](https://github.com/RovxBot/homelab-infra/issues/2139), [approved architecture #2340](https://github.com/RovxBot/homelab-infra/issues/2340), [Zabbix MCP #2472](https://github.com/RovxBot/homelab-infra/issues/2472)
- Status: per-replica telemetry is deployed. Scheduled assurance delivery was qualified on 14 December. The [#2830](https://github.com/RovxBot/homelab-infra/issues/2830) schedule handback is pending post-merge validation.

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

Production readback for the admission profile recorded 45 supported items, three operational triggers, and separate 60-second histories for both admission replicas. Keep the existing `cooked-k8s` profile, its history and its independent CronJob execution signal. [Production checkpoint on #2139](https://github.com/RovxBot/homelab-infra/issues/2139#issuecomment-7671230319)

## Policy inventory and exception assurance

The existing `kyverno-policy-assurance` CronJob remains the authority for all seven counts. The production overlay runs the collector hourly at minute 25 UTC. The collector preserves the aggregate log and the script's exit status. The one-shot sender receives an aggregate through a Pod-local memory volume. Sender failure is visible in its own log, while the Job outcome continues to convey the collector's result. Use the collector log and Zabbix receipt together for investigation.

KSM remains the source for schedule and last-success timestamps. Native custom resource state metrics would require additional list/watch access to the Kyverno policy and exception CRs, plus CRD list/watch access if absent. It could project fields such as readiness, but reviewed inventory matching and exception owner, reason, issue reference and expiry validation would still need a separate calculation. Exporting those fields as labels would expose them to metrics readers. Authenticated Zabbix sender reuses the completed result, with the existing API list scope and a single bounded trapper item. [KSM v2.21.0 custom resource state metrics](https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/extend/customresourcestate-metrics.md), [Zabbix 8.0 trapper](https://www.zabbix.com/documentation/8.0/en/manual/config/items/itemtypes/trapper)

### Evidence and problem lifecycle

Each completed read publishes one compact version 1 JSON envelope with a UTC Unix observation timestamp, a status and the seven named nonnegative integer counts. A collection failure sends `unknown` with `counts: null`. Counts are capped at 100,000 and the receiver caps the envelope at 512 characters. The sender transmits no policy or exception identities, definitions, expressions, annotations, reasons or issue URLs. The receiver validates shape, count bounds and status consistency before storing the aggregate. It normalizes invalid input to an unknown marker and leaves the last count values available as historical evidence.

| Evidence | Zabbix behavior |
| --- | --- |
| Policy inventory, configuration or readiness differences | Separate Average problems when a current count is positive. |
| Exception inventory, metadata or expiry differences | Separate Average problems when a current count is positive. The source uses UTC dates. The expiry date itself is still valid. |
| Exceptions due for review | A Warning for a current positive count. The source includes expiry today through 14 days ahead. The assurance Job exits successfully for review reminders alone. |
| Missing, unknown, malformed, late or repeated evidence | A separate Warning. Previously opened finding events stay open. Sender acknowledgment means Zabbix accepted the value for processing. |
| Fresh valid recovery | The evidence problem recovers on a qualified observation. Each finding problem also requires a zero for its own category and clear prerequisites. Configuration and readiness recovery require complete policy inventory. Exception metadata recovery requires complete exception inventory. Expiry and review recovery also require valid exception metadata. Expiry cannot clear a review problem. |

The receiver accepts a timestamp no more than five minutes old and only during the same UTC hour. The trigger uses Zabbix history to require exactly one receipt in that hour. It treats additional receipts in the slot as ambiguous, including submissions with changed contents, and continues to do so after a server restart. A previously qualified sample remains current for up to 4,500 seconds across the hour boundary if it is still the latest receipt. A later ambiguous slot must wait for a qualified observation in a subsequent slot. Use one scheduled submission per hour with no sender retry or manual backfill. Old replays are rejected, even during a delivery gap. A first timely receipt from the authorized source is trusted. Anyone who controls that source and its PSK and can make a new submission can forge a new observation. Keep the Zabbix server process on UTC and its clock synchronized with the Kubernetes nodes. Keep trapper history above two hours, including any global housekeeping override. [Zabbix history and no-data functions](https://www.zabbix.com/documentation/8.0/en/manual/config/triggers/expression/history)

Use the **Kyverno assurance evidence is unavailable** problem and the UTC observation timestamp alongside the seven counts in Latest data. During startup and the native no-data grace period, require a first fresh observation before treating any count as current. A quiet Problems view by itself establishes no policy state. When the evidence problem is open, consult the independent job and authorized policy evidence for current findings. Exception expiry and remediation reviews remain subject to the existing approval path.

### Hourly schedule handback

On 30 December Homelab MCP showed Kyverno chart 3.10.0 Ready, with the admission
controller at 2/2 and the other three controllers at 1/1. Flux
`infrastructure` and `kyverno-policies` were Ready at `ca1ef92f`. The live
assurance CronJob was suspended with the pre-#2492 image. Zabbix reported
current admission coverage, an overdue assurance schedule and stale evidence.
The last assurance receipt was on 28 December at 05:25 UTC with four expired
exceptions and zero other findings.

After merge, use an authorized read-only shell to check the Flux revision, both
affected CronJobs and the exact per-resource reconciliation label or annotation.

```sh
flux get kustomizations -n flux-system
kubectl -n kyverno get cronjob kyverno-policy-assurance kyverno-github-issue-sync --ignore-not-found -o json |
  jq '.items[] | {name: .metadata.name,
    reconcileLabel: .metadata.labels["kustomize.toolkit.fluxcd.io/reconcile"],
    reconcileAnnotation: .metadata.annotations["kustomize.toolkit.fluxcd.io/reconcile"],
    suspend: .spec.suspend, schedule: .spec.schedule, zone: .spec.timeZone,
    startDeadline: .spec.startingDeadlineSeconds, lastSuccess: .status.lastSuccessfulTime,
    images: [.spec.jobTemplate.spec.template.spec.containers[].image]}'
```

Expect assurance enabled at `25 * * * *`, `Etc/UTC`, with a 120-second
starting deadline and the #2492 collector digest. Expect the retired GitHub
sync to be pruned. Homelab MCP does not expose resource reconciliation
annotations. If either resource still carries a `disabled` hold, use the
existing #2830 handback procedure for that named resource after owner approval.
Verify the next ordinary slot, with no manual Job or replay. Compare the
collector counts privately with one fresh Zabbix `security.kyverno.assurance.snapshot`
receipt, check both container outcomes, and verify the schedule and evidence
problems recover on their native conditions.

```sh
kubectl -n kyverno get jobs --sort-by=.metadata.creationTimestamp
# Use the newest ordinary assurance Job's name in place of JOB.
kubectl -n kyverno logs job/JOB -c assurance
kubectl -n kyverno logs job/JOB -c sender
kubectl get --raw /api/v1/namespaces/homepage/services/http:pod-report:http/proxy/security-reporting-health.json |
  jq '{observedAt, kyvernoControllers, kyvernoAssurance}'
kubectl get --raw /api/v1/namespaces/monitoring/services/http:gatus:http/proxy/api/v1/endpoints/statuses |
  jq '.[] | select(.group == "cluster" and
    (.name == "kyverno-controller-health" or .name == "kyverno-policy-assurance")) |
    {name, latest: (.results // [] | max_by(.timestamp))}'
```

Gatus checks controller availability and the latest ordinary assurance Job
through Pod Report. Zabbix keeps the independent schedule and receipt freshness
signals. Verify a fresh healthy sample for each Gatus endpoint. The retired
Gatus alert in #2630 keeps its historical disposition. Cluster health #2619
still requires sustained recovery on its own endpoint.

### Original import and credential provisioning

PR #2540 prepared the template, CronJob overlay and connectivity policies. PR #2549 activated the overlay and the dedicated encrypted Secret with existing `sops-age` decryption on `kyverno-policies`. The original provisioning procedure below is retained for rebuilds under the existing approval process. Verify the first ordinary hourly receipt after provisioning.

1. Generate and preview the dedicated native export. Use the existing template group and enable create/update for templates, items and triggers. Leave **Delete missing** off. Confirm that the preview is limited to **Homelab Security - Kyverno Policy Assurance** and that no host or credential is imported.
2. Create the private host `homelab-kyverno-assurance` in an existing security operations host group with appropriate visibility. Monitor it directly by the Zabbix server and link only the new template. It needs no agent interface. In the host's **Encryption** tab, set **Connections from host** to **PSK** only. The sender needs no Zabbix user, API token, agent, proxy or new listener. Check notification routing for the `security-operations` scope and the advisory/finding signal tags before enabling notifications for this host. [Zabbix PSK setup](https://www.zabbix.com/documentation/8.0/en/manual/security/using_pre_shared_keys), [Zabbix sender](https://www.zabbix.com/documentation/8.0/en/manpages/zabbix_sender)
3. After credential provisioning is approved, generate a dedicated 32-byte random PSK as 64 hexadecimal characters, with a unique PSK identity. Provision them on this host only. Deliver the same values as the `identity` and `key` keys of `kyverno-policy-assurance-zabbix-sender` in namespace `kyverno`, using the reviewed SOPS/Flux process. Keep them out of the export, issue logs and command history. The sender alone mounts this Secret. The collector alone receives the Pod-bound Kubernetes API token. Missing credentials allow the independent job to run and produce a sender diagnostic. Coordinate rotation outside the scheduled run, then verify the next scheduled receipt with the new identity and key.
4. Verify the actual source address that the Zabbix server sees for a normal ClusterIP connection. Set `{$KYVERNO.ASSURANCE.SENDER.SOURCE}` on the dedicated host to the smallest stable observed Pod source range, considering node placement. The template's loopback default blocks the normal remote sender until this is configured. Avoid broad or translated shared ranges that cannot serve as an independent check. The Cilium ingress requires the Kyverno namespace, workload label and assurance service account. It also retains the native frontend and local host connection paths. Other callers on those paths still need the dedicated PSK and must match the trapper allowlist to submit this key. Treat authority to create Pods using the assurance service account or mount its Secret as part of the trusted deployment boundary.
5. In a separate reviewed Flux PR, replace the `../kyverno/automation` resource reference in `infra/kyverno-policies/kustomization.yaml` with `../kyverno/assurance-zabbix`. Include the approved encrypted Secret through the existing decryption path. Render the entire affected root and confirm it still owns a single CronJob, with the same schedule, deadlines and list-only RBAC. Review effective Cilium ingress and egress from the actual endpoints, including the translated Kubernetes API path. Check that DNS, Kubernetes API collection, the native frontend and existing acquisition remain healthy. Confirm an unrelated identity cannot reach TCP 10051 and only the expected authorized sender can ingest the assurance key. The disposable tests qualify these layers independently. Verify the actual Pod placements and address translation before production acceptance.
6. Observe ordinary hourly runs, compare each aggregate privately against a matching independent Job log, and verify the 45 existing monitoring items still collect with their original IDs and history. Validate delayed/missing delivery and genuine recovery against naturally occurring evidence or a separately approved canary. Review the three existing admission problems and the eight new evidence/finding problems. Record resource and queue measurements before enabling notifications.

```sh
python3 scripts/zabbix/build_kyverno_assurance_profile.py --output /tmp/homelab-kyverno-assurance.yaml
kubectl kustomize infra/kyverno/assurance-zabbix > /tmp/kyverno-assurance-candidate.yaml
```

### Resource impact and rollback

The second container uses the official Alpine Zabbix 8.0.0 image for its bundled sender. It requests 5 millicores and 16 MiB, with limits of 50 millicores and 32 MiB. The memory spool is capped at 1 MiB. It waits at most 150 seconds for the collector and uses a five-second sender timeout within the existing 180-second Job deadline. A successful delivery uses one TLS connection. The Zabbix profile adds one trapper, eight dependent items and eight triggers. At hourly cadence it stores up to 216 item values per day, around 1,512 retained values over seven days, with trends off. It adds no permanent process, database, polling interval or persistent Kubernetes storage.

For rollback, disable the dedicated Zabbix host and any profile-specific actions, retaining item history and event IDs. Allow any in-flight Job to finish, then revert the activation PR to restore the existing automation base and prune the staged policies and configuration. Remove the staged Secret through the approved GitOps path after its last consumer exits and revoke its use on the disabled host. Verify the standalone job's next scheduled run, frontend connectivity and continued collection on `cooked-k8s`. Keep the dedicated host disabled if retaining historical evidence. This preserves an operator record of outstanding finding problems.

### Disposable assurance qualification

```sh
python3 -m unittest discover -s scripts/ci/tests -p 'test_kyverno_policy_assurance.py'
python3 -m unittest discover -s scripts/tests -p 'test_zabbix_kyverno_assurance.py'
python3 scripts/tests/fixtures/zabbix/qualify_kyverno_assurance.py
bash scripts/tests/fixtures/zabbix/qualify_kyverno_assurance_cilium.sh
```

The native fixture needs Docker, Python and PyYAML. It imports the exact generated template into the repository's pinned Zabbix 8.0.0 server, frontend and temporary PostgreSQL, then uses the pinned production candidate sender command and ephemeral PSKs. The fixture repeats time-dependent tests with a one-minute slot and a 75-second freshness window. The network fixture uses kind, kubectl and Helm to exercise the staged policy on the repository's pinned Cilium chart, with synthetic workloads on a disposable cluster. Both fixtures use isolated synthetic data and dispose of their workloads and local credentials.

### Assurance evidence from 13 December 2026 ACDT

The staged and production renders have the same assurance script, service account and RBAC. The production render contains only the original assurance container. The existing 45-item telemetry export retains SHA-256 `1e686d6c18249e7871560bebcb01e8dfc25691e2025dafa153f7ad2a9eae0ccb`.

Zabbix 8.0.0 imported and reimported the exact template export with SHA-256 `05fc12647bba0633cfa4db1557767fe6a2743ebccd87b179a713712cac26c68d`. The pinned sender opened an advisory using a valid PSK. It rejected plaintext and incorrect credentials, and the trapper rejected a different source address using the correct PSK. The native event checks covered same-slot replay after a server restart, missing delivery, invalid and future observations, stale replay, retention of open findings through inventory gaps, and fresh recovery. The disposable server and PostgreSQL spot measurements were 198.5 MiB and 168.6 MiB after the accelerated tests. These are fixture totals. The fixture removed its containers, network, database and test PSKs.

Cilium 1.19.6 in kind allowed the assurance identity to resolve DNS, reach the translated Kubernetes API on TCP 6443 and reach the Zabbix Service on TCP 10051. The existing frontend path passed. A wrong service account, a wrong workload label and unrelated egress were denied. Removing both policies restored the baseline. The local Docker kernel rejected Geneve device creation, so the successful disposable test used VXLAN. The same fixture accepts `CILIUM_TUNNEL_PROTOCOL=geneve` on a compatible kernel. Production Geneve paths and observed source addresses require separate acceptance. The temporary clusters were removed.
