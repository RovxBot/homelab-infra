# StackRox detection and recovery

Proposed Wiki page **StackRox detection and recovery** · [#2344](https://github.com/RovxBot/homelab-infra/issues/2344) · [#2345](https://github.com/RovxBot/homelab-infra/issues/2345) · [#2341](https://github.com/RovxBot/homelab-infra/issues/2341)

**Status — Central and Scanner V4 deployed. Native Zabbix health and its private network path are staged for review. SecuredCluster remains inactive.** [Merged PR #2473](https://github.com/RovxBot/homelab-infra/pull/2473) contains the [delivery inputs](https://github.com/RovxBot/homelab-infra/tree/qualification/2344-stackrox-5-0-1/infra/stackrox). Foundation live-object checks passed; operator 5.0.1 installed and Ready on metal5, with zero restarts at 06:09 UTC on 13 December 2026. Exact live RBAC and CRD readback remains an owner gate. All three claims are Bound and healthy; owner verified three distinct running replicas per claim on metal5/6/7 extra disks. On 14 December 2026, all 50 Flux Kustomizations were Ready following [#2550](https://github.com/RovxBot/homelab-infra/pull/2550). The owner confirmed native Entra sign-in via the Access-protected console. SecuredCluster, runtime and restore acceptance remain separately gated. Snapshot cleanup is complete; the owner approved foundation-only enrollment on 13 December 2026. Runtime deployment and privileges remain separately gated.

## What the 2026-12-13 offline render established

The [5.0.1 source](https://github.com/stackrox/stackrox/tree/082610631e11bef530bb3fb2b5d8bae7fe54ce51/operator/internal) has an unsigned release tag. The [operator chart](https://raw.githubusercontent.com/stackrox/helm-charts/7423ec42c6f0fe0751045d84300c7a0b326df277/opensource/stackrox-operator-5.0.1.tgz) SHA256 is `e3dcf364c24709fb90b8d32ad873771b01d145d49e1ed16d26451f9ec57654e6`. Flux uses that fixed repository revision and chart version. The manager and five related image references pin Quay manifest digests with linux/amd64 entries. Review all six together on upgrade, including the Collector admission pins.

Helm 3.19 rendered the operator and the corresponding 500.0.1 service charts for Kubernetes 1.34.1. The offline simulation used the pinned operator base values, translated CR settings, operator install mode, no legacy PSP API, a public CA for rendering only, and the upstream overlay library at 13b5b47fd812. It did not run the operator. Both CRs validated against the chart CRDs. The final simulation excluded the Helm-only effective-name Secret. All 81 native resources passed strict kubeconform validation. Flux, cert-manager, Cilium and Kyverno schemas passed. A static RBAC comparison covered chart object creation, reads, updates, patches and delegated rules. All 129 CEL evaluations matched expectations. The Kubernetes 1.34.1 Pod Security evaluator accepted the ten Deployment templates at restricted and rejected only the Collector DaemonSet. Repeat the render and admission review on any change to pins, overlays or resources.

| Regular containers per pod | Pods | CPU request / limit (m) | Memory request / limit (MiB) |
| --- | ---: | ---: | ---: |
| Operator manager | 1 | 100 / 200 | 200 / 1024 |
| Central | 1 | 1000 / 2000 | 3072 / 6144 |
| Central DB + cert-watcher | 1 | 1510 / 3250 | 4112 / 8224 |
| Central worker | 1 | 250 / 1000 | 1024 / 2048 |
| Config controller | 1 | 50 / 250 | 128 / 256 |
| Scanner V4 indexer | 1 | 750 / 2000 | 1024 / 3072 |
| Scanner V4 matcher | 1 | 500 / 1000 | 1536 / 3072 |
| Scanner V4 DB + cert-watcher | 1 | 510 / 1750 | 2064 / 4128 |
| Sensor | 1 | 750 / 2000 | 2048 / 4096 |
| Admission control | 1 | 50 / 250 | 128 / 512 |
| Collector + compliance per node | 8 | 60 / 1250 | 384 / 1536 |
| **Steady total** | **18** | **5950 / 23700** | **18408 / 44864** |

Each watcher adds 10m/16Mi with 250m/32Mi limits. Each DB init uses its main container's budget. Sensor's CRS init requests 400m/200Mi and allows 1000m/1Gi. The regular sums dominate each sequential init. Collector requests 50m/320Mi and compliance 10m/64Mi. The CR retains the proposed nodeInventory settings, but 5.0.1 emits no separate container. FAM is disabled. Stop on additional containers, replicas or HPAs.

Requests fall by 210m and 792Mi from the estimate. Applying that delta to the supplied conservative N-1 remainder gives about 4.458 CPU and 9.52 GiB before discretionary builds. The supplied baseline plus this render is 23.192 CPU and about 55.55 GiB. These are aggregate requests. Prove actual placement, taints, transient update overlap, peak scanner imports and build reserve before acceptance. Keep build quotas unchanged.

**Owner-approved initial storage budget (13 December 2026).** The [operator PVC reconciler](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/operator/internal/central/extensions/reconcile_pvc.go) derives `central-db-backup` at twice the size of `central-db`. Start with 20 GiB Central DB, 40 GiB derived local backup and 50 GiB `scanner-v4-db`, all RWO on `longhorn`. Reserve **110 GiB logical, 330 GiB nominal replicated**, plus snapshots, expansion and rebuild headroom. Owner approved this revision after the 600 GiB model failed on loss of either large storage node and confirmed no spare hardware. The earlier 330 GiB modeled N-1 placement passed; it is not actual Longhorn scheduler or runtime acceptance. This is experimental lab sizing below commercial Central sizing, not a measured minimum. Scanner storage, local backups, B2 and detection capabilities remain unchanged. Monitor database, backup and scanner volume growth; expand through reviewed GitOps before capacity becomes constrained, including the corresponding 2× backup expansion for Central. No shrinking existing claims. The local backup claim provides no independent recovery guarantee.

**Retention direction.** Use native Central retention rather than building another telemetry pipeline. Prioritize current findings and remediation, not long-term routine history. During Central acceptance, inspect the actual 5.0.1 retention fields and configure short retention for resolved deploy violations and unused images. Native runtime retention can delete unresolved alerts too, including alerts for removed deployments; keep unresolved incidents and essential evidence in the existing private security tracker before enabling finite runtime expiry. Do not truncate detection, definitions, process/network collection or baselines to save space. The owner accepts short historical retention in principle; exact durations and runtime expiry require review of the live settings. Monitor database usage, ingestion/scan freshness, backup success and alert delivery; investigate growth before changing storage or retention. This PR does not configure runtime retention or enroll any Flux stages.

## Owner gates and Flux sequence

Each step requires a separately reviewed Git change against main after the owner releases the hold. From the repository root, add one resource at a time to [clusters/home/kustomization.yaml](https://github.com/RovxBot/homelab-infra/blob/main/clusters/home/kustomization.yaml) using `../../infra/stackrox/flux/<stage>.yaml`. The aggregate flux directory is an offline render. Wait for the corresponding Flux Kustomization to report Ready at the reviewed revision and check its named health dependencies before continuing. Stop on any unexpected grant, pending volume, denial, restart or unhealthy dependency.

1. Confirm snapshot cleanup completion and storage owner approval under #2341. Require three healthy replicas on different nodes per volume after provisioning, no degraded creation, hard node anti-affinity, at least 25% free, 100% overprovisioning and rebuild concurrency one. Check eligible disks under one-node failure with the revised 110 GiB logical budget, including the 40 GiB backup volume. Confirm normal default B2 group and target coverage, retention and recovery capacity. Leave suspended maintenance alone.
2. Enrol `foundation`. In that same PR add `["NamespacedValidatingPolicy","stackrox","stackrox-pods","Deny"]` to `EXPECTED` and `stackrox-readiness` to `EXCEPTIONS` in [policy assurance](https://github.com/RovxBot/homelab-infra/blob/main/infra/kyverno/automation/policy-assurance.yaml). Keep the exact inventory check. Verify healthy admission, monitored expiry (review before 2027-02-28), ownership and Cilium policy realization. Both namespaces start restricted. Keep operator PSA restricted permanently. The separate `collector-exception.yaml` remains outside the foundation resources and assurance inventory until the Collector privilege gate.
3. Enrol `operator`. Verify manager Ready, all three CRDs Established and the post-rendered RBAC. Reject the original wildcard manager role. Check six immutable image references and the two CR selectors. Operator writes for workloads are scoped to stackrox. Its cache and Sensor informers still need **cluster-wide Secret reads**. Kubernetes cannot name-limit create on cluster roles, bindings or validating webhooks. Owner explicitly accepted the cluster-wide Secret reads and cluster-scoped creation permissions on 13 December 2026 for the reviewed narrowed RBAC. This does not approve the Collector privilege gate, unrelated permission escalation or enrollment of the operands. The foundation reported Ready and Healthy at 83f66388 (05:49:36 UTC); confirm the live namespace labels, scoped policies and exact assurance inventory before promoting the operator. Check anti-escalation, CR finalizers, watches and certificate refresh. Stop on forbidden operations and review the specific missing permission.
4. Enrol `certificates` with the encrypted DNS credential below. Delegate only the ACME challenge through the existing Cloudflare DNS-01 CNAME design. Read-only Cloudflare verification confirmed `_acme-challenge.stackrox.internal.cooked.beer` is a DNS-only CNAME to `stackrox.samflix.win`. Owner reused the existing DNS-01 token in the namespace-local encrypted `stackrox-dns01` input; rotate all copies together. No new Cloudflare token or public origin is required. Flux certificate health check passed at e8d2e3de on 13 December 2026 at 06:22:06 UTC. Verify Issuer, Certificate, hostname chain and renewal readiness. Keep the private origin free of public address records.
5. Enrol `central` with the encrypted administrator input. Verify all seven Deployments, exactly three Bound claims, replica placement and inclusion in normal B2 backups. Check Central serves the origin certificate and responds at `/v1/ping`. Record the first completed recovery points privately. Before registration, check policies for runtime response actions and leave monitoring only.
6. Confirm `stackrox-pods` is Ready and fails closed for direct Pods, extra controllers, host namespaces, writable host mounts and unapproved privilege. Verify the Talos controller identities match the guard. Only then, with explicit owner approval, enable the commented Collector PSA patch and add `collector-exception.yaml` to the foundation resources in the same reviewed PR; add `stackrox-collector-runtime` to the assurance `EXCEPTIONS` and update the exact inventory tests. PSA is namespace-wide, so this changes enforce to privileged only for `stackrox` while restricted audit/warn and the Pod guard remain. The only runtime exception is the pinned two-container DaemonSet. The seven named servers retain readiness probes. Keep the namespace closed to interactive workload writers.
7. Generate a single-cluster CRS and enrol `secured-cluster`. Keep both CRs in stackrox and retain the sibling Central. [AutoSense](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/operator/internal/securedcluster/scanner/auto_sense.go) enables Sensor local scanning while suppressing duplicate scanner resources. Confirm one connected cluster named `home`, one indexer, one matcher and one scanner DB. Verify all eight Collector pods Ready and current CORE_BPF events on both kernel cohorts. BTF availability alone cannot establish collection.

## Credentials on the owner's trusted workstation

Use existing age recipients and the Flux `sops-age` key. Use a private shell without tracing or history capture. Set `DNS_TOKEN_FILE` and `ADMIN_PASSWORD_FILE` to owner-only files outside the checkout containing the scoped DNS token and a unique generated password. Keep break-glass access in the owner's vault. These commands only construct encrypted Git inputs. Use a new output path for rotation and review before replacement.

```bash
set -euo pipefail
set +x
umask 077
set -C
seal_stackrox_secret() {
  sops encrypt --filename-override "$1" --input-type yaml --output-type yaml > "$1"
  sops filestatus "$1" | jq -e '.encrypted == true' >/dev/null
}
kubectl create secret generic stackrox-dns01 -n stackrox --dry-run=client -o yaml \
  --from-file=api-token="${DNS_TOKEN_FILE:?}" | seal_stackrox_secret secrets/stackrox-dns01.enc.yaml
kubectl create secret generic stackrox-admin -n stackrox --dry-run=client -o yaml \
  --from-file=password="${ADMIN_PASSWORD_FILE:?}" | seal_stackrox_secret secrets/stackrox-admin.enc.yaml
```

Uncomment only the matching resource under certificates or central at its gate. All three secret-bearing stages use SOPS. Never store decrypted output or log Secret contents. A failed pipeline can leave an incomplete file. Inspect encryption status before staging.

After Central is healthy, use an approved owner-only loopback forward to `service/central` port 443 on local port 18443. Verify SNI and trust with `curl --fail --resolve stackrox.internal.cooked.beer:18443:127.0.0.1 https://stackrox.internal.cooked.beer:18443/v1/ping`. Obtain a short-lived authorized Central token privately and point `ROX_API_TOKEN_FILE` at its protected file. In the same shell use matching roxctl 5.0.1. Its [CRS output](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/clusterinit/backend/render.go) is already a Kubernetes Secret. Preserve the encoded key.

```bash
export ROX_API_TOKEN_FILE="${ROX_API_TOKEN_FILE:?}"
roxctl -e 127.0.0.1:18443 --server-name stackrox.internal.cooked.beer \
  central crs generate "home-$(date -u +%Y%m%d%H%M%S)" --max-clusters 1 --valid-for 24h --output - |
  python3 -c 'import sys,yaml
try: d=yaml.safe_load(sys.stdin)
except yaml.YAMLError: sys.exit("Invalid CRS document")
if not isinstance(d,dict) or d.get("kind")!="Secret" or d["metadata"]["name"]!="cluster-registration-secret" or not d["data"].get("crs"):
    sys.exit("Unexpected registration input")
d["metadata"]["namespace"]="stackrox"
yaml.safe_dump(d,sys.stdout)' |
  seal_stackrox_secret secrets/stackrox-registration.enc.yaml
```

Uncomment its resource in the SecuredCluster Kustomization. Revoke the temporary API token and close the forward. Check registration consumption and runtime `tls-cert-*` refresh. The operator still reads the CRS for its CA during reconciliation. Retain the encrypted input and verify reconciliation after expiry. Issue a fresh bounded CRS for an approved rebootstrap. Check affected registered clusters before revocation. Keep registry credentials in Central with read-only package scope and rotate independently.

## Admission, network and availability acceptance

The rendered cluster configuration sets both `dynamicConfig.admissionControllerConfig.enabled` and `enforceOnUpdates` to false, with `admissionControllerFailOnError: false`. Static listener flags can remain true. The only rendered validating hook was `k8sevents.stackrox.io` at `/events`, CONNECT on pods, exec, portforward and attach, with Ignore. Verify effective Central cluster settings and this read-only projection through the approved owner path after reconciliation and restart. Check other hooks targeting the namespace too.

```bash
kubectl get validatingwebhookconfiguration stackrox -o json |
  jq '[.webhooks[] | {name, failurePolicy, path: .clientConfig.service.path, rules}]'
```

Reject policy evaluation on CREATE/UPDATE, unexpected mutating hooks, blocking failure behaviour or runtime kill/scale/network remediation grants. Confirm Kyverno and PSA denials still work and normal admitted operations and CONNECT remain unaffected during an approved outage check. Never edit operator-managed hooks. Use existing workload evidence and approved read-only diagnostics. Keep sensitive findings private.

The CRs disable upstream additive NetworkPolicies. Keep Cilium default enforcement and L7 proxy enabled. Verify both directions using observed identities after translation, including local host and remote control planes on 6443, admission 8443 and Sensor 9443. If traffic appears as remote-node, stop and qualify the precise control-plane source under [#2350](https://github.com/RovxBot/homelab-infra/issues/2350). Central 5.0.1 initializes its config-controller token exchanger via the service-account issuer `https://192.168.1.199:6443`; the issuer address is absent from the Kubernetes EndpointSlice, while the advertised JWKS endpoint `.190:6443` has kube-apiserver identity. On 13 December 2026 the owner reproduced a TCP timeout to .199 from Central while .190 connected. Permit only the Central app/service account to reach `.199/32` on TCP 6443. This is a targeted connectivity repair, not evidence of an observed policy-drop verdict. Verify the VIP is the legitimate issuer endpoint, Cilium realization and TCP success before a controlled Central-only restart to rerun initialization. Retain issuer, audience, role mapping, CA verification, and readiness checks. If the timeout persists, investigate routing/VIP ownership instead of broadening egress. Check DNS TCP/UDP 53, Central 443 to 8443, Sensor 443 to 8443, scanner 8443, PostgreSQL 5432, kubelet probes and TLS refresh. Require fresh definitions via Central, successful authenticated private and public image scans, and denials for unrelated clients, databases, API consumers and HTTPS destinations. Review any missing token or redirect hostname individually. Do not allow unrestricted web egress.

* **Console** — `stackrox.cooked.beer` behind Cloudflare Access, restricted to the owner operator group with Entra MFA, no bypass. On 14 December 2026 the owner configured Central's separate tenant-specific OIDC provider, and Entra registration and assignment were independently verified. Cloudflare policy simulation allowed one and denied one; an authenticated browser reached the tunnel's intentional 404 at 10:12 UTC. PR #2550 activated the verified-TLS route before the final 404, with scoped Cloudflared egress and Central ingress at translated TCP 8443. Origin SNI remains `stackrox.internal.cooked.beer`; no direct origin DNS record or external Service. The ingress rule is part of the existing foundation policy rather than a separate non-pruned object. The owner confirmed native OIDC login. Role mapping, unauthenticated challenge, direct-origin denial, certificate validation, logout and renewal remain acceptance gates. Retain break-glass local admin. To roll back, remove the public console DNS record first (retain Access protection), then revert this GitOps change and verify the route and both network allows are absent; foundation has pruning disabled, so removing a standalone policy from composition alone would not revoke access. Preserve the existing MCP connector and tiers. No runtime/Collector or storage gate change.
* **Gatus** — after both listeners are healthy, append the patch below to `infra/observability/kustomization.yaml`. Confirm healthy TCP checks and the existing failure/recovery routing. Keep diagnostics and scan contents out of alerts. TCP does not prove freshness.
* **Zabbix** — use existing Deployment discovery, Flux health, certificate and Longhorn coverage. Follow the native health procedure below for Central and Scanner V4. After eight-node acceptance, generate the optional Collector coverage check with the commands below. Review the import diff against the installed profile and import only the approved change through the existing owner workflow. Verify the number-ready series, missing-data alarm and recovery. Keep unrelated template changes out.

```yaml
patches:
  - path: ../stackrox/monitoring/gatus.yaml
    target:
      group: helm.toolkit.fluxcd.io
      kind: HelmRelease
      name: gatus
      namespace: monitoring
```

```bash
work=$(mktemp -d)
gzip -dc scripts/tests/fixtures/zabbix/template_kubernetes_cluster-8.0.0.yaml.gz > "$work/source.yaml"
python3 scripts/zabbix/build_kubernetes_profile.py --stackrox --source "$work/source.yaml" \
  --output "$work/profile.yaml" --report "$work/changes.json"
```

## Native operational health in Zabbix

On 14 December 2026, the dedicated Central role `Zabbix-Monitoring` with **Administration Read** and **Integration Read** returned HTTP 200 for all five health reads over verified origin TLS. Deployments, secrets and roles returned HTTP 403. Central reported database available and a valid Scanner V4 definitions timestamp. The Scanner V4 integration reported `UNINITIALIZED`, so scanning coverage remains unassessed. [API qualification in #2345](https://github.com/RovxBot/homelab-infra/issues/2345#issuecomment-7696339030)

**Homelab Security - StackRox** adds five one-minute native HTTP polls and seven dependent items to the existing `cooked-k8s` host. The masters project each response to bounded fields before dependent processing and have history disabled. The dependents retain seven days of samples with trends disabled. Registry names, IDs, error text, credentials, and vulnerability or inventory data are excluded. Use the cluster profile's existing Deployment discovery in the `stackrox` namespace to correlate Central and Scanner V4 pod availability. Use the existing security workflow for scan coverage. [StackRox integration health API](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/proto/api/v1/integration_health_service.proto)

| Signal | Retained value | Problem and recovery |
| --- | --- | --- |
| `/v1/ping` | 1 for a valid `ok` response, else 0 | Central unavailable after five minutes without a valid anonymous ping. Recover on a fresh valid ping. |
| `/v1/metadata` version | Bounded Central release version string or `unavailable` | Evidence unavailable after 15 minutes. Recover on a fresh valid version. |
| `/v1/metadata` license | 0 unknown, 1 reported `VALID`, 2 reported `INVALID` or `EXPIRED` | Warn on a fresh invalid or expired report. Only a fresh `VALID` report clears it. Missing fields and all other enum values count as unknown and raise a separate evidence problem after 15 minutes. |
| `/v1/database/status` | 0 unknown, 1 available, 2 database explicitly unavailable | Confirmed unavailable after five minutes of explicit failure. Recover on fresh available status. Evidence unavailable has a separate 15-minute problem. |
| `/v1/integrationhealth/vulndefinitions?component=SCANNER_V4` | UTC Unix seconds or 0 for unknown | Warning from 24 hours, high from 48 hours. Both require a valid timestamp younger than 24 hours to recover. Evidence unavailable has a separate 15-minute problem. |
| `/v1/integrationhealth/imageintegrations` | 0 unknown, 1 uninitialized, 2 unhealthy, 3 healthy, plus a bounded sample encoding assessed status and UTC Unix seconds | A fresh uninitialized state opens an informational problem. An assessed result clears that informational problem. Confirmed unhealthy opens after ten minutes and recovers on a fresh, strictly newer healthy assessment. Evidence unavailable has a separate 15-minute problem. |

A poll must be newer than 150 seconds to establish recovery. An HTTP error, timeout, invalid body, or missing field produces unknown evidence for a protected endpoint. The built-in `Scanner V4` image integration must appear exactly once. Its assessed result must be less than 15 minutes old using Central's `lastTimestamp`. A valid registration timestamp keeps an uninitialized row visible even when registration is older. Assessment timestamps are driven by actual integration activity, so an idle scanner can lose assessment freshness while its deployments remain Ready. The healthy assessment must still be younger than 15 minutes at recovery and its UTC second must exceed every unhealthy assessment observed in the last 16 minutes. An older or equal-second healthy response leaves the confirmed problem open. Once the last unhealthy poll is outside that lookback, a healthy timestamp younger than 15 minutes is necessarily newer. Registry state does not participate. [Zabbix 8.0 trigger history functions](https://www.zabbix.com/documentation/8.0/en/manual/config/triggers/expression/history)

StackRox 5.0.1 documents the deprecated `licenseStatus` field as always returning `VALID`. The check monitors the reported enum. Anomaly and recovery behavior are qualified with synthetic responses, and a normal report establishes only what Central returned. [Pinned StackRox metadata schema](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/proto/api/v1/metadata_service.proto#L11-L24)

### Disposable qualification on 14 December 2026

The pinned Zabbix 8.0.0 fixture imported and reimported the exact export with SHA-256 `d9d05c1f72b79936efc6800e6249c6a4b1b86eb055df05d11c933854b1bbec84`. It created the shared `Templates/Homelab` group and a baseline template with a different group UUID before the first StackRox import, then verified that the group ID and UUID, baseline template and item IDs, and pre-existing history survived both imports. [Independent review on PR #2552](https://github.com/RovxBot/homelab-infra/pull/2552#issuecomment-7697070048)

The fixture shortened polling and trigger windows while keeping the source timestamp age limits. After rescheduling all five native HTTP masters, it verified a 91-second no-data interval with unchanged collection clocks on all seven dependents. The ping and five evidence problems opened, and the five confirmed scanner, database, definitions and license problems stayed open.

After polling resumed, the fixture exercised HTTP 403 and 503, malformed data, stale assessment and definitions timestamps, and uninitialized and missing scanner rows. A healthy assessment one second older than the confirmed failure and a healthy assessment at the same second each left the scanner problem open. A genuinely newer healthy assessment cleared it. Invalid and expired license responses opened or held the license problem, malformed or unknown evidence held it, and a fresh valid response cleared it. The fixture verified recovery of the freshness problems and verified TLS hostname rejection and recovery. It removed the containers, database volume, network and synthetic credentials.

Local regression validation passed five StackRox Zabbix tests, six StackRox qualification tests and 61 CI selector tests.

The earlier offline Cilium patch render added exactly the proposed ingress rule, and the CoreDNS guard matched the live Corefile in a read-only lookup. Production reachability, positive and negative policy verdicts, and activation remain owner gates.

### Import and activate after owner approval

1. Generate the template and run the focused tests with Python, PyYAML and Node.js. The disposable native qualification also needs Docker and OpenSSL. In Zabbix, import the YAML under **Data collection → Templates**. In the import preview, enable **Create new** only for template groups. Enable creation and updates for the template, items, triggers and value maps. Leave **Delete missing** off. Confirm the preview contains just the StackRox template in `Templates/Homelab` and the token macro is an empty **Secret text** declaration.

   ```bash
   work=$(mktemp -d)
   python3 scripts/zabbix/build_stackrox_profile.py --output "$work/stackrox.yaml"
   python3 -m unittest discover -s scripts/tests -p test_zabbix_stackrox.py
   python3 scripts/tests/fixtures/zabbix/qualify_stackrox.py
   ```

2. Recheck active policies before opening the path. The 14 December 2026 live readback found an ingress-only policy on the Zabbix server, no selecting Zabbix server egress policy, no Kubernetes NetworkPolicy in `zabbix` and no clusterwide Cilium policy. The Central Service exposes TCP 443 and the EndpointSlice exposes TCP 8443. In a separate reviewed activation PR, add the staged [ingress rule](https://github.com/RovxBot/homelab-infra/blob/main/infra/stackrox/monitoring/zabbix/central-ingress.patch.yaml) to `specs` of the existing `stackrox/stackrox` CiliumNetworkPolicy in `infra/stackrox/foundation/network.yaml`. Update the staging regression test for the promoted rule in that PR. The existing policy already enforces Central ingress. The one new permission allows `zabbix/zabbix-api-reader` with label `app: zabbix-server` to reach `stackrox/central` with label `app: central` at translated TCP 8443. If a new egress policy selects the server, review its existing rules and qualify an additive allow before proceeding. Keep the broader Zabbix connectivity candidate outside Flux. Use the existing Central policy so Git revert revokes the rule with foundation pruning disabled.
3. Stage the private DNS name through the Talos CoreDNS owner. The [guarded CoreDNS patch](https://github.com/RovxBot/homelab-infra/blob/main/infra/stackrox/monitoring/zabbix/coredns.patch.example.yaml) compares the observed Corefile and adds only the exact rewrite from `stackrox.internal.cooked.beer.` to `central.stackrox.svc.cluster.local.` in the existing CoreDNS server block. The target follows the Service address. After approval, preview against the live ConfigMap with the server dry run below. Any Corefile drift requires rebasing and review. The candidate is an attended edit to the generated ConfigMap. Talos upgrades or addon reconciliation can replace the Corefile and remove the rewrite. Before approving unattended production use, the Talos owner must identify a persistent configuration source and reconciliation owner, then qualify rewrite survival through reconciliation and upgrades. An independently approved attended trial can use the same command without `--dry-run=server` under the CoreDNS owner, with the guarded rollback below.

   ```bash
   kubectl -n kube-system patch configmap coredns --type=json --dry-run=server \
     --patch-file infra/stackrox/monitoring/zabbix/coredns.patch.example.yaml
   ```

4. With approved read-only access to the Zabbix server pod, compare `getent hosts stackrox.internal.cooked.beer` with the current Central Service address. Run the template’s anonymous ping HTTP item test from the Zabbix server against the exact HTTPS hostname with peer and hostname verification enabled. Require the projected result `1`. Confirm TCP 8443 and both identities in Cilium verdicts, test denial from an approved pod outside the Central allowlist and confirm public resolvers have no origin address. Verify the Cloudflare console, Zabbix frontend/MCP and existing Kubernetes collection still work. Remove any temporary test resources. [CoreDNS exact name rewrite](https://coredns.io/plugins/rewrite/) · [Cilium default enforcement](https://docs.cilium.io/en/stable/security/policy/intro/)
5. Open existing host `cooked-k8s` (10821) through the private Zabbix UI. Record its current linked templates. Set a host macro `{$STACKROX.TOKEN}` of type **Secret text** with the scoped Central credential. Then add **Homelab Security - StackRox** to the existing set of templates and save. The host continues to be monitored directly by the Zabbix server. Leave the default HTTPS URL in place. Preserve existing host settings, macros and template links. In **Latest data**, confirm all seven dependent values and advancing collection clocks after configuration sync. Verify existing Deployment history and template links. Review notification routing for `component=stackrox`. Keep the uninitialized event open until a fresh actual assessment arrives. Use the private Central console for details. [Zabbix secret macros](https://www.zabbix.com/documentation/8.0/en/manual/config/macros/secret_macros)

### Rotate the token

Create a replacement API token in Central with the same `Zabbix-Monitoring` role and an approved expiry. Replace the host-level Secret text value in the private Zabbix UI. Wait for a new post-change sample on all six dependents of the four protected polls and verify they contain validated evidence. Revoke the old token after the check. If validation fails while the old token is valid, restore it from the approved vault, verify collection and revoke the replacement. Keep token values out of templates, shell history, logs, tickets and exported troubleshooting bundles. The anonymous ping can stay up during token loss.

### Roll back native health

Disable the five `stackrox.*.http` items and the StackRox triggers on `cooked-k8s` to retain the dependent item IDs, history and event records. If detaching the template, use **Unlink** to keep its inherited entities and history. Avoid **Unlink and clear**. Verify existing Kubernetes collection continues and revoke the StackRox token, then remove its host macro.

Revert the promoted Central ingress rule through Git and confirm the Zabbix route is denied while the existing console path works. Have the CoreDNS owner reverse the approved patch with a guarded test of the modified Corefile before restoring the previous value. Recheck the private name response, CoreDNS readiness and ordinary Service DNS. Foundation uses in-place policy reconciliation because pruning is disabled. If the owner changed other Corefile settings after activation, rebase the rollback to delete only the StackRox rewrite.

## Rollback and recovery

1. Freeze promotion on any failed gate. For exposure failures deny at Access first, withdraw the route and origin allow through their Git owners, then verify denial. Withdraw Gatus checks and disable only the optional Zabbix item if intentionally taking the service offline.
2. Revert the affected CR, RBAC, policy or release input to a reviewed compatible revision. Flux pruning is off and deletion orphans resources. Removing a Flux entry or suspending it leaves the operator and workloads running. If necessary, use a reviewed `stackrox.io/pause-reconcile: "true"` CR annotation to contain operator changes. This does not stop running pods or hooks. Keep the operator, guard and connectivity available for repair. Never delete Central while SecuredCluster can fall back to a local scanner. Do not assume a chart downgrade reverses database migrations.
3. For data loss, stop writes using the approved incident plan. Inventory claim-to-PV-to-Longhorn mappings, exact completed B2 IDs and timestamps, Central application backup and matching CA, signing, database and integration material in protected storage. Never regenerate Central identity over existing data. If keys or a consistent recovery point are unavailable, stop for owner recovery review.
4. Under separate restore approval, follow [Longhorn recovery gates](https://github.com/RovxBot/homelab-infra/issues/2341) to restore to distinct targets, preserve originals and verify three healthy distinct replicas. Use a compatible StackRox release and the matching Central application restore procedure. For externally restored Central claims use the operator's claim-name-only mode, including its derived backup name. Do not specify size or storage class on unowned claims. Review Scanner DB ownership and recovery separately before switching. Verify identity, policies, registry access, scanner freshness, connected Sensor, admission behaviour, eight Collectors and monitoring before reopening Access.
5. Retirement requires explicit approval and a verified restore. Plan SecuredCluster before Central, then operator and finally namespace resources. Review webhook/finalizer removal and PVC ownership first. Longhorn uses Delete reclaim. Never delete claims, remove finalizers, bulk-clean snapshots or resume maintenance as a rollback shortcut. Preserve failed evidence privately and inventory any orphaned resources before cleanup.
