# Shared private DNS for certificate-backed Kubernetes services

- Status **deployed; functional DNS, single-replica eviction, configuration rollback and independent monitoring qualified**. First consumer implementation pending production acceptance; correlated verdict/leakage evidence pending.
- Tracking issue [#2554](https://github.com/RovxBot/homelab-infra/issues/2554).
- Proposed Wiki page **Private DNS architecture**.
- Operations [Private DNS runbook](https://github.com/RovxBot/homelab-infra/blob/main/docs/runbooks/private-dns.md).

## Decision

Applications opt in to a shared CoreDNS resolver for `internal.cooked.beer`. Flux owns two replicas in the restricted `internal-dns` namespace. Clients use the IPv4 ClusterIP `10.96.0.53`, port 53 on UDP and TCP. The Service fronts both replicas. Required hostname anti-affinity distributes them across nodes. A PodDisruptionBudget protects one available replica during voluntary evictions. The Deployment rolls one replica at a time and can roll with two schedulable nodes. Service exposure is confined to the cluster.

The [Git-owned record file](https://github.com/RovxBot/homelab-infra/blob/main/infra/internal-dns/resolver/private-rewrites.conf) maps exact private names to canonical Kubernetes Service names. The first record maps `stackrox.internal.cooked.beer.` to `central.stackrox.svc.cluster.local.`. CoreDNS rewrites the question before forwarding and restores the private answer owner. The Service continues to supply its own addresses, including IPv6 records where assigned. The resolver Service itself is IPv4-only. An unmapped name in the private zone gets a local authoritative NXDOMAIN with a bounded SOA TTL. The forwarding plugin also excludes the private suffix. Short-name search, Service FQDNs, reverse lookups and ordinary public queries forward to the existing Talos `kube-dns` Service at `10.96.0.10`. The Corefile uses an explicit upstream socket and includes CoreDNS startup loop detection. Keep Talos upstream of the shared resolver and preserve the independent management DNS path. [CoreDNS rewrite](https://coredns.io/plugins/rewrite/) · [CoreDNS loop detection](https://coredns.io/plugins/loop/)

The resolver uses the existing reviewed MCP connector image digest. Non-root execution uses the image's required `NET_BIND_SERVICE` capability and drops all others. The workload has a read-only filesystem and surface limited to a content-hashed, immutable ConfigMap, DNS, health, readiness and metrics. Its dedicated service account has no token or RBAC binding. Talos CoreDNS and the existing MCP pod-local resolver continue with their current configuration. [MCP qualification #2467](https://github.com/RovxBot/homelab-infra/issues/2467)

## Trust and ownership

The Cilium policy grants DNS to the Zabbix server and Gatus workload identities, metrics to the Zabbix server identity, and probe ports to the local node. Resolver egress is restricted to the kube-system CoreDNS backend identity on UDP/TCP 53. Authorize access to each application separately through Cilium and the application's TLS and authentication controls. Changes to consumer-side policy or any addition to this allowlist require their own review. [Cilium Kubernetes identities](https://docs.cilium.io/en/stable/security/policy/kubernetes/)

cert-manager and Let's Encrypt DNS-01 remain responsible for public trust. Public DNS carries the challenge delegation and proof of domain control. Application address resolution stays private. Publicly trusted certificate names are visible through Certificate Transparency. The StackRox issuer already follows the public DNS-01 delegation. [StackRox certificate manifests](https://github.com/RovxBot/homelab-infra/blob/main/infra/stackrox/certificates/certificates.yaml)

## Rollout boundary

The [Flux composition](https://github.com/RovxBot/homelab-infra/tree/main/infra/internal-dns/flux) applies the namespace, service account and Cilium policy after Cilium and Kyverno are Ready. The resolver waits for that foundation and reports Deployment readiness. Phase two enrolls only these two owners in the production root. Production acceptance, datapath qualification and first-consumer opt-in are separate gates. The first consumer implementation opts in only the Zabbix server with a single resolver Service IP, its observed Kubernetes search list and ndots, and an explicit Flux dependency on internal DNS. The exact Central ingress rule is additive in its existing foundation policy. Live DNS/TLS, existing telemetry and correlated verdict/leakage acceptance remain required before credentials or StackRox monitoring linkage. MCP migration, transparent cluster-wide forwarding and LAN or WireGuard integration need their own design and acceptance.
