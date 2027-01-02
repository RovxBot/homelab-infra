# StackRox detection and recovery

Published Wiki [StackRox](https://github.com/RovxBot/homelab-infra/wiki/StackRox) · [#2344](https://github.com/RovxBot/homelab-infra/issues/2344) · [#2345](https://github.com/RovxBot/homelab-infra/issues/2345) · [#2341](https://github.com/RovxBot/homelab-infra/issues/2341)

## Reviewed image remediation

**Status — implemented in Git for public baseline review.** The intended Wiki destination is [StackRox](https://github.com/RovxBot/homelab-infra/wiki/StackRox). Private CI and deployed qualification are tracked under [#2137](https://github.com/RovxBot/homelab-infra/issues/2137) and [epic #2828](https://github.com/RovxBot/homelab-infra/issues/2828).

1. Identify the affected running container, including init containers where applicable. Record the running image ID, platform, GitOps path and reviewed revision, registry reference and, when available, source commit or vendor release. Resolve a multi-platform index to the manifest for the deployed node architecture. A scanner-reported fixed package version needs confirmation in a supported candidate image.
2. Compare the deployed and candidate platform digests using the same maintained scanner, database snapshot and package coverage. Record the scanner and database dates, changes to serious fixable findings, remaining risks and any coverage gaps. Keep scanner differences visible. For potential false positives, document package and advisory identity, applicability evidence, owner and a review date or vendor release trigger in the appropriate private record. Missing metadata, stale results and an unavailable scanner leave the assessment unknown. Prefer comparisons on the affected digests only, and reuse existing build artifacts and change-selected Repo Checks.
3. For a public Kubernetes MCP build that needs a baseline review, open **Actions → Kubernetes MCP → Run workflow** on the reviewed source branch. Supply both `baseline_digest` and `baseline_source_sha` from a trusted earlier `kubernetes-mcp-scan-provenance` artifact. Use this optional comparison when the baseline has the same image repository and platform. The existing build and scan use the candidate published digest and evaluate both images with one database. Download the new provenance artifact and check `state`, both image references and both source commits. `review_required` means candidate-only fixable high or critical package matches need review. The comparison is report-only and a changed installed package version can produce a candidate-only match for an existing advisory. Public CI retains sanitized provenance for 14 days. The 28 December run demonstrates single-image digest provenance. [GitHub Actions evidence](https://github.com/RovxBot/homelab-infra/actions/runs/52283920113)
4. Keep private build evidence in Gitea or its approved private evidence store. For a private OCI image, require a run record containing the source commit, scanned immutable digest, platform, scanner and database time, and restricted findings or a restricted artifact. A checksum for a non-container build artifact establishes artifact identity. Record private OCI coverage as unverified until a representative run supplies image scan evidence. Keep private source, artifact locations and findings out of GitHub.
5. Tie the candidate digest to the exact image dependency in the reviewed PR. Routine updates follow the Monday Renovate group. Use a separate manual PR for an urgent actionable image fix, or Renovate's existing immediate vulnerability-alert path when applicable. Require the normal Repo Checks, including the applicable Kyverno policy tests and baseline gate, and merge manually after review. [Renovate policy](https://github.com/RovxBot/homelab-infra/blob/main/docs/runbooks/renovate-operations.md)
6. After Flux reconciles, verify the target Kustomization revision, rollout readiness and actual running platform digest. In private Central, confirm a complete Scanner V4 assessment for that digest with a timestamp after rollout, fresh definitions and coverage of the affected package. Check the specific finding and installed version before accepting resolution. Record the assessed digest, UTC timestamp and disposition in the trusted evidence record. A result based on an empty search or incomplete assessment remains unknown.

On 30 December 2026, the application and database PRs demonstrated same-database candidate comparisons, reviewed digest pins and successful Repo Checks. Homepage Assets also links its build digest, candidate scan and Ready rollout. The StackRox 5.0.2 rollout and registry corrections improved aggregate scan coverage. The recorded evidence still lacks a complete post-rollout StackRox assessment for a representative replacement digest, so the end-to-end gate remains open. Registration remains contained at zero replicas. Reactivation requires a compatible patched image, an actual HTTP startup smoke test and owner approval. [Homepage Assets #2637](https://github.com/RovxBot/homelab-infra/pull/2637) · [Database #2846](https://github.com/RovxBot/homelab-infra/pull/2846) · [Applications #2847](https://github.com/RovxBot/homelab-infra/pull/2847) · [StackRox checkpoint](https://github.com/RovxBot/homelab-infra/issues/2345#issuecomment-8209365581) · [Registration #2528](https://github.com/RovxBot/homelab-infra/issues/2528)

## StackRox 5.0.2 upgrade

**Status — implemented in Git, pending live qualification.** Tracked in [#2345](https://github.com/RovxBot/homelab-infra/issues/2345) under [epic #2828](https://github.com/RovxBot/homelab-infra/issues/2828). The [5.0.2 operator chart](https://raw.githubusercontent.com/stackrox/helm-charts/c3fdf0d1441ee2ac00f381c4ffb1f927f1c0f6bc/opensource/stackrox-operator-5.0.2.tgz) has SHA256 `3129917f94306db7315722dfcb6369423fc658f31c0a8f444f79339b0a45c9ba`. The six Quay manifest pins include Collector 3.26.7, as selected by the [5.0.2 source](https://github.com/stackrox/stackrox/blob/d9adae85551f6842f54e9c5db3647f8474b90489/COLLECTOR_VERSION).

Reproduce the offline operator render and admission check with `python3 scripts/ci/stackrox/qualify.py "$(mktemp -d)"` (Go 1.27.3+, curl, OpenSSL and PyYAML). After merge, confirm the four StackRox Flux stages (foundation, operator, central and secured-cluster) are Ready at the reviewed revision. Verify the operator and operands run the pinned release, the Collector DaemonSet has eight Ready Pods, Sensor is connected, and the three previously affected digests have fresh successful Scanner V4 results. Record aggregate results under #2345 and retain scan details privately.

Once the foundation applies the new exact pins, admission can deny replacement Pods from the previous release until the operator rolls out the new templates. If the upgrade stalls, inspect Flux and admission events before retrying. Review database compatibility before reverting the release and admission pins together through Git. A chart downgrade does not undo database migrations.

## Deployment and qualification history

**Stage 1 status — qualified.** [PR #2621](https://github.com/RovxBot/homelab-infra/pull/2621) merged at `bd33828f92d59b85dbf31b626827c9a7755afddd`. Owner readback confirmed the expected PSA labels, the generation 3 `Fail`/`Deny` guard with both conditions True, seven existing Ready pods and three Bound claims. On 19 December 2026 at 22:21 UTC, read-only diagnostics reported the foundation, operator, certificates and Central Flux Kustomizations Ready and Healthy at `a52af54e88d8f4934cd866abdf13bbbf928cdde4`. Recheck foundation readiness before promoting the enrollment PR.

**Backup decision.** The owner accepted the residual risk of proceeding before the first verified StackRox B2 recovery points and corresponding system archive. Existing recovery acceptance stands. Verify the ordinary scheduled capture as a [follow-up](#scheduled-backup-verification), independently of activation. [#2621](https://github.com/RovxBot/homelab-infra/pull/2621#issuecomment-7875628720) · [#2345](https://github.com/RovxBot/homelab-infra/issues/2345#issuecomment-7875628259) · [#2432](https://github.com/RovxBot/homelab-infra/issues/2432#issuecomment-7875627842) · [#2346](https://github.com/RovxBot/homelab-infra/issues/2346)

**Status — Central and Scanner V4 deployed. Native Zabbix health is active and collecting over the accepted private DNS path; the Scanner V4 assessment is still uninitialized. SecuredCluster enrollment is in progress.** [Merged PR #2473](https://github.com/RovxBot/homelab-infra/pull/2473) contains the [delivery inputs](https://github.com/RovxBot/homelab-infra/tree/qualification/2344-stackrox-5-0-1/infra/stackrox). Foundation live-object checks passed; operator 5.0.1 installed and Ready on metal5, with zero restarts at 06:09 UTC on 13 December 2026. The manager and operand RBAC qualification is recorded under [#2344](https://github.com/RovxBot/homelab-infra/issues/2344#issuecomment-7669131892); any remaining exact-object readback gates are tracked separately and are not waived by monitoring activation. All three claims are Bound and healthy; owner verified three distinct running replicas per claim on metal5/6/7 extra disks. On 14 December 2026, all 50 Flux Kustomizations were Ready following [#2550](https://github.com/RovxBot/homelab-infra/pull/2550). The owner confirmed native Entra sign-in via the Access-protected console. SecuredCluster, runtime and restore acceptance remain separately gated. Snapshot cleanup is complete; the owner approved foundation-only enrollment on 13 December 2026. Runtime deployment and privileges remain separately gated.

## cooked-k8s SecuredCluster enrollment

[Merged PR #2620](https://github.com/RovxBot/homelab-infra/pull/2620) staged the operator-managed SecuredCluster for the Central name `cooked-k8s`. Activation enrolled the stage, the encrypted registration credential and the exact Collector exception. On 19 December 2026, Sensor and admission control were Ready with successful CRS initialization and all seven Central and Scanner workloads healthy. The two Kyverno policies denied Collector CREATE, leaving 9 of 17 expected Pods Ready. The generation handling correction is qualified offline. Production admission and runtime acceptance are pending. [Production denial evidence](https://github.com/RovxBot/homelab-infra/issues/2344#issuecomment-7876594174)

| Rendered enrollment workload | Copies at eight nodes | CPU request / limit (m) per container | RAM request / limit (MiB) per container |
| --- | ---: | ---: | ---: |
| Sensor | 1 | 750 / 2000 | 2048 / 4096 |
| Admission control | 1 | 50 / 250 | 128 / 512 |
| Collector | 8 | 60 / 750 | 384 / 1024 |
| Compliance | 8 | 60 / 500 | 384 / 512 |
| **Enrollment total** | **10 pods** | **1760 / 12250** | **8320 / 16896** |

Sensor's sequential CRS init is 400m/200Mi requests and 1000m/1024Mi limits. Its regular container dominates both scheduling dimensions. The Collector and compliance containers share one Pod per node. The pinned render produces no separate node-inventory container. The existing sibling Central and Scanner V4 remain in use.

The 19 December assessment budgeted 60m/384Mi **per Collector Pod**, including compliance. This draft budgets 60m/384Mi **per container**. The eight-node increase over that model is 480m/3072Mi, giving modeled normal cluster requests of 23.622 CPU and about 58.49 GiB. At seven nodes enrollment requests are 1640m/7552Mi. The additional 420m/2688Mi leaves about 4.253 CPU and 7.647 GiB in the modeled worst metal4-loss case. These aggregates use the recorded baseline and the owner's CI reservation waiver. Scheduler placement, pinned-workload availability, historical peaks and live storage rebuild remain outside this verification. Enrollment has no incremental PVC in the offline render. [Capacity evidence and assumptions](https://github.com/RovxBot/homelab-infra/issues/2341#issuecomment-7858689106)

**Privilege gate.** Stage 1 sets PSA enforcement to privileged on `stackrox` and retains restricted audit and warn. The fail-closed Kyverno guard enforces restricted controls on ordinary Pods and checks the approved Collector DaemonSet and Pod fingerprints. The exact exception covers runtime hardening for the operator-created, two-container Collector DaemonSet. CORE_BPF Collector is privileged and compliance runs as UID 0. The existing Sensor cluster-wide Secret reads and operator cluster-scoped create permissions remain part of the reviewed 5.0.1 RBAC contract. [Existing privilege qualification](https://github.com/RovxBot/homelab-infra/pull/2537)

**Connectivity.** Use the existing Cilium policy. Collector and admission control reach Sensor over Service port 443 to TCP 8443. Sensor reaches Central and the shared Scanner V4 indexer on TCP 8443 after translation. Sensor and admission control use DNS 53 and narrowly scoped Kubernetes API access on TCP 6443. The control plane and kubelet need the existing admission 8443 and Sensor 9443 paths. Review actual source identities, TLS and denials after translation, and verify existing registry DNS/HTTPS allowlists with approved authenticated scans. Zabbix uses its existing kube-state-metrics poll. Enrollment requires no new ingress or Zabbix Central API permission.

**Offline verification.** The pinned render checked the four container budgets, single Deployment replicas, Sensor init, and the fail-open CONNECT-only webhook. Kubeconform strict mode validated all 67 Kubernetes-native rendered objects and the Central and SecuredCluster inputs against the pinned operator schemas. The shared renderer also emitted an OpenShift ConsolePlugin outside the Talos schema check. The pinned CEL corpus passed 159 cases. Restricted PSA accepted nine Deployment templates and rejected Collector. Runtime registration, cert rotation, Cilium identity realization, eBPF and scan coverage, native Zabbix ingestion, and Flux/operator uninstall still require production acceptance.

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
6. Verify the merged [Stage 1 PSA adjustment](#stage-1-namespace-psa-adjustment). The owner accepted the revised capacity, established recovery capability and narrowly scoped Collector privileges. The generation 3 guard qualification confirmed `Fail`/`Deny`, the approved controller identity and updated Collector fingerprints, and denials for an unauthorized direct Pod, Collector DaemonSet and `collector-config` override. Confirm the foundation and its dependent StackRox stages are Ready after reconciliation.
7. [PR #2624](https://github.com/RovxBot/homelab-infra/pull/2624) enrolled the SecuredCluster stage with the age-encrypted single-cluster credential, the Collector exception and the updated assurance inventory. Verify the [Collector exception server-side dry-run](#collector-exception-pre-merge-dry-run) before merging the admission correction. Require a healthy foundation and passing CI before promotion. The operator and existing Central stay in place for rollback.
8. Run the [Collector workload dry-run](#collector-workload-dry-run) and [enrollment health checks](#enrollment-health-checks) at the approved revision. Confirm Central has exactly one connected `cooked-k8s` registration and one shared Scanner V4 indexer, matcher and DB. Verify eight desired and eight Ready Collector Pods on distinct nodes, fresh CORE_BPF evidence across both kernel cohorts, fresh inventory and authenticated vulnerability results, and normal workload admission with blocking disabled. Verify new Zabbix signals and fresh recovery after an approved observation of failure. Keep evidence in the existing private workflow.

### Collector exception pre-merge dry-run

Kyverno 1.20.0 admits the request filters in `spec.matchConditions` and compiles the unchanged Collector fingerprint expression in `spec.validations`. The runtime-hardening exception is granted only if the request matches and that compensating control passes. [Pinned Kyverno validator](https://github.com/kyverno/kyverno/blob/f666af06e9bd310c7e730f1523c0430e90371a89/pkg/validation/exception/validate.go)

From the corrective PR checkout, use the owner's kubeconfig context for `cooked-k8s` and submit only the exception for server-side validation.

```bash
kubectl --namespace kyverno apply --server-side --dry-run=server \
  --field-manager=kustomize-controller --warnings-as-errors \
  -f infra/stackrox/foundation/collector-exception.yaml -o yaml
```

Require exit status zero and a returned `PolicyException/stackrox-collector-runtime` with `spec.validations` containing the fingerprint expression. After merge, follow the readiness and runtime checks in step 8 for the corrected revision.

### Collector generation in validating admission

The pinned StackRox operator applies the overlay, label and CA-hash post-renderers. The CA reconciler hashes the current runtime CA, the CRS CA or the legacy Sensor CA. The harness uses a synthetic CA and the existing fingerprints normalize the resulting 64-character hexadecimal annotation. The production operator readback matched the pinned 5.0.1 image. The repository's Kyverno mutation for the Longhorn registrar is scoped to its own DaemonSet. [Operator post-renderers](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/operator/internal/reconciler/reconciler_factory.go) · [CA source selection](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/operator/internal/securedcluster/extensions/sensor_ca_hash.go)

Kubernetes 1.34.1 initializes the internal DaemonSet template generation in its REST strategy. When it converts the object for validating admission, the generation appears as the top-level annotation `deprecated.daemonset.template.generation: "1"`. Both policies at #2626 rejected its presence before the fingerprint could pass. The DaemonSet controller copies it into the `pod-template-generation` label on Pods. The old Pod fingerprint included that label and denied the controller-generated Pod in replay. The old harness defaulted the external DaemonSet and supplied a nil generation to the controller's Pod builder. [Registry order](https://github.com/kubernetes/kubernetes/blob/v1.34.1/staging/src/k8s.io/apiserver/pkg/registry/generic/registry/store.go) · [DaemonSet strategy](https://github.com/kubernetes/kubernetes/blob/v1.34.1/pkg/registry/apps/daemonset/strategy.go) · [API conversion](https://github.com/kubernetes/kubernetes/blob/v1.34.1/pkg/apis/apps/v1/conversion.go) · [Controller Pod builder](https://github.com/kubernetes/kubernetes/blob/v1.34.1/pkg/controller/daemon/util/daemonset_util.go)

The guard and exception require generation `1` on DaemonSet CREATE and a canonical positive int64 generation on UPDATE. The Pod guard checks the controller label's format, excludes that key from the fingerprint input and still freezes the entire label map on Pod UPDATE. Both fingerprint constants and the hashed DaemonSet spec are preserved. The regression harness uses the pinned Kubernetes REST preparation, version conversion and controller utilities, then evaluates the result with pinned Kyverno CEL. The corrected corpus passed 169 cases on 20 December 2026 Adelaide time, including an initial rollout, a CA rotation, and denials for wrong writers, invalid generation metadata and drift in the hashed template. Replay against #2626 denied both the DaemonSet and its generated Pod. The live admission body was unavailable. From the corrective checkout, run `python3 scripts/ci/stackrox/qualify.py "$(mktemp -d)"` to reproduce the offline check with Go 1.27.3+, curl, OpenSSL and PyYAML.

### Collector workload dry-run

Use the owner's authenticated `cooked-k8s` context with permission to read the named Helm release and impersonate the exact operator service account and its groups. Copy the operator-managed release revision for the attempt under review from `helm -n stackrox history stackrox-secured-cluster-services`. Use the failed revision for the baseline and the reconciled revision for qualification. Run in Bash with Helm, kubectl, jq and Python with PyYAML. The filter writes only Collector to a private temporary file and the trap removes it.

```bash
set -euo pipefail
umask 077
kubectl config current-context
kubectl version -o json | jq -r '.serverVersion.gitVersion'
: "${release_revision:?Set the reviewed numeric Helm revision}"
collector=$(mktemp)
trap 'rm -f "$collector"' EXIT
helm -n stackrox get manifest stackrox-secured-cluster-services --revision "$release_revision" |
  python3 -c '
import json, sys, yaml
collector, = [obj for obj in yaml.safe_load_all(sys.stdin)
              if obj and obj.get("apiVersion") == "apps/v1" and obj.get("kind") == "DaemonSet"
              and obj["metadata"].get("namespace") == "stackrox"
              and obj["metadata"]["name"] == "collector"]
json.dump(collector, sys.stdout)
' > "$collector"

as_operator() {
  kubectl -n stackrox \
    --as=system:serviceaccount:stackrox-operator:stackrox-operator-controller-manager \
    --as-group=system:serviceaccounts --as-group=system:serviceaccounts:stackrox-operator \
    --as-group=system:authenticated "$@"
}
if result=$(as_operator create --dry-run=server -f "$collector" -o name 2>&1); then
  printf '%s\n' "$result"
else
  printf '%s\n' "$result" >&2
fi
```

At #2626, expect the positive manifest to be denied by both Kyverno policies. After the corrective GitOps revision is applied, require the same CREATE dry-run to succeed. If the live Collector already exists, CREATE returns `AlreadyExists` after validating admission. Also require a successful dry-run UPDATE in that case. Keep the same private file and shell for both checks.

```bash
rv=$(kubectl -n stackrox get daemonset collector -o jsonpath='{.metadata.resourceVersion}')
jq --arg rv "$rv" '.metadata.resourceVersion = $rv' "$collector" |
  as_operator replace --dry-run=server -f - -o name
```

After the corrective revision is applied, submit a valid but unapproved change using the same CREATE request. Require denial by both `stackrox-pods` and `platform-pod-standards-require-runtime-hardening`. A forbidden impersonation request, a schema error or an existence conflict is insufficient evidence for this negative case.

```bash
jq '.spec.revisionHistoryLimit = ((.spec.revisionHistoryLimit // 10) + 1)' "$collector" |
  as_operator create --dry-run=server -f - -o name
```

### Enrollment health checks

Set `revision` to the approved reconciled main revision in Flux format. Require each check to return true.

```bash
set -euo pipefail
: "${revision:?Set the approved main@sha1 revision}"
kubectl -n flux-system get kustomization stackrox-secured-cluster -o json |
  jq -e --arg revision "$revision" '
    .status.lastAppliedRevision == $revision and .status.lastAttemptedRevision == $revision
    and .status.observedGeneration == .metadata.generation
    and any(.status.conditions[]; .type == "Ready" and .status == "True")'

kubectl -n stackrox get securedcluster stackrox-secured-cluster-services -o json |
  jq -e '
    .status.conditions as $conditions
    | .spec.admissionControl.enforcement == "Disabled"
    and all(["Available", "Deployed", "Initialized"][]; . as $t
      | any($conditions[]; .type == $t and .status == "True"))
    and all(["Irreconcilable", "ReleaseFailed", "Progressing", "ProxyConfigFailed", "Paused"][]; . as $t
      | any($conditions[]; .type == $t and .status == "False"))'

ds=$(kubectl -n stackrox get daemonset collector -o json)
jq -e '.status.observedGeneration == .metadata.generation
  and .status.desiredNumberScheduled == 8 and .status.updatedNumberScheduled == 8
  and .status.numberReady == 8 and .status.numberAvailable == 8
  and (.status.numberMisscheduled // 0) == 0' <<< "$ds"
kubectl -n stackrox get pods -l app=collector -o json |
  jq -e --arg uid "$(jq -r '.metadata.uid' <<< "$ds")" '
    [.items[] | select(.metadata.deletionTimestamp == null
      and any(.metadata.ownerReferences[]?; .controller and .uid == $uid))] as $pods
    | ($pods | length) == 8
    and all($pods[]; .status.phase == "Running"
      and any(.status.conditions[]; .type == "Ready" and .status == "True"))
    and ([$pods[].spec.nodeName] | unique | length) == 8'
```

### Stage 1 namespace PSA adjustment

The foundation patch sets `pod-security.kubernetes.io/enforce=privileged` on `stackrox`. Audit and warn stay `restricted` and all PSA version labels stay `latest`. All three PSA modes stay `restricted` on `stackrox-operator`. The existing Kyverno guard continues to enforce ordinary Pod restrictions and the exact Collector fingerprints. See the [PSA mode definitions](https://kubernetes.io/docs/concepts/security/pod-security-admission/#pod-security-admission-labels-for-namespaces).

#### Post-merge verification

Run the following checks in the approved read-only context from the repository root. Set `revision` to the reviewed reconciled main revision that includes Stage 1, in Flux format (`main@sha1:<full commit SHA>`). Compare the live guard spec with the qualified spec if a pre-merge capture is available. For a rollback, use the reviewed rollback revision and set `enforcement=restricted`.

```bash
set -euo pipefail
guard_spec() {
  kubectl -n stackrox get namespacedvalidatingpolicies.policies.kyverno.io stackrox-pods -o json |
    jq -eS 'select(.metadata.generation == 3 and .status.conditionStatus.ready == true
      and (.status.conditionStatus.conditions | length > 0 and all(.status == "True"))
      and .spec.failurePolicy == "Fail" and .spec.validationActions == ["Deny"]
      and .spec.evaluation.admission.enabled == true) | .spec'
}
revision=REPLACE_WITH_FLUX_MAIN_REVISION
enforcement=privileged
for stage in foundation operator certificates central; do
  kubectl -n flux-system get kustomizations.kustomize.toolkit.fluxcd.io "stackrox-$stage" -o json |
    jq -e --arg revision "$revision" '.status.lastAppliedRevision == $revision
      and .status.lastAttemptedRevision == $revision
      and .status.observedGeneration == .metadata.generation
      and any(.status.conditions[]; .type == "Ready" and .status == "True")'
done
kubectl get namespace stackrox stackrox-operator -o json |
  jq -e --arg enforcement "$enforcement" '(.items | length == 2) and all(.items[];
    .metadata.name as $name | .metadata.labels
    | .["pod-security.kubernetes.io/enforce"] == (if $name == "stackrox" then $enforcement else "restricted" end)
      and .["pod-security.kubernetes.io/audit"] == "restricted"
      and .["pod-security.kubernetes.io/warn"] == "restricted"
      and .["pod-security.kubernetes.io/enforce-version"] == "latest"
      and .["pod-security.kubernetes.io/audit-version"] == "latest"
      and .["pod-security.kubernetes.io/warn-version"] == "latest")'
guard_after=$(guard_spec)
if [[ -n ${guard_before:-} ]]; then
  test "$guard_before" = "$guard_after"
fi

absent() {
  local names
  names=$(kubectl get "$@" --ignore-not-found -o name) && test -z "$names"
}
absent -n kyverno policyexceptions.policies.kyverno.io/stackrox-collector-runtime
absent -n flux-system kustomizations.kustomize.toolkit.fluxcd.io/stackrox-secured-cluster
kubectl -n stackrox get securedclusters.platform.stackrox.io -o json | jq -e '.items == []'
absent -n stackrox deployment/sensor deployment/admission-control daemonset/collector
absent validatingwebhookconfiguration/stackrox

for deployment in central central-db central-worker config-controller scanner-v4-db scanner-v4-indexer scanner-v4-matcher; do
  kubectl -n stackrox rollout status "deployment/$deployment" --timeout=60s
done
kubectl -n stackrox get pvc central-db central-db-backup scanner-v4-db -o json |
  jq -e '(.items | length == 3) and all(.items[]; .status.phase == "Bound")'
```

#### Stage 1 rollback

Open a rollback PR from current `main`. Remove the `patches:` entry that loads `collector-psa.patch.yaml` in `infra/stackrox/foundation/kustomization.yaml` and restore the restricted `stackrox` expectation in `scripts/ci/tests/test_stackrox_qualification.py`. For a squash merge, these two edits can be prepared by reverting the squash commit and keeping the runbook from current `main`.

```bash
stage_one_sha=REPLACE_WITH_STAGE_ONE_SQUASH_SHA
git revert --no-commit "$stage_one_sha"
git restore --source=HEAD --staged --worktree -- docs/runbooks/stackrox.md
kustomize build infra/stackrox/foundation
python3 -m unittest discover -s scripts/ci/tests -p 'test_stackrox_qualification.py' -v
```

Confirm both rendered namespaces enforce `restricted` before merging the rollback PR. Wait for Flux and rerun the post-merge commands with the rollback revision and `enforcement=restricted`. Keep the guard, Central, Scanner, Cilium and RBAC in place. Removing the patch makes Flux reapply the restricted label from the base namespace even with foundation pruning disabled.

### Scheduled backup verification

Verify the ordinary scheduled capture under [#2432](https://github.com/RovxBot/homelab-infra/issues/2432) as an operational follow-up. Use the approved read-only access path and confirm the intended cluster context. In Bash with `kubectl` and `jq`, set `backup_job` to the Job from the ordinary weekly Longhorn capture. Record the archive UID and the three Backup names and UIDs in the private evidence. Each snapshot must be from the selected scheduled capture window.

```bash
set -euo pipefail
kubectl config current-context
backup_job=REPLACE_WITH_SCHEDULED_LONGHORN_JOB_NAME
job_uid=$(kubectl -n longhorn-system get job "$backup_job" -o json |
  jq -er 'select(any(.metadata.ownerReferences[]?;
    .kind == "CronJob" and .name == "longhorn-weekly-system-backup")) | .metadata.uid')
capture_started=$(kubectl -n longhorn-system get "systembackups.longhorn.io/weekly-$job_uid" -o json |
  jq -er 'select(.metadata.labels["homelab.cooked.beer/weekly-system-backup"] == "true"
    and .spec.volumeBackupPolicy == "always" and .status.state == "Ready")
    | .metadata.creationTimestamp')
kubectl -n longhorn-system get "systembackups.longhorn.io/weekly-$job_uid" \
  -o custom-columns=NAME:.metadata.name,UID:.metadata.uid,STATE:.status.state
for claim in central-db central-db-backup scanner-v4-db; do
  volume=$(kubectl -n stackrox get pvc "$claim" -o json |
    jq -er 'select(.status.phase == "Bound") | .spec.volumeName | select(length > 0)')
  backup=$(kubectl -n longhorn-system get volumes.longhorn.io "$volume" -o json |
    jq -er 'select(.status.robustness == "healthy") | .status.lastBackup | select(length > 0)')
  kubectl -n longhorn-system get backups.longhorn.io "$backup" -o json |
    jq -er --arg volume "$volume" --arg since "$capture_started" '
      select(.metadata.labels["backup-target"] == "default" and .status.volumeName == $volume
        and .status.state == "Completed" and .status.progress == 100 and (.status.error // "") == ""
        and .status.snapshotCreatedAt >= $since)
      | [.status.volumeName, .metadata.name, .metadata.uid, .status.snapshotCreatedAt] | @tsv'
done
```

Confirm the recorded snapshot timestamps against the scheduled run. Record success or gaps in the private operational evidence.

### Enrollment rollback

1. Through a reviewed GitOps rollback, remove `secured-cluster.yaml` from the stage resources and remove the stage's `healthChecks` and `healthCheckExprs` that target its disappearing operands. Retain the encrypted registration Secret and Collector exception during cleanup. The enrollment stage prunes the SecuredCluster and gives the existing operator time to remove its Helm-owned Sensor, admission control, Collector, webhook and RBAC. Update the StackRox regression expectations for the cleanup stage. Verify the CR and operands are gone, including the cluster-scoped webhook. Check Central, Scanner V4, ordinary admission and the three storage claims. If cleanup stalls, keep the operator and guard available and review finalizer or RBAC errors before proceeding.
2. Remove the enrollment Flux Kustomization from the home root and remove the Collector exception from the assurance allowlist. Restore the pre-enrollment StackRox and assurance inventory expectations. With `WaitForTermination` the stage prunes the remaining registration Secret and exception. Verify their removal, then revert the foundation PSA patch to restore restricted enforcement. Verify Kyverno assurance and keep the original Central monitoring enabled. Disable the four optional enrollment items and triggers in Zabbix if they were imported, preserving their history.
3. Review any remaining Central registration and retained evidence with the owner. Revoke the single-cluster credential through the supported owner workflow after confirming nothing relies on it. Historical Central data and existing PVCs are outside the enrollment rollback.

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

After Central is healthy, start the approved owner-only forward in a private terminal on the intended cluster context.

```bash
kubectl -n stackrox port-forward --address 127.0.0.1 service/central 18443:443
```

In a private shell at the root of the draft PR checkout, set `ROX_API_TOKEN_FILE` to a protected file holding an authorized short-lived Central API token. Use roxctl 5.0.1, SOPS, `jq` and Python with PyYAML. The command preserves the base64 `data.crs` value from roxctl and sends the plaintext only through the pipeline. [Pinned CRS output format](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/clusterinit/backend/render.go)

```bash
(
  set +x
  set +o history
  set -euo pipefail
  umask 077
  output=secrets/stackrox-registration.enc.yaml
  test ! -e "$output"
  test -r "${ROX_API_TOKEN_FILE:?Set the path to the protected API token file}"
  curl -fsS --noproxy '*' --resolve stackrox.internal.cooked.beer:18443:127.0.0.1 \
    https://stackrox.internal.cooked.beer:18443/v1/ping >/dev/null
  encrypted=$(mktemp secrets/.stackrox-registration.XXXXXXXX)
  trap 'unlink -- "$encrypted"' EXIT
  roxctl -e 127.0.0.1:18443 --server-name stackrox.internal.cooked.beer \
    --token-file "$ROX_API_TOKEN_FILE" \
    central crs generate "cooked-k8s-$(date -u +%Y%m%d%H%M%S)" \
    --max-clusters 1 --valid-for 24h --output - |
    python3 -c 'import sys, yaml
try:
    secret = yaml.safe_load(sys.stdin)
    if (secret["apiVersion"] != "v1" or secret["kind"] != "Secret"
        or secret["metadata"]["name"] != "cluster-registration-secret"
        or set(secret["data"]) != {"crs"} or "stringData" in secret):
        sys.exit("Unexpected StackRox registration Secret")
    crs = secret["data"]["crs"]
    if not isinstance(crs, str) or not crs:
        sys.exit("Unexpected StackRox registration Secret")
except (KeyError, TypeError, yaml.YAMLError):
    sys.exit("Unexpected StackRox registration Secret")
secret["metadata"]["namespace"] = "stackrox"
yaml.safe_dump(secret, sys.stdout)' |
    sops --config .sops.yaml encrypt --filename-override "$output" \
      --input-type yaml --output-type yaml /dev/stdin >| "$encrypted"
  sops filestatus --input-type yaml "$encrypted" | jq -e '.encrypted == true' >/dev/null
  ln -T -- "$encrypted" "$output"
)
```

Uncomment `../../../secrets/stackrox-registration.enc.yaml` in `infra/stackrox/secured-cluster/kustomization.yaml`. Run the StackRox regression suite before committing both files to the draft PR. The registration test requires the encrypted `data.crs` in the enrollment render and the existing age recipient.

```bash
python3 -m unittest discover -s scripts/ci/tests -p 'test_stackrox_qualification.py' -v &&
  git add -- secrets/stackrox-registration.enc.yaml infra/stackrox/secured-cluster/kustomization.yaml
```

Revoke the temporary API token and close the forward. After rollout, check registration consumption and runtime `tls-cert-*` refresh. The operator still reads the CRS for its CA during reconciliation. Retain the encrypted input and verify reconciliation after expiry. Issue a fresh bounded CRS for an approved rebootstrap. Check affected registered clusters before revocation. Keep registry credentials in Central with read-only package scope and rotate independently.

## Admission, network and availability acceptance

The rendered cluster configuration sets both `dynamicConfig.admissionControllerConfig.enabled` and `enforceOnUpdates` to false, with `admissionControllerFailOnError: false`. Static listener flags can remain true. The only rendered validating hook was `k8sevents.stackrox.io` at `/events`, CONNECT on pods, exec, portforward and attach, with Ignore. Verify effective Central cluster settings and this read-only projection through the approved owner path after reconciliation and restart. Check other hooks targeting the namespace too.

```bash
kubectl get validatingwebhookconfiguration stackrox -o json |
  jq '[.webhooks[] | {name, failurePolicy, path: .clientConfig.service.path, rules}]'
```

Reject policy evaluation on CREATE/UPDATE, unexpected mutating hooks, blocking failure behaviour or runtime kill/scale/network remediation grants. Confirm Kyverno and PSA denials still work and normal admitted operations and CONNECT remain unaffected during an approved outage check. Never edit operator-managed hooks. Use existing workload evidence and approved read-only diagnostics. Keep sensitive findings private.

The CRs disable upstream additive NetworkPolicies. Keep Cilium default enforcement and L7 proxy enabled. Verify both directions using observed identities after translation, including local host and remote control planes on 6443, admission 8443 and Sensor 9443. Qualify the webhook path below under [#2350](https://github.com/RovxBot/homelab-infra/issues/2350). Central discovers OIDC metadata over verified TLS at the Kubernetes service-account issuer `https://10.70.60.5:6443`. The VLAN60 API VIP is separate from the Kubernetes API EndpointSlice addresses. Keep the Central app and `central` service account's exact `10.70.60.5/32` egress allowance on TCP 6443 aligned with the issuer. On 28 December 2026 the operator updated the existing Central `KUBE_SERVICE_ACCOUNT` integration in place and reported nine Ready deployments and eight Ready collectors after the policy and issuer corrections. Preserve audience `central.stackrox.io`, expiration one hour, subject `system:serviceaccount:stackrox:config-controller`, and the Configuration Controller role. Central persists the integration. Verify issuer discovery, CA validation, and config-controller authentication without logging tokens or recreating the integration. If connectivity regresses, inspect VIP ownership and translated Cilium identities before changing policy. Check DNS TCP/UDP 53, Central 443 to 8443, Sensor 443 to 8443, scanner 8443, PostgreSQL 5432, kubelet probes and TLS refresh. Require fresh definitions via Central, successful authenticated private and public image scans, and denials for unrelated clients, databases, API consumers and HTTPS destinations. Review any missing token or redirect hostname individually. Do not allow unrestricted web egress.

* **Console** — `stackrox.cooked.beer` behind Cloudflare Access, restricted to the owner operator group with Entra MFA, no bypass. On 14 December 2026 the owner configured Central's separate tenant-specific OIDC provider, and Entra registration and assignment were independently verified. Cloudflare policy simulation allowed one and denied one; an authenticated browser reached the tunnel's intentional 404 at 10:12 UTC. PR #2550 activated the verified-TLS route before the final 404, with scoped Cloudflared egress and Central ingress at translated TCP 8443. Origin SNI remains `stackrox.internal.cooked.beer`; no direct origin DNS record or external Service. The ingress rule is part of the existing foundation policy rather than a separate non-pruned object. The owner confirmed native OIDC login. Role mapping, unauthenticated challenge, direct-origin denial, certificate validation, logout and renewal remain acceptance gates. Retain break-glass local admin. To roll back, remove the public console DNS record first (retain Access protection), then revert this GitOps change and verify the route and both network allows are absent; foundation has pruning disabled, so removing a standalone policy from composition alone would not revoke access. Preserve the existing MCP connector and tiers. No runtime/Collector or storage gate change.
* **Gatus** — after both listeners are healthy, append the patch below to `infra/observability/kustomization.yaml`. Confirm healthy TCP checks and the existing failure/recovery routing. Keep diagnostics and scan contents out of alerts. TCP does not prove freshness.
* **Zabbix** — use existing Deployment discovery, Flux health, certificate and Longhorn coverage. Follow the native health procedure below for Central and Scanner V4. At enrollment acceptance, generate the optional Kubernetes profile signals below. The four items track ready and desired Collector nodes (eight each) and available Sensor and admission replicas (one each). Review the import diff against the installed profile and import only the approved additive change through the existing owner workflow with Delete missing disabled. Confirm each exact series, the five-minute missing-data alarm, and recovery on three fresh expected samples. Check Central connection and runtime freshness independently.

```yaml
patches:
  - path: ../stackrox/monitoring/gatus.yaml
    target:
      group: helm.toolkit.fluxcd.io
      kind: HelmRelease
      name: gatus
      namespace: monitoring
```

### Control-plane access to the exec event webhook

**Draft correction, 2027-01-02.** From the live core runner, a synthetic
WebSocket v5 probe used the controller service account, the normal API
service and a restricted disposable job pod. Pinning one connection at a
time to each API backend kept the request URL and TLS verification the same.
Nine of fifteen API Service samples took about 12 seconds to upgrade. The
two cross-node backends took 12.01–12.07 seconds for the first response
byte after the HTTP request was written. The backend local to the webhook
took 14–36 milliseconds. The API
servers reported `k8sevents.stackrox.io` timeouts. Cilium recorded denied
TCP SYNs to the webhook backend on 8443 from the cross-node control planes'
Cilium router addresses with the `remote-node` identity. Shell stdin and
tar input finished in under 12 ms after sending started. Exit status
arrived within 208 ms of upgrade and WebSocket close took under 0.1 ms. The fixture and temporary controller probe
were removed.

The Cilium chart enables label-based node identities and retains only the
control-plane role label for classification. The StackRox rule uses that
label to admit TCP 8443 on the admission-controller workload and service
account. The local and standard API identities retain their existing path.
The webhook remains registered for CONNECT events with its existing
failure policy and timeout.
[Cilium node policies](https://docs.cilium.io/en/stable/security/policy/layer3/#node-based)

Qualify during a reviewed Cilium maintenance window. Wait for the Cilium
DaemonSet rollout and health checks, then verify that the remote control
planes' router addresses resolve to node identities with the control-plane
label. Repeat the restricted controller-side probe against every API
backend and the API Service. Require the upgrade to complete within one
second for the no-stdin, shell-stdin and archive cases, correct stdout and
exit codes, and no new event webhook timeouts during the sample. Verify a
CONNECT event reaches StackRox and that an unrelated worker host is denied
on the webhook port. Verify existing Cilium connectivity canaries across
the rolling restart. Revert the paired Git changes to restore the previous
policy and agent configuration if qualification fails. Wait for both Flux
reconciliations and the agent rollout, then repeat the policy and
connectivity checks.

### Registry CDN redirect qualification

Status: proposed, pending owner-approved merge and runtime qualification under #2345. Registry redirects require matching entries in both `toFQDNs` and the TLS `serverNames` list of the existing registry HTTPS rule. The December 2026 correction adds only `production.cloudfront.docker.com` and `cdn.registry.k8s.io` for Central, Scanner V4 Indexer and Sensor. Retain the namespace isolation, existing destinations, DNS inspection and TCP 443 restriction. Do not allow CDN IP ranges, wildcard CDN names or general internet egress.

After reviewing CI and explicitly approving the merge, use the owner's trusted workstation:

```bash
flux --context entra@homelab reconcile kustomization stackrox-foundation --with-source
kubectl --context entra@homelab -n stackrox get cnp stackrox
kubectl --context entra@homelab -n stackrox get cnp stackrox -o yaml
kubectl --context entra@homelab -n stackrox get pods
```

Verify the applied Flux revision includes the reviewed commit, the policy is Valid, and both names appear in both lists under the unchanged selector. From Central, check HTTPS with certificate verification; any HTTP response (including 403/404 at the CDN root) demonstrates connectivity only, not successful blob access. If curl is absent, use approved existing diagnostic tooling rather than installing software or changing pod privileges.

```bash
kubectl --context entra@homelab -n stackrox exec deploy/central -c central -- \
  sh -c 'for h in production.cloudfront.docker.com cdn.registry.k8s.io example.com; do
    printf "%s " "$h"
    curl --noproxy "*" --connect-timeout 5 --max-time 15 -sS -o /dev/null \
      -w "HTTP=%{http_code}\\n" "https://$h/" || echo "connection failed"
  done'
```

Require successful verified HTTPS to both CDNs and failure to reach the unrelated host (confirm DNS resolution and a working external control before treating failure as policy proof; corroborate with Cilium policy verdicts). Repeat from Indexer and Sensor where existing tooling permits. Confirm fresh post-change image assessments for affected Docker Hub and Kubernetes registry digests in the private StackRox console, including successful metadata and vulnerability processing, rather than clearing historical errors or relying on pod readiness. Check Central logs for new CDN timeouts and the existing StackRox health and freshness checks in Zabbix. Keep coverage acceptance open if scans remain incomplete. No application or scanner restart is required for the policy update itself.

Rollback: revert the reviewed policy commit through Git, then reconcile the same foundation Kustomization and verify the two permissions are removed without changing the existing rules. Do not delete the CNP or suspend Flux. A rollback restores the previous restriction and may reintroduce the scanning gap.

### Registry origin and integration qualification

Follow-up to #2677 under #2345. The Docker Hub V4 indexer logs show a TCP timeout to `index.docker.io/v2/`; the previous rule permits `registry-1.docker.io` but not the former name. Central also reports no matching registry integration for `container-registry.oracle.com`, `docker.gitea.com`, `nvcr.io` and `lscr.io`. These four exact origins are prerequisites to qualifying integrations, not proof of a network drop. This change adds only those five names to the existing TCP 443 FQDN and SNI lists; it does not configure integrations, credentials, redirect wildcards or other permissions. Ignore intentionally invalid synthetic fixture domains.

After approved merge:

1. Verify foundation Ready at the reviewed revision and the live Cilium policy Valid, with the five names in both lists under the existing Central/Indexer/Sensor selector. Keep all default-deny and unrelated egress restrictions.
2. Using existing in-container diagnostic utilities only, test certificate-verified HTTPS against each registry's `/v2/` from the selected components. A 401 challenge or other HTTP response establishes transport, not scan success. Corroborate failed connections with Cilium flow verdicts; inspect exact challenge/redirect domains before proposing additional rules. Repeat the unrelated-host negative control from the preceding section.
3. Under separate owner approval in private Central, review existing **Platform Configuration → Integrations → Image Integrations**. Add only the missing exact registries as generic Docker/OCI integrations, prefer anonymous public reads where supported or a dedicated read-only registry credential where required. Do not disable TLS verification, reuse administrator credentials or publish tokens; test each integration. Avoid duplicate integrations.
4. Confirm fresh image-level assessments on the deployed digests (including the Oracle MySQL 8.4 and Immich PG19 runtime), and verify current Docker Hub, Gitea, NVIDIA and LinuxServer image coverage. Compare scan time, digest, CVE/package/installed/fixed version, severity source and fixability; preserve unresolved findings and distinguish retained historical images from running deployments. A healthy pod or successful definitions update alone is not scan acceptance. Review node inventory separately; never permit a fake registry or disable node scans solely to hide errors.
5. Check Central/Indexer/Matcher logs and existing Zabbix timestamp and scanner-assessment items. Unknown integration telemetry is not evidence of health. No application restart, scanner restart, database change or wider permission is required by the policy change.

Rollback by reverting the reviewed Git change and verifying the original rule after reconciliation. Remove only newly created integrations under separate approval if needed. No vulnerability exceptions are implied.

### Gitea image registry migration

**Status — implemented in Git, pending production qualification.** Scanner V4 in StackRox 5.0.2 requires a blob `Content-Type` header that `docker.gitea.com` omits. Gitea, both runner controllers, the repository protection job and the Gitea MCP deployments now pin the corresponding `docker.io/gitea/` Linux/AMD64 manifests at the same versions. [Tracking issue #2345](https://github.com/RovxBot/homelab-infra/issues/2345) · [Epic #2828](https://github.com/RovxBot/homelab-infra/issues/2828)

The 30 December 2026 registry check verified the four Docker Hub manifest digests and Linux/AMD64 image configs. Docker Hub returned `Content-Type: application/octet-stream` for the config reads and all 37 layer HEAD requests. A layer GET from each image also returned that header after the redirect to `production.cloudfront.docker.com`. Helm chart 12.7.0 rendered the new Gitea reference in the main container and all three init containers.

The Gitea, runner and MCP AMD64 manifests match the previous pins. Both registries now publish `runner-images:ubuntu-24.04` with AMD64 digest `sha256:d62b73b6261301108551bc781762857fc95dde2577d6028c62db0d8b0d41ac68`, while the prior Git pin selects `sha256:e86c38c46d6b039ad439b3198bd26226236212f52123f7e5ffcd3f4e2ffe6a64` with different config and layer digests. Review this image change before merge.

After approved rollout, confirm the affected workloads are healthy at the reviewed revision, including a successful repository protection job. Verify a fresh, complete Scanner V4 assessment for each deployed Docker Hub digest in private Central. Check for registry or CDN errors if an assessment remains incomplete. A Git revert restores the prior image references and the original scan failure.

### Kubernetes coverage items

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

The first-consumer ingress rule is active in the owning StackRox foundation policy. The owner verified the private hostname using normal TLS, the Cilium-allowed Zabbix-to-Central TCP 8443 path, and explicit denied paths from the frontend identity; the native Zabbix template was then activated. The controlled CoreDNS fixture established non-leakage with a synthetic upstream, but direct production DNS query-payload leakage was not independently observed. See [#2554](https://github.com/RovxBot/homelab-infra/issues/2554) and [#2345](https://github.com/RovxBot/homelab-infra/issues/2345).

### Import, verify and activate with owner approval

1. Generate the template and run the focused tests with Python, PyYAML and Node.js. The disposable native qualification also needs Docker and OpenSSL. In Zabbix, import the YAML under **Data collection → Templates**. In the import preview, enable **Create new** only for template groups. Enable creation and updates for the template, items, triggers and value maps. Leave **Delete missing** off. Confirm the preview contains just the StackRox template in `Templates/Homelab` and the token macro is an empty **Secret text** declaration.

   ```bash
   work=$(mktemp -d)
   python3 scripts/zabbix/build_stackrox_profile.py --output "$work/stackrox.yaml"
   python3 -m unittest discover -s scripts/tests -p test_zabbix_stackrox.py
   python3 scripts/tests/fixtures/zabbix/qualify_stackrox.py
   ```

2. Follow the separately reviewed first-consumer activation in the [private DNS runbook](https://github.com/RovxBot/homelab-infra/blob/main/docs/runbooks/private-dns.md#first-consumer--zabbix-server). The one new Central permission allows `zabbix/zabbix-api-reader` with app label `zabbix-server` to reach `stackrox/central` with app label `central` at translated TCP 8443. It lives in the existing foundation policy so Git revert revokes it even with pruning disabled. Recheck effective policies before merge; keep broader candidates unenrolled.
3. The shared Git-owned internal resolver supersedes the historical attended Talos CoreDNS patch example; do not apply that example. Only the Zabbix server Pod opts in to `10.96.0.53` using the captured Kubernetes search list and ndots. Require production acceptance and unchanged ordinary DNS before authorizing token linkage.

4. With approved read-only access to the Zabbix server pod, compare `getent hosts stackrox.internal.cooked.beer` with the current Central Service address. Run the template’s anonymous ping HTTP item test from the Zabbix server against the exact HTTPS hostname with peer and hostname verification enabled. Require the projected result `1`. Confirm TCP 8443 and both identities in Cilium verdicts, test denial from an approved pod outside the Central allowlist and confirm public resolvers have no origin address. Verify the Cloudflare console, Zabbix frontend/MCP and existing Kubernetes collection still work. Remove any temporary test resources. [CoreDNS exact name rewrite](https://coredns.io/plugins/rewrite/) · [Cilium default enforcement](https://docs.cilium.io/en/stable/security/policy/intro/)
5. Open existing host `cooked-k8s` (10821) through the private Zabbix UI. Record its current linked templates. Set a host macro `{$STACKROX.TOKEN}` of type **Secret text** with the scoped Central credential. Then add **Homelab Security - StackRox** to the existing set of templates and save. The host continues to be monitored directly by the Zabbix server. Leave the default HTTPS URL in place. Preserve existing host settings, macros and template links. In **Latest data**, confirm all seven dependent values and advancing collection clocks after configuration sync. Verify existing Deployment history and template links. Review notification routing for `component=stackrox`. Keep the uninitialized event open until a fresh actual assessment arrives. Use the private Central console for details. [Zabbix secret macros](https://www.zabbix.com/documentation/8.0/en/manual/config/macros/secret_macros)

Production acceptance on 19 December 2026: the owner confirmed anonymous verified-TLS ping projected `1`, then configured the scoped Secret text macro and template linkage. Read-only Zabbix MCP returned five consecutive one-minute samples on all seven dependent items, 12/12 items enabled and supported, zero item errors, and a correctly open Scanner V4 `UNINITIALIZED` problem (event 891). Scanner assessment recovery, notification delivery and cluster vulnerability/runtime coverage remain separate gates. [Live ingestion evidence](https://github.com/RovxBot/homelab-infra/issues/2345#issuecomment-7856593957).

### Rotate the token

Create a replacement API token in Central with the same `Zabbix-Monitoring` role and an approved expiry. Replace the host-level Secret text value in the private Zabbix UI. Wait for a new post-change sample on all six dependents of the four protected polls and verify they contain validated evidence. Revoke the old token after the check. If validation fails while the old token is valid, restore it from the approved vault, verify collection and revoke the replacement. Keep token values out of templates, shell history, logs, tickets and exported troubleshooting bundles. The anonymous ping can stay up during token loss.

### Roll back native health

Disable the five `stackrox.*.http` items and the StackRox triggers on `cooked-k8s` to retain the dependent item IDs, history and event records. If detaching the template, use **Unlink** to keep its inherited entities and history. Avoid **Unlink and clear**. Verify existing Kubernetes collection continues and revoke the StackRox token, then remove its host macro.

Revert the promoted Central ingress rule through Git and confirm the Zabbix route is denied while the existing console path works. Revert the Zabbix Pod DNS override and its resolver dependency if withdrawing first-consumer adoption. Recheck ordinary Kubernetes DNS and existing telemetry. Keep the shared private alias, resolver and independent Gatus/Zabbix monitoring available; do not edit the Talos CoreDNS ConfigMap. Foundation uses in-place policy reconciliation because pruning is disabled.

## Zabbix Security Operations reporting

- Intended Wiki destination [Zabbix Security Operations](https://github.com/RovxBot/homelab-infra/wiki/Zabbix-Security-Operations)
- Tracking [#2345](https://github.com/RovxBot/homelab-infra/issues/2345) under [#2340](https://github.com/RovxBot/homelab-infra/issues/2340), with [Zabbix #2342](https://github.com/RovxBot/homelab-infra/issues/2342), [Kyverno #2139](https://github.com/RovxBot/homelab-infra/issues/2139), [Gatus #2134](https://github.com/RovxBot/homelab-infra/issues/2134) and [migration acceptance #2347](https://github.com/RovxBot/homelab-infra/issues/2347)
- Status **implemented**, with owner-approved production qualification in progress. The owner confirmed all three reporting masters and all four StackRox workload coverage items returned live data. The initial dashboard is installed as ID `439` and all four pages render. The revised layout awaits owner application and visual acceptance. [PR #2629](https://github.com/RovxBot/homelab-infra/pull/2629)

StackRox owns investigations, vulnerability deferrals and false-positive decisions. Zabbix owns aggregate operational problems and acknowledgment. Use the authorized GitHub or private Gitea workflow for remediation. Keep values and evidence inside the private monitoring and investigation paths.

### Signal scope and polling cost

| Signal | StackRox 5.0.1 contract and interpretation |
| --- | --- |
| Workload CVEs and fixability | The Central console's GraphQL API at `POST /api/graphql` uses `imageCVECount` to count distinct CVE names matching each filter. Each bucket uses the exact `Severity` enum, `Vulnerability State:OBSERVED`, and, for the fixable subset, `Fixable:true`. One CVE can match multiple severity buckets across separate records. These counts are independent of the number of affected images or image/CVE combinations. Approved deferrals and false positives leave the observed scope. That transition represents disposition in StackRox and can occur without an image change. [Resolver and scope](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/graphql/resolvers/image_cve_core.go) · [Distinct count implementation](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/views/imagecve/view_impl.go) |
| Affected inventory | `imageCount` and `deploymentCount` each count entities once for the combined observed critical/important filter. The cluster filter and access scope are `cooked-k8s` across all its namespaces. Console views may add system-namespace, activity or state filters. Match these filters explicitly during acceptance. [Console count queries](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/ui/apps/platform/src/Containers/Vulnerabilities/WorkloadCves/Overview/VulnerabilitiesOverview.tsx) |
| Scan coverage | `imageCount` establishes the inventory cardinality. One bounded `images` page at offset 0 requests only ID and scan timestamp, capped at 250 image records. The parser checks count equality and unique IDs, discards IDs, counts null timestamps separately and flags scans at least seven days old. Above the cap, or on an incomplete, inconsistent or duplicate page, the sample is unknown. This bounds work and avoids mixing live offset pages. A scan timestamp establishes Central's stored scan record. Authenticated scanning and image visibility beyond Central's enrolled workload inventory require independent evidence. [Pagination](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/graphql/resolvers/inputtypes/pagination.go) · [Scan timestamp](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/graphql/resolvers/images_v2.go) |
| Policy violations | `violationCount` counts active Central alert entities by low, medium, high and critical policy severity, separately for `DEPLOY` and `RUNTIME`. Central owns alert deduplication and resolution. Separate 24-hour activity counts use `Violation Time:<1d` in `deployCriticalRecent` (active critical deploy) and `runtimeHighRecent` (active high or critical runtime). Central rejected `<24h` during production qualification. The timestamp is mutable, while first occurrence is a separate field without a supported count filter for this use. There is no first-seen CVE or violation metric in this profile. [Violation resolver](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/graphql/resolvers/violations.go) · [Violation timestamps](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/proto/storage/alert.proto) · [Relative time query](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/pkg/search/postgres/query/time_query.go) |
| Coverage and freshness | The cluster query requests only name, Central's Sensor health enum and last-contact timestamp. One result with the exact name is required. Continue using the four existing Kubernetes items for Collector desired/Ready, Sensor and admission-control availability. Admission pod availability is compatible with detection-only mode. Continue using the existing definitions timestamp and Scanner V4 assessment. Runtime counts describe recorded policy alerts. Per-node event capture and Cilium enforcement health have no qualified aggregate in this dashboard. [Cluster resolver](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/graphql/resolvers/clusters.go) · [Cluster health schema](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/proto/storage/cluster.proto) |

The three masters add 46 verified-TLS HTTP requests per hour at steady state, excluding operator tests. Workload queries run every 15 minutes, violations every five minutes and Sensor health every two minutes. Each has a ten-second timeout, no redirects and a 128 KiB preprocessing bound. Central's API limiter defaults to disabled across the server. Budget for up to three coincident requests from this profile and inspect the deployed limiter and ordinary Central/Zabbix load during acceptance. A throttled or failed request records unknown evidence. The masters retain only projected aggregate JSON for one day. Dependent items retain 30 days of history and numeric count trends for 90 days. The theoretical ceiling is 7,584 history rows/day at steady cadence, before housekeeping overrides. Current count dashboards use history so gaps remain visible. [Central limiter settings](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/pkg/env/rate_limit.go)

### Owner permission and API qualification

1. In private Central, open **Platform Configuration → Access Control**. Create a permission set named `Zabbix-Security-Reporting` granting **Read** on exactly **Alert**, **Cluster**, **Deployment**, and **Image**. Leave every other resource at **No access**, including Secret, Administration, Integration, Access, Detection and CVE. The GraphQL resolvers authorize count and scan fields against Image, affected deployments against Deployment, violations against Alert and cluster health against Cluster. Permissions are resource-level and also permit other reads of those resources inside the access scope. [Resolver authorization](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/central/graphql/resolvers/resolver.go) · [Resource scope definitions](https://github.com/stackrox/stackrox/blob/082610631e11bef530bb3fb2b5d8bae7fe54ce51/pkg/sac/resources/list.go)
2. Under **Access Scopes**, create `Zabbix-cooked-k8s`. Include only cluster `cooked-k8s`, with all namespaces in that cluster and no global namespace selector or other cluster. In **Roles**, create `Zabbix-Security-Reporting` with that permission set and scope. Review the effective scope before issuing a token. A narrower namespace assignment can yield a valid lower count, so a successful response alone cannot prove all intended namespaces were queried.
3. In **Platform Configuration → Integrations → API Token**, generate an expiring token selecting only the new role. Store it in the approved vault. The existing Administration Read and Integration Read token stays on `{$STACKROX.TOKEN}`. Put the reporting token only in `{$STACKROX.REPORTING.TOKEN}` as a host-level Zabbix **Secret text** macro after approval. Keep both credentials out of template exports, API logs, shell arguments and tickets.
4. Before the production import, run the following read-only qualification from the trusted private network, with the same Central TLS trust as Zabbix. The commands use the actual generated query and preprocessing script and print just sanitized aggregates. An HTTP authorization failure or GraphQL error blocks activation for that source. Compare the two initial vulnerability snapshots and the violation/health replies privately with console filters and timestamps. If the inventory exceeds 250 records, qualify a new bounded approach before enabling reporting.

```bash
set -eu
umask 077
work=$(mktemp -d)
trap 'unset reporting_token; rm -rf "$work"' EXIT
PYTHONPATH=scripts/zabbix python3 - "$work" <<'PY'
from pathlib import Path
import sys
from build_stackrox_profile import TIMESTAMP
from stackrox_security import SOURCES, graphql_body, parser

work = Path(sys.argv[1])
for source in SOURCES:
    (work / (source + '.json')).write_text(graphql_body(source))
    project = 'function project(value) {\n' + parser(source, TIMESTAMP) + '\n}\n'
    (work / (source + '.js')).write_text(project + '''
try {
    const result = JSON.parse(project(require("fs").readFileSync(0, "utf8")));
    if (result.ok !== 1) throw Error();
    console.log(JSON.stringify(result));
} catch (_) {
    console.error("Reporting response did not qualify");
    process.exitCode = 1;
}
''')
PY
IFS= read -rsp 'StackRox reporting token: ' reporting_token
printf '\n'
[[ $reporting_token =~ ^[A-Za-z0-9._-]+$ ]]
set -o pipefail
for source in vulnerability violation sensor; do
    printf '%s\n' "$source"
    printf 'header = "Authorization: Bearer %s"\n' "$reporting_token" |
        curl -qfsS --config - --max-time 10 --proto '=https' \
            --header 'Content-Type: application/json' --data-binary @"$work/$source.json" \
            https://stackrox.internal.cooked.beer/api/graphql |
        node "$work/$source.js"
done
```

### Proposed problems and recovery

All new alerts use one native problem identity per trigger. Two valid polls within the specified freshness window must agree for finding or recovery decisions. Source warnings suppress dependent transitions during a known collection outage. Invalid payloads refresh only the evidence state. An old count during an outage is historical evidence. A valid zero is distinguishable from unknown and from stale polling. Sensor trust additionally requires a current `HEALTHY` enum and last contact under five minutes old.

| Native problem | Proposed severity and opening condition | Recovery gate |
| --- | --- | --- |
| Fixable critical workload CVEs active | High after two positive polls (15-minute cadence). The initial baseline qualifies. | Two valid zeros, two complete nonempty scan inventories with timestamps younger than seven days, fresh definitions under 24 hours and current Sensor contact. |
| Critical deploy violations active | High after two positive five-minute polls, including findings already present at activation. | Two valid zeros with current Sensor contact. |
| High or critical runtime violations active | High after two positive five-minute polls. Use the 24-hour widget to triage recent activity. | Two valid zeros with current Sensor contact. Time aging alone leaves active violations in the aggregate. |
| Sensor unhealthy or contact stale | High after two two-minute responses agree that Sensor health is outside the accepted state or contact is stale. | Two healthy responses with current last contact. |
| Image scan coverage incomplete or stale | Warning after two polls with a gap, an empty inventory or a scan at least seven days old. | Two complete, nonempty, fresh scan inventories and current Sensor contact. |
| Reporting unavailable, per source | Warning after two invalid samples or strict no-data beyond 18 minutes for vulnerability, 390 seconds for violations, or 180 seconds for Sensor. | Two fresh validated responses for that source. |
| Existing coverage and definitions problems | The Kubernetes profile alerts after three polling failures or five minutes without telemetry. Definitions use the existing 24-hour Warning and 48-hour High thresholds. | Existing template recovery expressions apply. |

Review action tags `scope=security-operations`, `component=stackrox` and `signal` privately before routing. During qualification, exclude the reporting events from outbound actions. For the approved route, use **Alerts → Actions → Trigger actions** with private recipient media and an action condition matching the scope and component. Acknowledge in **Monitoring → Problems**, assign triage through the approved private route and use native operation steps for owner escalation if the problem remains open. Configure recovery operations only after demonstrating fresh recovery. Zabbix acknowledgment, maintenance or suppression changes operator handling. Confirm the native StackRox resolution or risk disposition before recording remediation. Use **Investigate in StackRox** from the dashboard's Problems event menu to open the relevant native console.

### Import, render and accept

1. Run the focused tests and generate the template. Record the commit and export SHA-256 for owner-approved production qualification.

   ```sh
   python3 -m unittest discover -s scripts/tests -p test_zabbix_security_operations.py
   python3 -m unittest discover -s scripts/tests -p test_zabbix_stackrox.py
   python3 scripts/zabbix/build_stackrox_profile.py --security-operations --output /tmp/stackrox-security.yaml
   sha256sum /tmp/stackrox-security.yaml
   ```

2. Obtain owner approval for the Zabbix changes. Record the IDs and history clocks on host `cooked-k8s` (10821), link state of the original health template and presence of the four Kubernetes coverage items. Confirm the Kyverno host items and the independent `homelab-kyverno-assurance` host. If missing, follow the existing import and acceptance steps for the [Kubernetes coverage](#kubernetes-coverage-items) and [Kyverno profiles](https://github.com/RovxBot/homelab-infra/blob/main/docs/runbooks/zabbix-kyverno-security.md).
3. In **Data collection → Templates → Import**, select the generated file. Use **Create new** for template groups, and **Create new** plus **Update existing** for templates, items, triggers and value maps. Leave all **Delete missing** options off. Confirm the diff adds the three masters and their dependents, the reporting triggers and empty Secret text macro only. On host 10821 create the reporting macro with the approved credential. Preserve the existing health macro, TLS URL and links. Reimport the same file and verify template, item and trigger identities and existing history remain intact.

   For the `<1d` correction to an existing import, verify the export SHA-256 and preview the reimport with **Update existing** enabled and all **Delete missing** options off. The expected change is the request body of `stackrox.security.violation.snapshot`. Verify that template, item and trigger identities and existing history are preserved. Check two consecutive five-minute violation polls for `ok: 1`, fresh values for both recent counts and agreement with matching StackRox console filters.

4. Follow [Update and review the dashboard](#update-and-review-the-dashboard) for dashboard-only changes. For an initial installation, omit `--dashboard-id` and use `--apply` only after confirming there is no dashboard with the generated name. The generator requires an explicit matching ID when that name already exists.
5. Wait for two consecutive qualified production samples from each new master. Compare the same cluster, namespaces, states, severity, fixability, lifecycle stage and time window in the native console. Verify clock advancement, zero unsupported items, bounded poll latency, server queue and preprocessing impact. Confirm Kubernetes Collector desired and Ready counts and Sensor contact independently. Review scanner assessment, definition age and scan timestamp coverage separately. Preserve a sanitized evidence record with acceptance time, exported hash, sample clocks, match status and owner. Keep names, CVE IDs, private counts and notification payloads out of public issues.
6. Confirm an aggregate open problem retains the same event ID after repeat polling and can be acknowledged privately. In production, with approval, observe a genuine finding's ordinary resolution or use a deliberately bounded reporting-token withdrawal and replacement to demonstrate API loss and fresh recovery. Verify that confirmed findings stay open through API failure, and that the existing health credential remains functional. Keep actual remediation, authenticated scan completeness, per-node event capture, notification delivery and retirement tracked until independently accepted.

### Update and review the dashboard

The generator uses native Zabbix 8.0 Problems, Item history, Item value, Pie chart and Graph widgets. Field forms were checked against the 8.0.0 frontend source, which allows `decimal_places=0` on Item value despite the range listed in the API reference. [Item value form](https://github.com/zabbix/zabbix/blob/8.0.0/ui/widgets/item/includes/WidgetForm.php) · [Item history form](https://github.com/zabbix/zabbix/blob/8.0.0/ui/widgets/itemhistory/includes/WidgetForm.php) · [Pie chart fields](https://www.zabbix.com/documentation/8.0/en/manual/api/reference/dashboard/widget_fields/pie_chart) · [Graph fields](https://www.zabbix.com/documentation/8.0/en/manual/api/reference/dashboard/widget_fields/graph) · [Problems fields](https://www.zabbix.com/documentation/8.0/en/manual/api/reference/dashboard/widget_fields/problems)

1. Before applying a revision, save the current dashboard API readback with pages, owner and sharing to approved private storage. From the owner's trusted workstation, open the existing Kubernetes port-forward and leave it running through preview and update. A trusted HTTPS Zabbix API URL ending in `/api_jsonrpc.php` also works without `--allow-loopback-http`.

   ```sh
   kubectl -n zabbix port-forward --address 127.0.0.1 svc/zabbix-frontend 8080:80
   ```

2. From the repository root in a second terminal on the same workstation, preview the dashboard with an expiring API token that can read both source hosts and their items. Enter the token at the hidden prompt. The preview resolves existing item IDs and writes credential-free JSON. The HTTP option allows only the literal host `127.0.0.1` and disables proxy use for this connection.

   ```sh
   umask 077
   dashboard_dir=$(mktemp -d)
   python3 scripts/zabbix/build_security_operations_dashboard.py \
       --api-url http://127.0.0.1:8080/api_jsonrpc.php --allow-loopback-http \
       --output "$dashboard_dir/dashboard.json"
   ```

3. After owner approval, use an expiring dashboard owner token with edit access for the update. The generator requires an exact match to the existing private dashboard and replaces its pages. It leaves dashboard ownership, privacy, sharing and slideshow settings in place. This dashboard-only update requires no template reimport. Verify it reports `Dashboard ID 439` and the existing private dashboard remains the only matching dashboard.

   ```sh
   python3 scripts/zabbix/build_security_operations_dashboard.py \
       --api-url http://127.0.0.1:8080/api_jsonrpc.php --allow-loopback-http \
       --output "$dashboard_dir/dashboard.json" --apply --dashboard-id 439
   ```

4. Open all four pages at the usual operator viewport. Confirm status text, timestamps and graph legends are readable, counts display as whole numbers, and the dashboard owner and sharing match the saved readback. Check these panels against the existing item history and active problems.

   - **Overview** starts with active security and evidence problems in descending severity, including suppressed problems. Use **Investigate in StackRox** from the Problems event menu where available. Compare the latest vulnerability poll to the adjacent coverage doughnut. The sectors count images with and without a scan timestamp. Scan age is tracked separately. The chart can retain the previous validated snapshot for up to 18 minutes after its sample clock. A failed poll or missing response row makes the chart historical. A validated poll with zero images represents an empty inventory.
   - **Workload CVEs and scans** shows observed and fixable CVEs in separate graphs, with red for critical and orange for important. Inspect workload impact and stale scan counts in the latest-poll tables.
   - **Deploy and runtime violations** compares active counts by stage using the same severity colours on both graphs. The 24-hour activity counts have their own latest-poll row. The graphs use history and leave detected gaps unfilled.
   - **Kyverno** retains the per-Pod cumulative admission denial graph, admission coverage and independent assurance observations. Check active evidence problems and the observation time before acting on exception counts.
   - **Evidence** is tied to poll clocks in the latest rows and cards. A failed poll has a mapped unknown response and blank dependent fields. A table with no recent samples or a card showing **No data** indicates unavailable evidence. An epoch date in definitions or Sensor contact is the source's missing-timestamp sentinel. A recent response confirms receipt and validation of that payload. Check the Sensor contact, definitions age and open telemetry problems separately.

5. For a layout rollback, regenerate the prior reviewed layout with its generator revision and apply it to dashboard `439`. Compare the resulting pages and sharing to the saved readback. This replaces the page layout, including edits made directly in the UI. Remove the temporary preview JSON, expire the owner token and stop the port-forward with Ctrl+C when finished.

### Reporting rollback

Disable only the three `stackrox.security.*.snapshot` masters and their reporting triggers on host 10821, keeping the inherited item IDs and history. Disable the approved reporting action, if enabled, and remove the dedicated dashboard after recording any operational evidence required for review. Revoke the reporting token, remove its host macro and retire the dedicated Central role, scope and permission set if unused. Verify the five original Central health polls, Kubernetes coverage and Kyverno monitoring continue. A disabled trigger or removed dashboard is an operator withdrawal of monitoring. Preserve the event history and leave the retirement decision in #2347.

## Rollback and recovery

1. Freeze promotion on any failed gate. For exposure failures deny at Access first, withdraw the route and origin allow through their Git owners, then verify denial. Withdraw Gatus checks and disable only the optional Zabbix item if intentionally taking the service offline.
2. Revert the affected CR, RBAC, policy or release input to a reviewed compatible revision. Flux pruning is off and deletion orphans resources. Removing a Flux entry or suspending it leaves the operator and workloads running. If necessary, use a reviewed `stackrox.io/pause-reconcile: "true"` CR annotation to contain operator changes. This does not stop running pods or hooks. Keep the operator, guard and connectivity available for repair. Never delete Central while SecuredCluster can fall back to a local scanner. Do not assume a chart downgrade reverses database migrations.
3. For data loss, stop writes using the approved incident plan. Inventory claim-to-PV-to-Longhorn mappings, exact completed B2 IDs and timestamps, Central application backup and matching CA, signing, database and integration material in protected storage. Never regenerate Central identity over existing data. If keys or a consistent recovery point are unavailable, stop for owner recovery review.
4. Under separate restore approval, follow [Longhorn recovery gates](https://github.com/RovxBot/homelab-infra/issues/2341) to restore to distinct targets, preserve originals and verify three healthy distinct replicas. Use a compatible StackRox release and the matching Central application restore procedure. For externally restored Central claims use the operator's claim-name-only mode, including its derived backup name. Do not specify size or storage class on unowned claims. Review Scanner DB ownership and recovery separately before switching. Verify identity, policies, registry access, scanner freshness, connected Sensor, admission behaviour, eight Collectors and monitoring before reopening Access.
5. Retirement requires explicit approval and a verified restore. Plan SecuredCluster before Central, then operator and finally namespace resources. Review webhook/finalizer removal and PVC ownership first. Longhorn uses Delete reclaim. Never delete claims, remove finalizers, bulk-clean snapshots or resume maintenance as a rollback shortcut. Preserve failed evidence privately and inventory any orphaned resources before cleanup.
