# MetalLB controller-only activation / staged Jellyfin LAN HTTPS

Current stage: native speakers active; pool-only enrollment follows the
operator's address reservation confirmation. The history and qualification
commands below distinguish controller, speaker, pool and VIP activation.

PR #2820 staged all resources. The controller-only activation change enrolls
only the controller HelmRelease and CRDs in the production Flux entrypoint.
Speaker, memberlist, FRR, FRR-K8s, pool, advertisements and Jellyfin LAN Service
remain disabled or unenrolled. No address allocation, DNS, firewall, existing
media listeners, NodePort 32096, Cloudflare routes, Tuppr or CronJob changes.
Do not apply the bundle directly; merge only after the controller CI gate passes.

## Recorded qualification

- VLAN60 is 10.70.60.0/27, gateway .1, broadcast .31. UniFi DHCP mode
  None; its VLAN60 client inventory displayed .10, .12–.18 only, 8 clients.
  No visible leases or registered clients occupy .20–.29. This is not proof
  that an offline or statically configured host cannot conflict.
- Kubernetes: eight Ready nodes; kube-proxy v1.35.12 and Cilium v1.19.6
  DaemonSets 8/8. Repository Cilium uses Geneve and kubeProxyReplacement=false;
  no live LoadBalancer Services observed. No dataplane change is proposed.
  kube-proxy command explicitly sets --proxy-mode=nftables; all eight logs
  showed nftables activity. IPVS-specific strictARP is not applicable. Live
  Cilium confirms kube-proxy replacement and host firewall disabled, Geneve
  tunnel routing. On 2026-12-29 the uploaded qualification and fresh MCP
  snapshot confirmed 58/58 Flux Kustomizations and 10/10 HelmReleases Ready
  at main 9719f258 (suspended Tuppr retains its earlier revision). Tuppr
  Kustomization and HelmRelease and all 16 CronJobs remain suspended.
  The .20–.29 ARP test was on VLAN90 and is not valid VLAN60 evidence.
- Existing ClusterIP jellyfin-internal (10.97.74.109), private DNS and
  jellyfin-origin-tls remain unchanged. Existing public URLs remain unchanged.
- Proposed pool 10.70.60.20–29; only explicitly labelled media Services may
  request addresses; autoAssign=false. Jellyfin requests .21 explicitly, class
  metallb.io/metallb, HTTPS only. No application NodePort allocated.
- Candidate client allowlist: Wi-Fi 10.70.10.0/26, LAN 10.70.30.0/27,
  Media 10.70.50.0/27. Confirm exact approved networks before enrollment.
  Guest, IoT, WAN, Kubernetes node network and other sources are denied.
- Separate two-replica nonroot TLS proxy (workers metal4–metal8, distinct nodes)
  mounts only the existing Jellyfin secret. Source-IP checks at Service,
  Cilium and Nginx; no other app listeners. Local external traffic policy
  requires source preservation and makes the advertising node a single
  ingress point with a local endpoint. The automatic Kubernetes health-check
  NodePort is not an application port; do not allow it across VLANs.
- MetalLB chart 0.16.1 rendered successfully in the owner qualification
  worktree before hardening: nine CRDs, controller and speaker images. Registry
  raw manifests were hashed by Skopeo and pinned in the HelmRelease. The chart
  appends the tag verbatim, so tag@digest is supported. Controller has owner
  labels, explicit RuntimeDefault seccomp and restricted namespace PSA. Speaker
  is disabled, no BGP peers. The new exact chart rendering and CEL gate must
  pass CI before merge; live webhook/admission and health are post-merge checks.
  No policy exceptions or clusterwide PSA changes.

## Controller-only merge and subsequent VIP gates

1. Keep unrelated merges frozen during qualification. Confirm all required Flux
   dependencies Ready, existing media public/private paths and storage healthy,
   Tuppr and all deferred CronJobs suspended. No global resume.
2. Before any pool or advertisement activation (not needed for the idle
   controller), reserve .20–.29 in the IP allocation record. Check Talos machine configuration,
   control-plane VIP, static assignments, switch/router ARP table and any
   offline devices against the pool. On an authorized host directly attached
   to VLAN60, not a routed client, run duplicate address detection (requires
   arping and an interface on the VLAN):
   ```sh
   IFACE="YOUR_VLAN60_INTERFACE"
   for i in $(seq 20 29); do
     sudo arping -D -I "$IFACE" -c 3 -w 5 "10.70.60.$i" || exit 1
   done
   ```
   Stop on any response/error. Repeat immediately before advertisements;
   no ping-only inference, and no address assignment during this check.
