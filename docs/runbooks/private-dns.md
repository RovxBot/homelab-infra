# Operate the shared private DNS resolver

- Status **deployed; functional DNS, single-replica eviction, configuration rollout/revert and independent monitoring qualified**. First-consumer DNS, Cilium enforcement, exact-image leakage regression and StackRox native Zabbix ingestion accepted. Direct production query-payload leakage capture remains unverified; MCP migration and transparent forwarding are deferred.
- Tracking issue [#2554](https://github.com/RovxBot/homelab-infra/issues/2554).
- Published Wiki [Private DNS](https://github.com/RovxBot/homelab-infra/wiki/Private-DNS).
- Architecture [Shared private DNS decision](https://github.com/RovxBot/homelab-infra/blob/main/docs/decisions/private-dns.md).

## Onboard a record

1. Confirm the target is an existing ClusterIP Service with Ready endpoints. Use its canonical `<service>.<namespace>.svc.cluster.local.` name. Review the Service port and its application's TLS and authentication requirements with the owner.
2. Add one lowercase, fully qualified `rewrite stop name exact <private-name>. <service-fqdn>.` rule to the [record file](https://github.com/RovxBot/homelab-infra/blob/main/infra/internal-dns/resolver/private-rewrites.conf). Use a unique name under `internal.cooked.beer.`. The qualification rejects duplicates, wildcards, IP literals and arbitrary upstreams. Confirm the exact alias returns the right owner and the same address set as its Service target.
3. If using TLS, issue a cert-manager Certificate for the exact private hostname with the service owner's approved DNS-01 issuer and challenge delegation. Check the public challenge CNAME with the existing public DNS path and check the Certificate's `Ready` condition. Keep public DNS-01 self-checks on their existing resolver path. Serve the issued certificate at the application and verify the chain and hostname through the consumer's private network path. Publicly trusted certificates disclose their SANs in Certificate Transparency. [StackRox certificate and issuer example](https://github.com/RovxBot/homelab-infra/blob/main/infra/stackrox/certificates/certificates.yaml)
4. Review both network paths. Grant UDP/TCP 53 to the resolver for the approved client identity and grant the client's application traffic separately to the target backend and port. Validate a denied identity. Record updates change the immutable ConfigMap name and roll the Deployment. A successful rollout requires both Ready replicas and functional DNS checks.

From a checkout of the proposed revision, with Docker, Kustomize or kubectl, kind 0.30.0, PyYAML and dnspython installed, run:

```sh
python3 -m pip install PyYAML==6.0.3 dnspython==2.8.0
python3 scripts/ci/internal-dns/qualify.py --runtime
bash scripts/ci/internal-dns/admission.sh
```

The 14 December 2026 phase-one checks used the pinned CoreDNS v1.15.0 image and a controlled upstream with synthetic Service, IPv6, reverse and public answers. The pinned runtime checks passed, together with Cilium API schema validation and native restricted admission on kind with a denied control Pod. Repo Checks also applies the repository's workload CEL policies to the resolver render. Cilium Service translation and identity enforcement are production acceptance gates. [Tracking and review evidence](https://github.com/RovxBot/homelab-infra/issues/2554)

## Service IP allocation

The 14 December 2026 read-only check returned the default ServiceCIDR `10.96.0.0/12` and the existing `kube-dns` address `10.96.0.10`. The allocator's static band is the first 256 usable addresses, `10.96.0.1` through `10.96.1.0`. The cluster-wide Service inventory and IPAddress API showed `10.96.0.53` unassigned. Kubernetes can allocate from the static band under pressure, so repeat the collision check immediately before enabling the resolver. Once created, the Service holds the address for its lifetime. [Kubernetes Service IP allocation](https://kubernetes.io/docs/reference/networking/virtual-ips/#ip-address-allocation-tracking)

```sh
kubectl get servicecidrs.networking.k8s.io -o 'custom-columns=NAME:.metadata.name,CIDRS:.spec.cidrs'
kubectl get services -A -o json | jq -r '
  .items[] | select(any(.spec.clusterIPs[]?; . == "10.96.0.53")) |
  .metadata.namespace + "/" + .metadata.name'
kubectl get ipaddresses.networking.k8s.io 10.96.0.53 --ignore-not-found -o name
kubectl -n kube-system get svc kube-dns -o wide
```

Expect both allocation lookups to be empty at first activation. A collision blocks activation. Select another free address in the verified static band through review, then update the Service, fixtures and procedures together. Treat any address change after opt-in as a client migration because a Kubernetes Service's ClusterIP is immutable.

## Activate and qualify the resolver

1. Obtain approval for a resolver-only activation PR. Repeat the IP and upstream checks and capture baseline Flux and kube-dns readiness. The resolver-only enrollment PR adds `../../infra/internal-dns/flux` to `clusters/home/kustomization.yaml` and changes the staging regression to require exactly the two dedicated Flux owners, with no duplicate infrastructure ownership. Render the root, foundation and resolver; review the production diff and require successful Repo Checks.
2. After the approved merge, confirm the foundation and resolver reconcile and every previously Ready Flux Kustomization remains Ready. Confirm the Deployment has two Ready replicas on different hostnames, the PDB allows one disruption while both are healthy, the Service has both endpoints, and the namespace is restricted. Verify Talos kube-dns and the MCP connector still pass their existing health checks.

   ```sh
   flux get kustomizations --all-namespaces
   kubectl -n internal-dns get deployment,pod,pdb,service,endpointslice -o wide
   kubectl get namespace internal-dns --show-labels
   ```

3. Through the activation review, define separate short-lived allowed and denied client identities and restricted test Pods. Temporarily allow DNS from only the approved test service account and labels. Run the query matrix from same-node and cross-node placements against the Service and each resolver Pod IP. Check the observed source and destination Cilium identities for the Service-translated flow, the upstream CoreDNS policy, metrics access, and the denied clients. Use the assigned resolver address for the Service path and each actual Pod address for the direct path.

   ```sh
   resolver=10.96.0.53
   dig @"$resolver" stackrox.internal.cooked.beer. A +noall +comments +answer
   dig @"$resolver" stackrox.internal.cooked.beer. AAAA +tcp +noall +comments +answer
   dig @"$resolver" kubernetes.default.svc.cluster.local. A +tcp
   dig @"$resolver" example.net. A
   dig @"$resolver" unassigned.internal.cooked.beer. A +noall +comments +authority
   dig @"$resolver" kubernetes.default +search
   ```

   Repeat A and AAAA over both transports. Compare with the Service target via `kube-dns`, expecting NODATA for AAAA on IPv4-only Services. Confirm the private query and answer owners match, and ordinary answers agree with kube-dns. Confirm that unmapped names stay local using scoped DNS observation or Cilium flow evidence. Run a Git-owned configuration rollout and revert. In an approved disruption window, verify DNS continues with one replica unavailable and recovers to two. Verify recovery and independent management access before removing the test resources and temporary policy through Git.
4. In separately reviewed monitoring and first-consumer changes, establish Gatus DNS checks against the literal resolver ClusterIP while Gatus keeps its existing default DNS. Configure Zabbix to track resolver replica and endpoint availability, DNS response codes and forward health, with freshness checks and observed alert and recovery. Then opt in only the approved Zabbix server workload using the stable address and its captured search domains and `ndots`. Check search-expanded queries against the current Talos configuration, which terminates names under `cluster.local` locally. Review any additional search domains before opt-in. Verify ordinary DB, Kubernetes API, kube-state-metrics and MCP connectivity and the exact HTTPS hostname with normal TLS checks. Review the Cilium path to Central TCP 8443 and a denied identity. StackRox credentials, monitoring ingestion and the existing recovery and Collector gates follow their respective tracking issues. [StackRox ingestion #2345](https://github.com/RovxBot/homelab-infra/issues/2345)

## Independent monitoring

Gatus retains its default Kubernetes resolver; three cluster-group DNS checks query the literal shared resolver address every minute. The Kubernetes API Service check requires its stable address, the private alias check requires NOERROR and an IPv4-shaped answer without hardcoding the application Service IP, and the reserved negative name requires NXDOMAIN. Reserve `reserved-monitor-nxdomain.internal.cooked.beer.` for negative monitoring; do not onboard it as an application alias. The alias check is availability/answer-shape evidence, not proof that its target address matches Central. The live qualification matrix verifies exact address ownership separately. Gatus v5.34.0 DNS condition syntax is documented in its [pinned example](https://github.com/TwiN/gatus/blob/v5.34.0/config.yaml). Use the existing GitHub alert/recovery thresholds (three failures, two successes). Verify fresh results for all three and existing endpoints before accepting. Qualify alert/recovery with a separately reviewed bounded fixture; do not disrupt production DNS for an alert test. Zabbix replica/endpoint, forward-health and freshness monitoring uses the separately qualified native profile below. Gatus has no resolver override or new persistent components.

## Native EndpointSlice inventory prerequisite

The existing Zabbix kube-state-metrics HelmRelease is extended with the `endpointslices` collector and only the `kubernetes.io/service-name` label for that resource. This lets the future native monitoring template associate slices with the exact `internal-dns` Service without inferring Service ownership from a name prefix. The pinned chart (9.2.0) generates cluster-wide `list` and `watch` on `discovery.k8s.io/endpointslices` for the existing KSM service account; inventory is not namespace-scoped. No changes to the Zabbix API reader, TLS boundary, metrics exposure, collector image, other collectors or existing label/annotation permissions are required. [Pinned chart RBAC](https://github.com/prometheus-community/helm-charts/blob/kube-state-metrics-9.2.0/charts/kube-state-metrics/templates/role.yaml) · [Pinned KSM EndpointSlice metrics](https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/service/endpointslice-metrics.md).

Before merging, review the rendered RBAC delta and verify the only new permission is EndpointSlice list/watch; preserve existing rules and label/annotation restrictions. KSM is currently one replica using `Recreate`, so expect a brief telemetry interruption. This change does not alter resolver workloads or DNS consumers. After the approved merge:

1. Confirm the HelmRelease and KSM Deployment return Ready and existing Kubernetes, Kyverno and infrastructure monitoring histories resume without stale problems. Observe KSM list/watch error counters, CPU, memory and response size against the pre-change baseline.
2. Verify the existing KSM service account can list/watch EndpointSlices, cannot read Secrets or ConfigMaps, and the Zabbix API reader remains limited to health endpoints. Keep transport TLS verification unchanged.
3. From the authorized telemetry path, verify `kube_endpointslice_labels` associates the slice with `internal-dns` using `label_kubernetes_io_service_name`; correlate `kube_endpointslice_endpoints` ready/serving/nonterminating addresses and `kube_endpointslice_ports` against independent Kubernetes EndpointSlice readback. Verify the endpoint resource filter works and no arbitrary labels or annotations are exposed. Treat missing or inconsistent data as unqualified, not zero healthy endpoints.
4. If the rollout, existing monitors or permission contract regresses, revert only the collector/allowlist change through reviewed GitOps and verify the previous telemetry resumes. Do not alter DNS or other KSM permissions.

The owner qualified this prerequisite on 18 December 2026 after [PR #2588](https://github.com/RovxBot/homelab-infra/pull/2588): the exact Service label, two ready/serving/nonterminating IPv4 Pod endpoints and all three expected ports matched independent Kubernetes readback. Both direct CoreDNS metrics URLs responded from the existing Zabbix server. See [live readback](https://github.com/RovxBot/homelab-infra/issues/2554#issuecomment-7836715132). The prerequisite alone does not qualify monitoring or consumer adoption.

## Native Zabbix private DNS profile

**Native runtime qualification and production import accepted on 18 December 2026** ([#2554 evidence](https://github.com/RovxBot/homelab-infra/issues/2554#issuecomment-7837515955)). The additive `Homelab Platform - Private DNS` Zabbix 8.0 export is generated from `scripts/zabbix/build_private_dns_profile.py`. It reuses the existing verified TLS KSM path with a resource filter for Pods, ReplicaSets, Deployments and EndpointSlices. Discovery joins the exact Service label, IPv4 slice, all three named ports, ready/serving/nonterminating Pod target and its controlling Deployment, UID, address and node. Only matched, Ready, non-host-network Pod addresses in the reviewed Cilium pool can be scraped, using literal TCP 9153 and no redirect. A mismatch is unqualified, not an instruction to contact the advertised address. Inventory is capped at four ready targets and no raw labels are retained. Lost identities stop polling immediately after valid discovery and are retained for one day; stale discovery is a separate problem.

The profile has nine host items and nineteen item prototypes (47 active items with two ready replicas). One-minute per-replica HTTP collection normalizes build/process identity, cumulative UDP/TCP and DNS response counters, forward observations and cumulative mean duration, and upstream healthcheck failure, broken-healthcheck, concurrency-reject and panic counters. Optional absent families are marked -1; a missing required singleton/build/process metric or mismatched forward histogram is invalid, not a healthy sample. NXDOMAIN is expected in normal operation. Cumulative counts and lifetime mean are not interval rates; no aggregate counter deltas or error-rate thresholds are invented. The fixed-label forward-breakage, concurrency-reject and panic counter events require adjacent, same-process samples; recovery requires fresh unchanged samples. Collection freshness uses strict three-minute no-data, three adjacent valid samples of the same process per coverage vote, and a consistent stable cohort for recovery. Gatus remains the independent functional DNS check: successfully scraping CoreDNS does not prove DNS resolution succeeds.

Before authorizing import, from the exact reviewed repository revision run the focused contracts and the disposable native fixture on the machine with Docker, OpenSSL, Python and PyYAML. The fixture uses existing pinned Zabbix 8.0.0 images, an internal Docker network, synthetic KSM over TLS and two independent synthetic metrics endpoints, no production credentials or connections. It imports and reimports the exact default YAML first, then accelerates only the disposable copy. It exercises counter events, invalid samples, direct scrape outage, stale source, endpoint loss, UID replacement and recovery; the fixture removes its containers, anonymous volumes and network on exit.

```sh
python3 -m unittest discover -s scripts/tests -p test_zabbix_private_dns.py -v
python3 scripts/tests/fixtures/zabbix/qualify_private_dns.py
python3 scripts/zabbix/build_private_dns_profile.py --output /tmp/zabbix-private-dns.yaml
```

An owner reviews successful CI, native import/reimport and recovery evidence before manually importing the export into the existing Zabbix instance. Import with create/update enabled, **delete missing disabled**; link only to the existing cluster-state host after confirming its identity and recording existing template/item counts, problems and fresh KSM history. Do not change the CA, API reader, DNS settings or unrelated template linkage. Verify nine new host items, both discovered Pod identities (38 active replica items), exact current EndpointSlice addresses, independently fresh direct snapshots, coverage=1 and no new unexpected problems. Compare existing KSM, Kyverno and other monitor ingestion to baseline. Use the isolated fixture for breakage/recovery rather than deliberately disrupting the live resolver. If activation regresses, disable/unlink only the new profile with owner review, preserve existing templates/history and confirm baseline collection; do not remove shared TLS trust or roll back the resolver. Actual alert/recovery qualification, production activation and DNS client adoption remain separate acceptance records.

## First consumer — Zabbix server

**First-consumer DNS, network enforcement and authenticated StackRox health ingestion accepted.** The 18 December 2026 baseline from the existing server showed nameserver `10.96.0.10`, searches `zabbix.svc.cluster.local svc.cluster.local cluster.local` and `ndots:5`. All five existing Service/public lookups succeeded; Central's certificate was Ready with the exact private SAN and expiry 13 March 2027. Flux reached 52/52 Ready at the preceding reviewed revision. The native Zabbix DNS profile (47 supported items with two replicas) was accepted; the isolated pinned Gatus alert/recovery fixture created and recovered all three expected incidents without disturbing its decoy, with native SQLite history and cleanup verified ([#2554 evidence](https://github.com/RovxBot/homelab-infra/issues/2554#issuecomment-7837830745)). This is not a production DNS outage test or a live GitHub notification test.

Only the `zabbix-server` Deployment opts in: `dnsPolicy: None`, the single stable resolver ClusterIP `10.96.0.53`, the captured searches and `ndots:5`. No fallback nameserver, host aliases, Talos DNS edit or other consumer change. The Zabbix Flux owner waits for the internal DNS Kustomization. The existing resolver allow already matches its namespace, app and service account; the exact bounded Central ingress rule is now in the existing StackRox foundation policy for translated TCP 8443. No broader Zabbix candidate policies are enrolled. No StackRox token, template linkage, Collector or backup action is included.

Before the owner merges, review CI, confirm the two resolver replicas and Flux are Ready, and confirm no new policy selects Zabbix server egress (inspect namespace Cilium and Kubernetes policies and clusterwide policy). Stop on drift. The single server uses Recreate: expect a brief monitoring/MCP interruption; neither PostgreSQL nor Central is restarted by this change.

After the approved merge, verify the Zabbix Deployment rollout and Flux readiness. From the **new** server Pod:

```bash
kubectl -n zabbix rollout status deployment/zabbix-server --timeout=5m
kubectl -n zabbix exec deployment/zabbix-server -c server -- cat /etc/resolv.conf
kubectl -n zabbix exec deployment/zabbix-server -c server -- sh -ec '
  for name in zabbix-postgres kubernetes.default.svc zabbix-kube-state-metrics.zabbix.svc central.stackrox.svc.cluster.local git.cooked.beer stackrox.internal.cooked.beer; do
    echo "=== $name ==="
    getent ahostsv4 "$name"
  done
  wget --no-proxy -qO- --timeout=10 --tries=1 --max-redirect=0 https://stackrox.internal.cooked.beer/v1/ping
'
kubectl -n stackrox get svc central -o wide
```

Require the captured search/options plus the single new nameserver, all ordinary lookups and the alias address exactly matching the Central Service, and anonymous HTTPS ping JSON with status `ok` under normal peer/hostname verification. Do not bypass verification, follow redirects or supply a credential. Confirm unchanged database, frontend, Zabbix MCP, independent Gatus DNS history and existing Zabbix KSM, Kyverno and 47 DNS item freshness after the rollout; compare to the two existing baseline problems rather than clearing them. Confirm the exact Central identity/port and denied identity via scoped live datapath evidence; separately correlate private negative-name non-forwarding. Do not enable Hubble or disrupt production to test alerts. Until those evidence gates pass, do not enable the StackRox template/token.

If the Pod fails to start or any existing path regresses, revert this PR through Git (including the added resolver dependency and Central ingress rule); reconcile the existing owners after the owner approves the revert. Verify ordinary kube-dns at `10.96.0.10`, baseline lookups, monitor freshness and existing Central console. Keep the shared resolver, independent monitors and Talos DNS unchanged. The revert triggers a second Recreate rollout.

## First-consumer qualification evidence — 18 December 2026 UTC

PR #2592 deployed the Zabbix resolver opt-in. Both resolver replicas and the new server were Ready; the preserved search list and ndots:5, five baseline lookups, private alias matching Central's Service IP and verified HTTPS /v1/ping succeeded. Flux subsequently returned 52/52 Ready, including after weekly updates at revision 4dd642b34fa850c05bd7093b377685188236155e. Zabbix DNS coverage and both replica votes remained healthy with no new problems in the post-rollout check.

Scoped Cilium verdicts demonstrated authorized Zabbix DNS UDP and metrics TCP, Central translated TCP 8443, and explicit frontend TCP/UDP DNS and Central TCP denials. Both resolver replicas returned NXDOMAIN with authority for an unknown private name. Historical template matches plus upstream NXDOMAIN counts exactly matched total NXDOMAIN on both replicas. Trace output did not expose query payloads; direct production query-level non-leakage is not established.

The owner ran a disposable local fixture with the production image digest sha256:0a9d8c8ddf34347eb59aad9a8784f0710de88d6d112726d11d271f9bc6daca26 and exported configuration SHA256 ad69698e9417ba8a6fadb8e7d0b75396e8da8a5bb6a10152a71e51de3a131beb. Only the upstream destination changed. All 16 tests passed (eight per transport): known alias forwarded only as canonical Service name, unknown A/AAAA/TXT, apex and mixed-case private names returned local NXDOMAIN without upstream queries, ordinary Service and external test names forwarded. Container and network cleanup passed. This is isolated configuration evidence, not production packet capture. The existing Repo Checks runtime fixture includes explicit negative cases and transport-specific upstream positive controls; [Repo Checks passed](https://github.com/RovxBot/homelab-infra/actions/runs/50409561858) and [PR #2602](https://github.com/RovxBot/homelab-infra/pull/2602) was merged. Direct production query-payload leakage capture is still unverified.

No production policy changes or outages were introduced by these tests. The owner subsequently installed a scoped Zabbix Secret text token macro and linked the native StackRox template to `cooked-k8s` (host 10821). Read-only MCP confirmed 12/12 enabled and supported items, zero item errors and five consecutive one-minute samples across all seven dependents (35 retained samples); database, ping and license were reported healthy and version was 5.0.1. The Scanner V4 assessment remained `UNINITIALIZED` and the corresponding informational problem opened correctly (event 891). This qualifies operational ingestion, not workload scanning, actual notification delivery or recovery from a fresh Scanner V4 assessment. [#2345 evidence](https://github.com/RovxBot/homelab-infra/issues/2345#issuecomment-7856593957). MCP resolver migration and transparent forwarding remain separately reviewed future work; no global cutover is authorized. See [#2554](https://github.com/RovxBot/homelab-infra/issues/2554). See [#2554](https://github.com/RovxBot/homelab-infra/issues/2554).

## Monitoring and recovery

| Signal | Check and response |
| --- | --- |
| Probe or endpoint loss | Inspect the Deployment rollout, Pod events, ConfigMap reference and named probe ports. Readiness protects the Service from a failed local process. Check both backends separately. |
| Both probes pass, DNS fails | Compare the resolver Service, each backend and `10.96.0.10`. Inspect upstream endpoint readiness and Cilium drops on UDP and TCP 53. The process readiness and health endpoints can stay green through an upstream outage. Use an independent functional probe that reaches the literal ClusterIP. |
| Known alias returns NXDOMAIN or empty AAAA | Check the live ConfigMap revision and query the canonical Service at kube-dns. Determine whether endpoints or IPv6 addresses exist. An unknown private name should return NXDOMAIN even while upstream DNS is down. |
| SERVFAIL, refusal spikes or a detected loop | Compare direct upstream answers and resolver logs. Check `coredns_dns_responses_total`, `coredns_proxy_healthcheck_failures_total` and `coredns_forward_max_concurrent_rejects_total`. Restore the upstream path or revert any incorrect forward target through Git. Keep the Talos upstream independent. |
| Stale or missing monitor results | Compare the end-to-end DNS check with replica/endpoint and metrics freshness. Use existing management access to check kube-dns and the cluster during a resolver outage. |

For a bad mapping or resolver configuration, revert the offending Git change and reconcile the resolver after the approved rollback merges. The revert restores the content-hashed ConfigMap and rolls the Deployment. Verify both replicas, old answer ownership, UDP/TCP DNS and application paths. Client-side cache entries can persist until their TTL expires. If an opt-in causes regressions, first revert that client's DNS override and verify ordinary Kubernetes DNS plus the consumer's baseline paths. For a full rollback, revert consumer and monitor dependencies first, then remove the resolver Flux object in a reviewed PR. The foundation is retained by its `Orphan` deletion policy. After confirming the resolver inventory is gone and the IP can be released, remove retained policy, identity and namespace through a separate reviewed cleanup. Keep the Talos and MCP resolvers available during recovery.
