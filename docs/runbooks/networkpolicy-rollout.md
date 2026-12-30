# Workload network policy rollout

- Wiki destination: proposed **Workload network policy rollout**
- Tracking: [#2350](https://github.com/RovxBot/homelab-infra/issues/2350) and [#2828](https://github.com/RovxBot/homelab-infra/issues/2828)
- Status: backend batch deployed and functionally accepted. Frontend batch implemented for review. See the traffic checks below.

Cilium 1.20.6 was accepted with `policyEnforcementMode: default` and
`l7Proxy: true`. Enable isolation per workload and direction. Use the previous
application audit for dependency evidence and confirm the selected
Services, endpoints and probes against current inventory. [Upgrade acceptance](https://github.com/RovxBot/homelab-infra/pull/2641) · [Backend audit](https://github.com/RovxBot/homelab-infra/pull/2410)

## Immich and Invoice Ninja backend ingress

The `app-backend-ingress` Flux Kustomization depends on Cilium and both app
owners. It owns five ingress-only CiliumNetworkPolicies. Each permits the
application pod in its own namespace, Gatus in `monitoring`, and the local
`host` identity on the single TCP listener. The local node and local
host-network processes share that identity. The local node allowance preserves
existing kubelet probes with `allow-localhost: policy`. [Cilium entity semantics](https://docs.cilium.io/en/stable/security/policy/layer3/)

| Backend | Application source | TCP |
| --- | --- | --- |
| Immich PostgreSQL | `immich-server` | 5432 |
| Immich Redis | `immich-server` | 6379 |
| Immich machine learning | `immich-server` | 3003 |
| Invoice Ninja MySQL | `invoiceninja` | 3306 |
| Invoice Ninja Redis | `invoiceninja` | 6379 |

Read-only Diagnostics on 30 December 2026 confirmed all seven application and
backend Services mapped to Ready endpoints on their expected target ports,
with app-to-backend paths crossing nodes. Gatus matched the policy's two labels
and was Ready. Immich's only scheduled Job was the photo Restic backup, which
mounts photos separately. Both namespaces had zero live Jobs. The previous
audit covers backend application dependencies, Gatus and Zabbix monitoring,
and Immich frontend source translation.

The owner accepted backend functionality after #2856 and reported Ready Flux
and five valid policies on `ea0d89df`. [Owner acceptance](https://github.com/RovxBot/homelab-infra/issues/2350#issuecomment-8218311206)

## Media and Immich frontend ingress

The `media-frontend-ingress` and `immich-policies` Flux Kustomizations own
seven listener-specific Cilium policies. Each denies identifiable Kubernetes
Pods outside the documented caller set for that frontend. Gatus and Homepage
retain their checks. Cloudflared retains access to its five media origins
and WireGuard retains access to Jellyfin and Immich. Exact private HTTPS
proxy service accounts and existing direct media API callers retain access.
The separate proxy and resolver policies continue to govern private TLS and
DNS. See the [media integration inventory](https://github.com/RovxBot/homelab-infra/pull/2413)
and [private HTTPS runbook](media-private-https.md).

The frontend policies use `enableDefaultDeny.ingress: false` with explicit
pod-identity denies. NodePort SNAT can erase the original source. The existing
LAN/VLAN perimeter governs sources that reach the backend as `world`,
`host` or `remote-node`, including traffic from a Pod if its identity is lost
in a translated path. Direct local-node and remote host-network paths retain
their existing reachability. Services, NodePorts, VIP, TLS, DNS, applications,
and egress are outside the active policy diff. [Cilium policy semantics](https://docs.cilium.io/en/stable/security/policy/layer3/)

Read-only pre-change checks on 30 December 2026 found a Ready backend for each
of the seven frontends. All seven NodePorts returned the expected success or
application redirect from the Admin workstation through backend-local and
cross-node entry nodes. Jellyfin and Immich returned HTTP 200 through OCI.
Representative Cloudflare routes redirected to authentication. The Jellyfin VIP
returned HTTP 204 with verified TLS, HTTP 421 for an unrelated Host, and timed
out on direct TCP 8096. These VIP results describe the existing edge.

Destination Cilium traces for Admin NodePort requests to Jellyfin and Immich
carried `world` on backend-local and cross-node entry. Their source addresses
were translated. The destination agents' IP caches mapped the backend-local
translated IPs to `host` (1) and the cross-node translated IP to `remote-node`
(6). Cilium 1.20.6 does not promote an incoming `world` identity to `host` based
on that cache lookup. The Immich OCI trace retained the `wireguard-client`
labelled pod identity. The Jellyfin OCI HTTP probe passed and its source identity
remains a canary check. Homepage reached the Immich frontend and timed out to
Immich PostgreSQL and Invoice Ninja MySQL. Treat those backend timeouts as
reachability samples pending matching Cilium deny verdicts. [Cilium 1.20.6 datapath](https://github.com/cilium/cilium/blob/v1.20.6/bpf/bpf_lxc.c#L2435-L2456)

Egress candidates remain staged. Before enrolling them, verify saved integration
URLs and permitted external destinations with the owner. Prioritize the actual
Seerr request, Prowlarr indexer sync, SABnzbd download/import and Immich sign-in
and model-fetch paths. Keep #2350 open until the targeted frontend boundary is
accepted and the owner dispositions the remaining egress work.

### Frontend acceptance and rollback

Use an approved enforcing canary for the proposed frontend policies. Confirm an
approved caller and an unrelated Pod against the same open listener via both
Service and Pod IP. Cover a Pod from the same namespace with the wrong app
label, an app label in the wrong namespace, and one of the private proxy service
accounts versus the same label with the wrong account. Require an ingress policy
drop for the identifiable Pod negatives. Check NodePort separately and record
whether the source survives translation. When the address or identity changes,
evaluate the UniFi boundary from an approved and a denied segment as described
in [#2833](https://github.com/RovxBot/homelab-infra/issues/2833).

After an approved merge, check both policy owners and all seven policy statuses.
Repeat trusted NodePort requests on backend-local and cross-node entry, public
OCI and Cloudflare HTTPS, fresh Gatus/Homepage checks and one authenticated
private HTTPS integration. Confirm Jellyfin VIP playback and the [source
preservation and denied VLAN checks](jellyfin-lan-https.md#dedicated-jellyfin-https-vip-activation).
Record the exact Git revision, verdict and source type. On failure revert the
affected policy owner through Git and confirm Flux prunes its policies and
restores the failed positive control.

## Backend targeted acceptance

Run the policy contract tests and review the policy-only render.

```sh
python3 -m unittest discover -s scripts/tests -p 'test_application_network_policy.py'
kustomize build clusters/home/apps/backend-ingress
```

Use the following matrix in an approved enforcing canary on Cilium 1.20.6
before production activation. After a reviewed merge, verify the exact Flux
revision, policy validity, backend readiness and fresh monitoring results.

```sh
kubectl -n flux-system get kustomization app-backend-ingress
kubectl -n immich get ciliumnetworkpolicy,endpointslice,pod -o wide
kubectl -n invoiceninja get ciliumnetworkpolicy,endpointslice,pod -o wide
kubectl -n kube-system get pod -l k8s-app=cilium -o wide
kubectl -n kube-system exec -it <cilium-pod-on-backend-node> -- \
  cilium-dbg monitor --type policy-verdict --type drop
```

Use fresh TCP connections to the listed ports, both through the ClusterIP and
directly to a known-open backend Pod IP. In the canary, test same-node and
cross-node placement. Capture the timestamp, nodes, translated source IP and
Cilium security identity, backend port and verdict at the destination agent.
Correlate same-node kubelet probe traffic with the local `host` identity and
record readiness and restart counts.

| Source | Expected result |
| --- | --- |
| Each application against its own backends | Allow. Confirm Immich authenticated library access and an ML operation, and Invoice Ninja authenticated access and a normal queue operation. |
| Gatus against all five Services | Allow. Confirm fresh successful TCP samples and ongoing Zabbix workload monitoring. |
| Local kubelet to each listener | Allow as `host`. Confirm probe readiness and no liveness restarts. |
| Unrelated pod in either app namespace, and a pod in another namespace with the app label | Deny. Confirm a policy drop to the same known-open backend and port used by the positive control. |
| Unrelated remote host-network source directly to each backend | Deny when classified as `remote-node`. Record the actual classification rather than inferring it from node placement. |

Stop the rollout on an unexpected identity, policy verdict or application
failure. Revert this batch through Git and confirm Flux prunes its five policies,
then repeat the failed positive control. Record the rollback and remove any
temporary canary resources after qualification.