3. Inspect actual kube-proxy args and logs (Talos may generate the DaemonSet
   directly); inspect Cilium configuration and all node addresses:
   ```sh
   kubectl get nodes -o wide
   kubectl -n kube-system get ds kube-proxy -o json | jq '.spec.template.spec.containers[] | {name,command,args,volumeMounts}'
   kubectl -n kube-system logs ds/kube-proxy --tail=100 | grep -Ei 'proxier|iptables|ipvs|nftables|strictARP'
   kubectl -n kube-system get cm cilium-config -o json | jq '.data | with_entries(select(.key | test("proxy|l2|bgp|routing|tunnel|host-firewall")))'
   kubectl get svc -A -o json | jq '.items[] | select(.spec.type=="LoadBalancer") | {namespace:.metadata.namespace,name:.metadata.name,spec:.spec}'
   ```
   Verify mode on every node and no competing LB/L2 announcements. If IPVS,
   strictARP must be true. If mode unknown or incompatible stop. Do not edit
   Talos-managed kube-proxy, Cilium, or enable another announcer here.
   Reference: https://metallb.io/installation/ and https://metallb.io/usage/.
4. Render pinned chart in a disposable directory and inspect exact RBAC,
   CRDs, selected class, hostNetwork, capabilities, host ports, image digests,
   and admission policies. The namespace must remain restricted while the
   controller is the sole workload. No exceptions are added by this change.
   Before a later speaker PR, qualify exact speaker-specific security
   exceptions and host networking, node exclusion labels, node-to-node
   memberlist TCP/UDP 7946 on VLAN60 (not cross-VLAN), API/webhook
   reachability and worker interfaces. No BGP egress or broad firewall rules.
   ```sh
   helm repo add metallb https://metallb.github.io/metallb
   helm pull metallb/metallb --version 0.16.1 --untar --untardir /tmp/metallb-review
   # From repository root; PyYAML required.
   python -c 'import yaml; d=list(yaml.safe_load_all(open("infra/metallb/controller/release.yaml"))); print(yaml.safe_dump(d[1]["spec"]["values"]))' > /tmp/metallb-values.yaml
   helm template metallb /tmp/metallb-review/metallb -n metallb-system -f /tmp/metallb-values.yaml --include-crds > /tmp/metallb-rendered.yaml
   ```
   CI additionally runs `scripts/ci/qualify_metallb_controller.py` against
   the published 0.16.1 chart, schema validation and the existing workload and
   namespace CEL policies without exceptions. Stop on any failure.
5. Inspect live and staged Jellyfin ingress policy. If an enforcing policy
   blocks the new proxy, add only source app=jellyfin-lan-https, SA=
   jellyfin-lan-https in media to backend TCP 8096 **in its owning policy**.
   Do not turn an isolated ingress allow rule into Jellyfin's first enforcing
   policy or activate the staged candidate as a side effect. Preserve the
   existing candidate and all existing callers until its separate review.
6. Approve UniFi rule: approved source networks above to destination
   10.70.60.21 TCP 443, ordered before relevant interzone denies; no broad
   Kubernetes VLAN access, no port forward, no WAN access. Review intra-zone
   allow rules and add specific deny if necessary. Preserve NodePort/casting,
   NAS and temporary migration rules. Do not add LAN DNS until VIP validated.
7. Activate in GitOps stages: enroll only metallb-controller first; verify
   controller and CRDs healthy, no speaker DaemonSet, no IPs allocated.
   Activate speakers in a separate reviewed PR and verify healthy memberlist
   and ARP prerequisites before enrolling metallb-vlan60-pool and
   jellyfin-lan-https in reviewed changes; order using
   staged dependency definitions. Confirm allocation and single L2 owner;
   only after tests write the UniFi local DNS A record
   jellyfin.internal.cooked.beer -> 10.70.60.21. Cluster CoreDNS continues to
   resolve that name to the existing ClusterIP. Never create a public A record
   or change existing public tunnel/DNS records.
