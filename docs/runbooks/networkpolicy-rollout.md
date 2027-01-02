# Workload network policy rollout

- Wiki destination: proposed **Workload network policy rollout**
- Tracking: [#2350](https://github.com/RovxBot/homelab-infra/issues/2350) and [#2828](https://github.com/RovxBot/homelab-infra/issues/2828)
- Status: twelve ingress policies deployed and functionally accepted by the owner on
  31 December 2026. Correlated datapath verdicts remain pending. Invoice Ninja
  frontend ingress and nine egress policies are implemented for review.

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
seven listener-specific Cilium policies. Both reconciled at `fb835322`. The owner
reported all seven valid and all functional checks passing on 31 December 2026.
[Owner acceptance](https://github.com/RovxBot/homelab-infra/issues/2350#issuecomment-8237494334) Each denies identifiable Kubernetes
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
their existing reachability. The ingress batch applies only to those seven
workload listeners. [Cilium policy semantics](https://docs.cilium.io/en/stable/security/policy/layer3/)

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

The read-only Diagnostics adapter exposes pod state and container logs.
It excludes agent exec and Cilium verdict events, and Hubble is disabled.
Existing connectivity results and timeouts remain reachability evidence.
The approved operator capture below is required to qualify policy enforcement.

### Frontend acceptance and rollback

Use an approved operator capture for the deployed frontend policies. Confirm an
approved caller and an unrelated Pod against the same open listener via both
Service and Pod IP. Cover a Pod from the same namespace with the wrong app
label, an app label in the wrong namespace, and one of the private proxy service
accounts versus the same label with the wrong account. Require an ingress policy
drop for the identifiable Pod negatives. Check NodePort separately and record
whether the source survives translation. When the address or identity changes,
evaluate the UniFi boundary from an approved and a denied segment as described
in [#2833](https://github.com/RovxBot/homelab-infra/issues/2833).

Check both owners and all seven policy statuses. Repeat the named public OCI and
Cloudflare HTTPS paths, fresh Gatus/Homepage checks and an authenticated private
HTTPS integration. Record the Jellyfin OCI backend identity. Run the trusted
NodePort tests on backend-local and cross-node entry with the denied-VLAN checks
in #2833. Confirm Jellyfin VIP playback and the [source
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

Use the following matrix during an approved operator capture on Cilium 1.20.6.
Verify the exact Flux revision, policy validity, backend readiness and fresh
monitoring results before probing.

```sh
kubectl -n flux-system get kustomization app-backend-ingress
kubectl -n immich get ciliumnetworkpolicy,endpointslice,pod -o wide
kubectl -n invoiceninja get ciliumnetworkpolicy,endpointslice,pod -o wide
kubectl -n kube-system get pod -l k8s-app=cilium -o wide
kubectl -n kube-system exec -it <cilium-pod-on-backend-node> -- \
  cilium-dbg monitor --type policy-verdict --type drop
```

Use fresh TCP connections to the listed ports, both through the ClusterIP and
directly to a known-open backend Pod IP. Cover same-node and cross-node
placement in the approved test fixture. Capture the timestamp, nodes, translated source IP and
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

## Invoice Ninja frontend and application egress

The `app-workload-policies` Flux Kustomization owns the ten new policies. Each
egress policy carries the full dependency set for its workload so that applying
one resource cannot isolate it with only a subset of its allowances. The
[backend inventory](https://github.com/RovxBot/homelab-infra/pull/2410),
[media inventory](https://github.com/RovxBot/homelab-infra/pull/2413) and
[private HTTPS rollout](media-private-https.md) supply the dependencies.

- Invoice Ninja ingress allows Cloudflared and Gatus to Nginx on TCP 8080
  through Service port 80. Same-node `host` can reach TCP 8080 and 9000 for
  kubelet probes. Nginx uses loopback for FastCGI. Local host-network processes
  share the kubelet identity.
- Immich server permits PostgreSQL, Redis and ML. Invoice Ninja permits MySQL
  and Redis. Those workloads and Immich ML permit cluster DNS and public IPv4
  TCP 443 for the documented integrations and model downloads.
- The six media apps permit public IPv4 TCP 443. Jellyfin also permits AniDB on
  TCP 9001 and SABnzbd permits Usenet TLS on TCP 563. Jellyfin and SABnzbd use
  CoreDNS. Seerr, Prowlarr, Radarr and Sonarr use the existing private resolver
  and their assigned proxy listeners. The original direct Service API pairs
  remain available during integration recovery. Both DNS paths permit UDP and
  TCP 53 to the selected resolver identity.

Public rules allow the listed TCP ports across public IPv4 and exclude private
and special-use destinations. This is an IP and port boundary. Provider names,
application protocols on an allowed port, public IPv6 and additional ports
require separate review. DNS and network policies do not validate application
TLS. Application containers use mounted storage, so the policies grant no new
NAS, management or Longhorn data-path access. Backup coverage and the NAS cutover
retain their own acceptance gates.

### Activation and verdict checks

Before approving the merge, confirm saved integration schemes and ports through
the application UI or existing sanitized owner evidence. Compare media URLs
against the private proxy and direct Service pairs above. Check enabled
Immich webhooks or notifications and Invoice Ninja per-company mail, banking
and payment destinations. If an enabled dependency is outside the allowlist,
hold the merge and add only the reviewed dependency. Preserve existing saved
URLs, certificates, DNS settings and authentication.

```sh
kustomize build clusters/home/apps/workload-policies
python3 -m unittest discover -s scripts/tests -p 'test_application_network_policy.py'
python3 -m unittest discover -s scripts/ci/tests -p 'test_media_private_https.py'
```

At the approved activation, verify the exact `app-workload-policies` applied
revision, ten `Valid=True` policies, Ready workloads and fresh Gatus results.
Start `cilium-dbg monitor --type policy-verdict --type drop --type trace` on the
source node for egress and on the destination node for ingress. Use fresh
connections and correlate UTC time, direction, source and destination identity,
post-translation address and port, verdict and application result. An allowed
path with no explicit allow event needs a correlated forwarded trace and a
successful application response. Use known-open controls to distinguish a
denial from an application failure. A policy drop must match the connection
and the intended enforcement direction.

| Path | Positive controls | Negative controls |
| --- | --- | --- |
| Invoice Ninja ingress | Cloudflared and fresh Gatus through Service port 80 and TCP 8080 at the endpoint. Verify local kubelet readiness on TCP 8080 and 9000. | Unrelated Pod to the same Service and endpoint. From Gatus, or a fixture whose own egress permits TCP 9000, verify a destination ingress drop on TCP 9000. |
| Media egress | Verified TLS to each assigned proxy listener through real private DNS. Exercise Seerr sign-in and requests, Prowlarr sync and indexer fetch, Arr-to-SABnzbd client tests, a TLS download and NAS import, and Jellyfin playback, metadata and AniDB. | Client to a different proxy listener and an unrelated known-open Pod. Use a source egress verdict to distinguish the proxy's own ingress denial. Test node management or NAS and an unapproved public TCP port against authorized known-open controls. |
| Immich and Invoice Ninja egress | Immich login via Entra, library access and a real ML operation, plus a cold model fetch in the approved test fixture. Invoice Ninja authenticated access, queue operation and enabled integrations. Verify app-to-backend allow and both TCP and UDP DNS. | Each app to an unrelated known-open backend. Use the source verdict because the destination may also enforce ingress. Verify a drop to an unapproved LAN or public port. |

Confirm private DNS lookup and TLS validation for every media caller and check
fresh public-route health, Gatus and Homepage results. Roll back an unexpected
drop, permitted negative, failed probe or workflow through Git. Revert the
affected policy file or the whole policy enrollment. Check Flux pruned the
intended policy set, the twelve earlier ingress policies remain valid, and the
failed positive control recovers. Suspending reconciliation alone leaves
installed policies in effect.

## Remaining workload candidates and #2350 closure

| Candidate | Recommended disposition and required evidence |
| --- | --- |
| WotLK and registration | Keep the bundle outside Flux. Review game/hostPort, SOAP, restart API and database paths against the current registration containment and recovery gates in [#2137](https://github.com/RovxBot/homelab-infra/issues/2137) and [#2432](https://github.com/RovxBot/homelab-infra/issues/2432). |
| Gitea and MCP | Carry Gitea HTTP/SSH NodePort source tests into [#2833](https://github.com/RovxBot/homelab-infra/issues/2833). Keep the dedicated MCP origin, role and access checks with [#2389](https://github.com/RovxBot/homelab-infra/issues/2389) and [#2470](https://github.com/RovxBot/homelab-infra/issues/2470). |
| Home automation | Keep the broker and BirdNET candidate bundle outside Flux. Qualify host-network/VLAN identity, broker access, private readers and casting under [#2833](https://github.com/RovxBot/homelab-infra/issues/2833) before proposing enforcement. |
| Homepage and Vaultwarden | Keep the dashboard/security bundle outside Flux. Qualify Homepage monitor, API and assets paths, Vaultwarden client and notification behavior, and any external integrations in a separate workload review. |
| Zabbix, Gatus and StackRox | Keep the alternate Zabbix and Gatus bundles outside Flux. Review only with their monitoring and incident gates. StackRox already has scoped policies, with remaining operational validation in [#2345](https://github.com/RovxBot/homelab-infra/issues/2345). |
| Flux, CoreDNS, cert-manager, Kyverno, Longhorn and backups | Keep the isolated support-plane candidates out of this application batch. Require component-specific cold start, management access, monitoring and recovery evidence before first-direction default deny. Storage and backup work follows [#2432](https://github.com/RovxBot/homelab-infra/issues/2432), [#2499](https://github.com/RovxBot/homelab-infra/issues/2499) and [#2832](https://github.com/RovxBot/homelab-infra/issues/2832). |

Keep #2350 open until the owner accepts the correlated positive and negative
verdicts for the deployed twelve ingress policies and the new policy batch at
the applied revisions, the application and monitoring controls above, and
rollback and fixture cleanup. Record an owner-approved disposition for each
remaining candidate, with a follow-up owner or explicit deferral. Retain
translated NodePort and denied-VLAN qualification under #2833 with a linked
record. If #2833 has pending checks at #2350 closure, record the translated
boundary as unqualified and obtain explicit owner acceptance of that
dependency. Scope acceptance to the tested workloads, identities and paths.
