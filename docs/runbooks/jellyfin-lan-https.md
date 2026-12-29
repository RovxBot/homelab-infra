# MetalLB Layer 2 / Jellyfin LAN HTTPS — staged, not enrolled

This bundle does not change the production Flux entrypoint. Merging its staging
PR does not install MetalLB, advertise an address, change DNS, firewall, existing
media listeners, NodePort 32096, Cloudflare routes, Tuppr or CronJobs.
Do not apply the bundle directly. A separate reviewed activation PR is required.

## Recorded qualification

- VLAN60 is 10.70.60.0/27, gateway .1, broadcast .31. UniFi DHCP mode
  None; its VLAN60 client inventory displayed .10, .12–.18 only, 8 clients.
  No visible leases or registered clients occupy .20–.29. This is not proof
  that an offline or statically configured host cannot conflict.
- Kubernetes: eight Ready nodes; kube-proxy v1.35.12 and Cilium v1.19.6
  DaemonSets 8/8. Repository Cilium uses Geneve and kubeProxyReplacement=false;
  no live LoadBalancer Services observed. No dataplane change is proposed.
  kube-proxy mode and strictARP have not been proven (no kube-proxy ConfigMap
  exists in the previous user inventory). Flux showed 55/58 Ready during
  the audit; three were reconciling. Check health again before enrollment.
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
- MetalLB chart 0.16.1 candidate with native speaker, FRR and FRR-K8s disabled.
  Source version and values verified against upstream tag. No BGP peers.
  Before enrollment inspect image digests, chart render and admission.
  Do not weaken clusterwide Kyverno or PSA requirements.

## Activation gates (all required)

1. Keep unrelated merges frozen during qualification. Confirm all required Flux
   dependencies Ready, existing media public/private paths and storage healthy,
   Tuppr and all deferred CronJobs suspended. No global resume.
2. Reserve .20–.29 in the IP allocation record. Check Talos machine configuration,
   control-plane VIP, static assignments, switch/router ARP table and any
   offline devices against the pool. On an authorized host directly attached
   to VLAN60, not a routed client, run duplicate address detection (requires
   arping and an interface on the VLAN):
   ```sh
   IFACE=<vlan60-interface>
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
   node exclusion labels and all admission policies. The dedicated privileged
   namespace is for MetalLB only; approve exact exceptions if required.
   Verify node-to-node memberlist TCP/UDP 7946 on VLAN60 (not cross-VLAN),
   Kubernetes API/webhook reachability and worker interfaces. No BGP egress,
   no new broad firewall rules. Confirm no existing host-port collision.
   ```sh
   helm repo add metallb https://metallb.github.io/metallb
   helm pull metallb/metallb --version 0.16.1 --untar --untardir /tmp/metallb-review
   # From repository root; PyYAML required.
   python -c 'import yaml; d=list(yaml.safe_load_all(open("infra/metallb/controller/release.yaml"))); print(yaml.safe_dump(d[1]["spec"]["values"]))' > /tmp/metallb-values.yaml
   helm template metallb /tmp/metallb-review/metallb -n metallb-system -f /tmp/metallb-values.yaml --include-crds > /tmp/metallb-rendered.yaml
   ```
   Check exact rendered images and pin approved digests before activation.
   Verify Kyverno and namespace guardrails accept the rendered release with
   narrowly scoped exceptions only; do not globally disable any policy.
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
   controller, speaker and CRDs healthy, no IPs allocated. Then enroll
   metallb-vlan60-pool and jellyfin-lan-https in reviewed changes; order using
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

The staging manifests are intentionally not referenced by the production
entrypoint. The media private HTTPS guard includes static tests for their
address, allocation, source restrictions, pinning, certificate ownership,
listener isolation and lack of enrollment. Local YAML tests do not establish
runtime compatibility, image provenance, actual ARP absence or admission.