8. From approved LAN clients test normal TLS and Jellyfin playback with
   `curl --resolve jellyfin.internal.cooked.beer:443:10.70.60.21 https://jellyfin.internal.cooked.beer/__media_tls_ready`
   (204, no -k). Verify app endpoints, streaming, Jellyfin trusted-proxy
   configuration if needed, correct actual client source, Shield/Chromecast
   playback, public URL and original NodePort, and existing DNS integrations.
   From denied VLANs test failure; test other media hostnames on the VIP,
   non-443 VIP ports, direct Pod IP and health NodePort from unauthorized
   networks. Test an approved controlled failover, with no forced drainage of
   unrelated storage or maintenance workloads. If any negative test fails,
   remove LAN DNS and withdraw advertisement/service through GitOps.
   Never remove existing NodePort or the shared proxy as rollback.

## Qualification in CI

The controller Flux Kustomization is the only production enrollment.
The separate staged Flux root contains only pool and Jellyfin LAN owners.
The media HTTPS guard verifies address, allocation, source restrictions, pinning,
certificate ownership, listener isolation and controller-only enrollment.
The new CI gate renders the actual pinned chart and checks that only one
non-root controller Deployment, ClusterIP Services and CRD definitions exist,
then runs kubeconform and existing CEL admission policies. Do not merge if
these fail. The local static tests are not a substitute for chart render or
admission; no live namespace or policy exceptions were applied.

## Post-merge controller-only verification

```sh
kubectl -n flux-system get kustomization metallb-controller
kubectl -n metallb-system get helmrelease metallb
kubectl -n metallb-system rollout status deployment/metallb-controller --timeout=5m
kubectl -n metallb-system get pods,daemonsets,svc
kubectl get crd | grep metallb.io
kubectl -n metallb-system get ipaddresspools,l2advertisements,bgppeers,bgpadvertisements
kubectl get svc -A -o json | jq '.items[] | select(.spec.type=="LoadBalancer") | {namespace:.metadata.namespace,name:.metadata.name}'
kubectl -n flux-system get kustomization tuppr -o jsonpath='{.spec.suspend}{"\n"}'
kubectl -n system-upgrade get helmrelease tuppr -o jsonpath='{.spec.suspend}{"\n"}'
kubectl get cronjobs -A -o json | jq '[.items[] | select(.spec.suspend != true) | .metadata.name]'
```

Expect controller Ready, CRDs established, no speaker DaemonSet, no
MetalLB configuration CRs or allocated addresses, and no unrelated service
changes. Verify existing public and private media paths and node/storage
health. If the controller fails, do not enroll speakers or pools. Review the
release failure; use a reviewed GitOps rollback rather than deleting the
namespace or CRDs. The controller owner uses prune=false and Orphan to avoid
accidental removal of CRDs; simply removing its enrollment does not uninstall
the release.

## Controller-only startup recovery (0.16.1)

PR #2821 exposed an upstream chart RBAC defect: `internal/k8s/k8s.go`
unconditionally GETs the controller's own Pod to set ConfigurationState owner
references. The 0.16.1 `charts/metallb/templates/rbac.yaml` emits and binds
the shared pod-lister Role only when the speaker is enabled. The normal
controller Role and ClusterRole remain present with speaker disabled.

The GitOps-owned `metallb-controller-self-pod` Role/RoleBinding adds exactly
`get` on core `pods` in `metallb-system`, only for the controller service
account. The generated Pod name changes on each rollout, so a fixed
resourceNames restriction would break replacement Pods. There is no list,
watch, mutation, cross-namespace or additional cluster-wide permission.
The chart's existing bindings cover service/configuration state reconciliation,
pool status, webhook Secret and CA rotation, and metrics authentication.
Memberlist deployment discovery is not invoked without its environment
variables. Revisit and remove this supplemental Role/RoleBinding when
speaker activation or an upstream fix makes it redundant; because the Flux
owner uses prune=false, explicitly review removal of the two named objects.

Sources pinned to v0.16.1:
- https://github.com/metallb/metallb/blob/v0.16.1/charts/metallb/templates/rbac.yaml
- https://github.com/metallb/metallb/blob/v0.16.1/internal/k8s/k8s.go
- https://github.com/metallb/metallb/blob/v0.16.1/controller/main.go
- https://github.com/metallb/metallb/blob/v0.16.1/internal/k8s/webhook.go

