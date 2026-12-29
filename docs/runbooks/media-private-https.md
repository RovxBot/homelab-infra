# Media private HTTPS (application integrations only)

The six existing public endpoints remain unchanged, including their authentication,
Cloudflare routes, WireGuard paths, service ports, NodePorts and storage. User-facing
Seerr is **jellyseerr.cooked.beer**, not seer.cooked.beer. No private host is a public
application route. Public ACME challenge CNAME records are the only public DNS
changes. Certificate Transparency exposes the names, not the endpoint addresses.

## Deployment and trust boundary

- Namespace-local media-acme Issuer, six exact-name Certificates, existing shared
  Cloudflare DNS-01 token in a new SOPS-encrypted media-dns01 Secret. Never print,
  commit plaintext, or broaden the token scope. The certificate owner waits on
  cert-manager and the existing media namespace; the proxy owner waits for all
  certificates. The account and TLS secrets are cert-manager generated.
- Two non-root, digest-pinned Nginx replicas on different nodes, PDB, no service
  account token, read-only filesystems. Certificates are projected, not subPath
  mounted; new handshakes read the projected leaf and key. Readiness tests all
  six names with system trust and hostname verification.
- Six independent ClusterIP services with different target ports, not a
  LoadBalancer, NodePort, hostPort, Ingress or LAN DNS change. MetalLB is not
  needed for these cluster-only consumers. The proxy policy permits only the
  application callers in the table and existing Homepage/Gatus identities.
  The existing media candidate policies remain staged until separately qualified.
- No Cilium/kube-proxy, NAS, Flux suspension, Tuppr, CronJob or public tunnel changes.

| Private hostname | Service target | Backend | Approved app callers |
| --- | --- | --- | --- |
| radarr.internal.cooked.beer | radarr-internal.media.svc.cluster.local:443 | radarr.media.svc.cluster.local:7878 | jellyseerr, prowlarr |
| sonarr.internal.cooked.beer | sonarr-internal.media.svc.cluster.local:443 | sonarr.media.svc.cluster.local:8989 | jellyseerr, prowlarr |
| prowlarr.internal.cooked.beer | prowlarr-internal.media.svc.cluster.local:443 | prowlarr.media.svc.cluster.local:9696 | radarr, sonarr |
| seer.internal.cooked.beer | seer-internal.media.svc.cluster.local:443 | jellyseerr.media.svc.cluster.local:5055 | monitoring only |
| jellyfin.internal.cooked.beer | jellyfin-internal.media.svc.cluster.local:443 | jellyfin.media.svc.cluster.local:8096 | jellyseerr |
| sabnzbd.internal.cooked.beer | sabnzbd-internal.media.svc.cluster.local:443 | sabnzbd.media.svc.cluster.local:8080 | radarr, sonarr, prowlarr |

## Staging and activation

The initial reviewed activation enrolls the two Flux Kustomizations in the home
root and includes the owner-provisioned SOPS-encrypted Secret in the certificate
Kustomization. Exact private-rewrites.conf aliases are added for each Service.
They may temporarily return NXDOMAIN until the Services exist; none of the media
consumers opt in yet. Do not change public DNS, Talos DNS or any client resolver.
The existing restricted CoreDNS policy and unknown-name NXDOMAIN behaviour remain
intact. Consumer DNS opt-in is a separate reviewed change.

## Runtime acceptance (after approval and merge)

1. Check GitRepository artifact and Flux applied revision; record baseline
   public Gatus checks, media workloads and storage. Confirm Tuppr and deferred
   CronJobs remain suspended; do not run a global Flux resume.
2. Inspect issuance and rollout. Stop if any Certificate is not Ready:
   ```sh
   kubectl -n flux-system get kustomization media-private-certificates media-private-https
   kubectl -n media get issuer media-acme
   kubectl -n media get certificate
   kubectl -n media rollout status deployment/media-private-https --timeout=5m
   kubectl -n media get pod -l app=media-private-https -o wide
   kubectl -n media get pdb media-private-https
   kubectl -n media get svc,endpointslice -l homelab.cooked.beer/owner=sam
   kubectl -n media get ciliumnetworkpolicy media-private-https
   ```
3. Test each actual Service certificate in an authorized workload, using
   the exact hostname and normal CA verification; before DNS opt-in use
   `curl --resolve hostname:443:service-cluster-ip https://hostname/__media_tls_ready`.
   Expect HTTP 204. Exercise app-specific read-only endpoints with existing
   application authentication; do not log API keys. Ensure mismatched SNI/Host
   and unapproved identity cannot access other listeners. Verify positive and
   negative Cilium evidence; return 421 or handshake rejection for mismatched
   names. Preserve public user access from existing paths, including Jellyfin.
4. Enroll only the intended workloads in the shared resolver after verifying
   their existing search and ndots lists. Grant the exact consumer identities
   UDP/TCP 53, not an entire namespace or LAN. Validate all old DNS lookups,
   private A/AAAA, local NXDOMAIN, backend TLS and negative controls. Roll one
   consumer at a time. Change application integration URLs using existing
   authenticated application settings with pre-change values retained. Do not
   alter public base URLs, login URLs, request links or webhook destinations
   that need to be public. SABnzbd may require the internal hostname in its
   application host allowlist; keep existing host checks and allowed hosts.
5. Confirm Seerr requests, Prowlarr sync, Radarr/Sonarr indexer and download
   client tests, Jellyfin API and playback, SABnzbd provider test and NAS imports.
   Add internal TLS monitoring separately; retain existing public monitoring.
6. Qualify and activate existing staged media policy candidates separately:
   add exact proxy-to-backend ingress and consumer-to-proxy/DNS egress before
   activating, verify existing public tunnel and WireGuard paths, storage,
   public HTTPS, AniDB TCP 9001 and NNTP TLS TCP 563. Do not activate blanket
   defaults. Verify existing and denied flows for each selected workload.
7. Rollback: revert the consumer URL/DNS changes first, confirm previous
   internal and public paths, then revert the new production Flux enrollment
   and aliases after approval. Retain certificate credentials until explicitly
   reviewed; do not prune application resources or data. Verify Ready Flux
   and monitoring baseline. Existing public and NodePort paths are retained
   throughout.

The SHIELD/Chromecast control ports (TCP 8008, 8009, 8443) are a separate
UniFi path: both receivers now respond from Music Assistant after the owner
updated the receiver group. Streaming TCP 8097 and duplicate player identity
cleanup require separate runtime qualification. No additional VLAN openings
are part of this bundle.
