# Workload network policy rollout

- Wiki destination: proposed **Workload network policy rollout**
- Tracking: [#2350](https://github.com/RovxBot/homelab-infra/issues/2350) and [#2828](https://github.com/RovxBot/homelab-infra/issues/2828)
- Status: implemented in Git for review. Dataplane qualification is pending.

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

The first batch scopes only backend ingress. Frontend traffic, egress,
internal DNS, private HTTPS, MetalLB, Cloudflare, WireGuard and storage keep
their existing paths. Jellyfin and the media stack retain their staged policies
pending the [Private HTTPS checks](https://github.com/RovxBot/homelab-infra/blob/main/docs/runbooks/media-private-https.md)
and [Jellyfin VIP checks](https://github.com/RovxBot/homelab-infra/blob/main/docs/runbooks/jellyfin-lan-https.md#dedicated-jellyfin-https-vip-activation).
Qualify the Immich frontend separately before enrolling its NodePort
exception. The previous audit observed `remote-node` after cross-node LAN
forwarding and the `wireguard-client` pod identity on the public OCI path.

## Targeted acceptance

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

For frontend regression coverage, confirm trusted LAN Immich UI and
NodePort access across same-node and cross-node entry points, and public
Immich via OCI/WireGuard. Compare destination-side identities with the earlier
audit and capture any change. Confirm Invoice Ninja through Cloudflare and Gatus.
For the pending Jellyfin follow-up, use the dedicated VIP runbook to verify
trusted TLS playback, public access, a denied VLAN and denied VIP ports, and
source preservation with the LoadBalancer Service's `Local` traffic policy.

Stop the rollout on an unexpected identity, policy verdict or application
failure. Revert this batch through Git and confirm Flux prunes its five policies,
then repeat the failed positive control. Record the rollback and remove any
temporary canary resources after qualification.