CI checks the effective bound RBAC from the actual Helm render and the
supplemental manifest, schema and CEL admission. An isolated kind startup
test also verifies that the real pinned controller becomes available, creates
its Pod-owned ConfigurationState, rotates the webhook CA and exposes a ready
webhook endpoint; it checks negative Pod authorization and absence of
speaker, pools, advertisements and LoadBalancer Services. This is not a
production apply and does not qualify the future speaker or network path.
Do not merge if the startup test fails; do not grant speculative RBAC.

After merging the correction, wait for Flux to apply the supplemental RBAC,
then verify the following (read-only):

```sh
SA=system:serviceaccount:metallb-system:metallb-controller
kubectl -n metallb-system get role/metallb-controller-self-pod rolebinding/metallb-controller-self-pod
kubectl auth can-i get pods -n metallb-system --as="$SA"       # yes
kubectl auth can-i list pods -n metallb-system --as="$SA"      # no
kubectl auth can-i get pods -n default --as="$SA"              # no
kubectl -n metallb-system get helmrelease metallb
kubectl -n metallb-system rollout status deployment/metallb-controller --timeout=5m
kubectl -n metallb-system logs deployment/metallb-controller --tail=100
kubectl -n metallb-system get configurationstates,endpointslices
kubectl -n flux-system get kustomization metallb-controller
```

The existing Pod should retry without deletion. If HelmRelease is terminal
after the original failed install, review its conditions first and request a
**targeted** retry only after the RoleBinding is present and GET succeeds
(requires operator approval):

```sh
STAMP=$(date -Is)
kubectl -n metallb-system annotate helmrelease metallb \
  reconcile.fluxcd.io/requestedAt="$STAMP" \
  reconcile.fluxcd.io/resetAt="$STAMP" --overwrite
```

Then repeat the controller-only verification above, including Tuppr and
CronJob suspensions. Do not resume other Flux owners, prune the namespace or
CRDs, or enroll speaker/pool/LAN components during recovery.

## Native Layer 2 speaker activation (no VIP)

After the controller and HelmRelease are Ready, activate only the native
speaker DaemonSet and encrypted memberlist (0.16.1, unchanged image digests).
The same Flux owner is used; pool and Jellyfin LAN service are still staged,
FRR/FRR-K8s are disabled and no existing service is changed. The chart now
grants controller Pod discovery and the named Deployment read for memberlist
creation. Retain the exact supplemental GET Role for controller-only rollback;
it is redundant while speakers run and should be retired separately only
after the rollback window.

The native speaker needs host networking and NET_RAW for Ethernet ARP/NDP.
It runs as UID 0, without privileged mode or escalation, drops ALL except
NET_RAW, uses a read-only filesystem and RuntimeDefault seccomp, and is
digest-pinned. The controller stays non-root with no added capabilities.
Native PSA cannot selectively permit host networking and NET_RAW; only
metallb-system enforcement becomes privileged, with restricted audit/warn.
The fail-closed native metallb-pods policy and binding are installed by
the existing revision-gated kyverno-policies dependency before the MetalLB
owner reconciles. They constrain both Pod identities, controller writers,
approved image/command/env, volumes, capabilities, host access and ephemeral
containers. The only Kyverno exceptions are host networking and runtime
hardening for the exact pinned speaker DaemonSet. Keep the policy and
binding prune-protected, including during rollback.

CI renders the exact chart and checks the controller, speaker and bound RBAC,
the scoped CEL exception, namespace and schemas. An isolated two-node kind
cluster must demonstrate both speaker Pods Ready, successful encrypted
memberlist join, controller/webhook health, explicit negative admission tests
for direct Pods and altered speaker privilege/capabilities/host files/command,
and no pools, advertisements or LoadBalancer services. This does not prove
physical VLAN60 ARP or UniFi connectivity.

**Pre-merge production check:** confirm all eight Linux nodes are Ready on
VLAN60, no conflicting node listeners (TCP 7946, UDP 7946, TCP 9120 and
TCP 17472) and no existing LoadBalancer service. Check the port column
rather than matching arbitrary substrings in remote ephemeral ports:

```sh
kubectl get nodes -o wide
kubectl get svc -A -o json | jq '[.items[] | select(.spec.type=="LoadBalancer") | .metadata.name]'
for IP in 10.70.60.{10,12,13,14,15,16,17,18}; do
  echo "=== $IP ==="
  talosctl -n "$IP" netstat | awk '
    $5 ~ /:(7946|9120|17472)$/ && ($2 == "udp" || $NF == "LISTEN") {print}'
done
kubectl get nodes -L node.kubernetes.io/exclude-from-external-load-balancers
```

If the Talos output column layout differs, inspect the full netstat output
and confirm local listeners manually. No new inter-VLAN allow is needed
for memberlist; traffic stays between Kubernetes nodes in VLAN60, not
between Kubernetes and client networks. Do not add a broad firewall rule.

**Post-merge:**

```sh
kubectl get validatingadmissionpolicy/metallb-pods validatingadmissionpolicybinding/metallb-pods
kubectl -n flux-system get kustomization kyverno-policies metallb-controller
kubectl -n metallb-system get helmrelease metallb
kubectl -n metallb-system rollout status daemonset/metallb-speaker --timeout=5m
kubectl -n metallb-system get daemonset metallb-speaker -o wide
kubectl -n metallb-system get pods -o wide
kubectl -n metallb-system get secret metallb-memberlist -o name
kubectl -n metallb-system logs -l app.kubernetes.io/component=speaker --tail=200 --prefix | grep -Ei 'memberlist|memberDiscovery|NodeJoin|forbidden'
kubectl -n metallb-system get configurationstates,ipaddresspools,l2advertisements,bgpadvertisements,bgppeers
kubectl get svc -A -o json | jq '[.items[] | select(.spec.type=="LoadBalancer") | .metadata.name]'
```

Require 8/8 speakers Ready (verify node eligibility if different), successful
memberlist discovery, no authorization or bind failures, and zero allocated
VIPs. Verify existing public and private media connectivity, NAS and
maintenance suspensions. Keep pools and Jellyfin LAN proxy staged. Before
the next PR, repeat address conflict checks **on VLAN60 itself**, not from
VLAN90; prove DHCP exclusion and correct native Layer 2 interface and
source-restricted UniFi policy. If rollback is necessary, first set speaker
and memberlist disabled through reviewed GitOps and wait until no speaker Pods
exist, then restore restricted PSA. Retain the native guard until the
namespace has restricted enforcement and the controller is healthy; do not
delete CRDs, namespace, or restart unrelated workloads.

## Pool-only activation (no L2 advertisement or VIP)

After merged PR #2825, MCP observed 8/8 speakers and all eight nodes Ready,
the controller and HelmRelease Ready, a full seven-peer memberlist join,
59/59 Flux Kustomizations and 11/11 HelmReleases Ready, no LoadBalancer
Services, and Tuppr and all 16 CronJobs suspended. Startup logs included
temporary partial joins while speakers were still starting; no claim is made
that bounded logs prove every peer's complete long-term membership.
The operator confirmed that 10.70.60.20–29 are unused. VLAN60 DHCP was
previously verified disabled. This is operator-provided reservation evidence,
not an independently executed on-VLAN ARP test.

Enroll only the exact pool owner, with `autoAssign: false` and the
existing media namespace/label selector. The previously staged
`L2Advertisement` is moved to an unreferenced manifest; the Jellyfin LAN
owner remains staged and unreferenced. No address can be advertised by this
configuration, and no service requests an address. No DNS, firewall,
existing service, maintenance, NAS, Cilium or HelmRelease changes are made.

The isolated runtime gate applies this exact pool using the running pinned
controller/webhook and verifies ten available IPv4 addresses, zero assigned,
no L2/BGP advertisements or peers, and no LoadBalancer Services. It does
not validate physical VLAN60 or allocate an IP.

After merge:

```sh
kubectl -n flux-system get kustomization metallb-vlan60-pool metallb-controller
kubectl -n metallb-system get ipaddresspool vlan60-jellyfin -o json | jq '{spec,status}'
kubectl -n metallb-system get l2advertisements,bgpadvertisements,bgppeers
kubectl get svc -A -o json | jq '[.items[] | select(.spec.type=="LoadBalancer") | .metadata.name]'
kubectl -n metallb-system get daemonset metallb-speaker
```

Require Ready pool owner at the merged revision, ten available IPv4 and
zero assigned, no advertisements/peers and no LoadBalancer Services.
Before the VIP PR, verify the correct VLAN60 interfaces and node exclusion
labels, repeat conflict checks on VLAN60 if available, confirm the final
Wi-Fi/LAN/Media source allowlist and narrowly scoped TCP 443 UniFi rule,
and verify Jellyfin ingress, certificate, owner labels and both proxy
replicas. Enroll the advertisement and Jellyfin Service only after these
gates; do not add DNS until the VIP has passed actual HTTPS and negative
network tests. For pool-only rollback with no allocations, revert the
pool-only enrollment via GitOps; do not delete the MetalLB namespace,
controller or CRDs.

## Dedicated Jellyfin HTTPS VIP activation

The operator confirmed VLAN90 Admin access in addition to the existing
Wi-Fi, LAN and Media zones. The owner-provided address inventory shows the
tagged VLAN60 /27 on every node: metal4 uses `enp0s25.60`; metal0, metal2,
metal3, and metal5–metal8 use `enp0s31f6.60`. The advertisement selects
only metal4–metal8, matching the dedicated proxy affinity, and only these
two tagged interfaces. Node exclusion labels are still respected; check
that at least two eligible worker nodes without exclusion labels can host
the proxy before merging.

The pool is live and Ready at merged #2826 with 10 available, 0 assigned;
MCP confirmed 60/60 Flux owners Ready before preparing this change. Your
confirmation of free addresses remains operator evidence, not independent
ARP evidence. The next change enrolls the exact L2Advertisement and
Jellyfin owner only. The service explicitly requests 10.70.60.21, uses
Local external traffic policy and no application NodePort. All source
filters (Service, Cilium and Nginx) allow only:

- Wi-Fi: `10.70.10.0/26`
- LAN: `10.70.30.0/27`
- Media: `10.70.50.0/27`
- Admin: `10.70.90.0/28`

The separate staged Jellyfin ingress candidate includes the exact new
proxy service account on TCP 8096; it is not enrolled or enforced by
this change. No first enforcing policy is added to the Jellyfin backend.
Existing NodePort 32096, public exposure, existing ClusterIP TLS proxy,
NAS rules and maintenance suspensions are unchanged.

**Before merge:** confirm `kubectl get nodes -L node.kubernetes.io/exclude-from-external-load-balancers`
and install or confirm the narrow UniFi allow rule from the four approved
subnets to `10.70.60.21/32`, TCP 443 only, ahead of relevant denies. Ensure
no broader rules permit unapproved sources or ports to this VIP; use a
specific deny for other sources/ports if necessary, without changing
NodePort or unrelated Kubernetes policies. Do not expose a health-check
NodePort, add a WAN rule or DNS yet. Verify the existing certificate is
Ready and the candidate media policy remains unenrolled. Stop if any
prerequisite is not met.

CI adds a dedicated exact-image TLS/Host/SNI test for the LAN proxy and
validates the rendered Deployment against schema and CEL. It exercises
the actual pool, advertisement CRD and Service allocation/release in
the isolated kind test; production worker names are absent there, so no
physical advertisement is made. This does not validate source preservation
or physical network connectivity.

**After merge, before DNS:**

```sh
kubectl -n flux-system get kustomization metallb-vlan60-pool jellyfin-lan-https
kubectl -n media rollout status deployment/jellyfin-lan-https --timeout=300s
kubectl -n media get pods -l app=jellyfin-lan-https -o wide
kubectl -n media get service jellyfin-lan-https -o wide
kubectl -n metallb-system get ipaddresspool vlan60-jellyfin -o json | jq '.status'
kubectl -n metallb-system get servicel2statuses -o wide
curl --noproxy '*' --resolve jellyfin.internal.cooked.beer:443:10.70.60.21 \
  -sS -o /dev/null -w 'HTTP %{http_code}; TLS %{ssl_verify_result}\n' \
  https://jellyfin.internal.cooked.beer/__media_tls_ready
```

Require both proxy replicas Ready on distinct eligible workers, 1 assigned
and 9 available addresses, exactly one announcing node, and HTTP 204 with
TLS verification 0 from each allowed network. Test Jellyfin playback,
existing public access and NodePort, and negative tests from denied VLANs,
other listener ports and other media Host/SNI names. Only then create the
UniFi local DNS record for Jellyfin; keep Kubernetes private CoreDNS
resolution and public DNS untouched. On failure withdraw the dedicated
Service/advertisement by reverting this activation (retain idle pool,
controller, speakers and old paths); remove the local DNS override first
if it has already been created.
