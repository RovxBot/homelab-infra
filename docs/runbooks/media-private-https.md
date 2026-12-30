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
  The [workload ingress rollout](networkpolicy-rollout.md#media-and-immich-frontend-ingress)
  covers the receiving applications and the proposed egress restrictions for
  their callers.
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
6. Follow the [frontend ingress acceptance](networkpolicy-rollout.md#frontend-acceptance-and-rollback)
   for the exact proxy-to-backend paths. Qualify consumer-to-proxy/DNS egress,
   public HTTPS, AniDB TCP 9001 and NNTP TLS TCP 563 during the
   [egress rollout](networkpolicy-rollout.md#activation-and-verdict-checks).
   Verify existing public routes and storage workflows.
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

## Seerr first-consumer canary

Only after the initial certificate/proxy PR has reconciled and all six
certificates and two proxy replicas are Ready, compare the live resolver
configuration of the existing Seerr Pod. Its baseline must be the cluster DNS
10.96.0.10, the search list media.svc.cluster.local svc.cluster.local
cluster.local, and ndots:5. If the baseline differs, stop and update this PR.
Use `kubectl -n media exec deployment/jellyseerr -- cat /etc/resolv.conf`.
Verify current application Service FQDNs and a normal public lookup.
The canary grants only Seerr's exact identity to the existing restricted
resolver and changes only its DNS policy. The existing apps-arr owner waits
on internal-dns; no dependency on media-private-https is added (that would
create a cycle). The proxy must already be healthy before merge.

After rollout, verify the new Seerr Pod resolves its existing services, public
metadata hosts, the three exact internal names (Jellyfin/Radarr/Sonarr), and
unknown private names remain NXDOMAIN. Verify the three HTTPS endpoints with
normal certificate validation before changing existing authenticated API URLs.
Capture each original integration URL and test the new connection in the
application settings before saving. Do not change the public Jellyfin URL or
other public links. The pre-change API URLs remain available for rollback.
The separate policy rollout covers exact proxy-to-backend and authorized
client-to-proxy/DNS flows. Seerr's canary
passed private, cluster and public DNS, NXDOMAIN and normal TLS validation;
the owner confirmed the three integration URLs were migrated successfully.

## Remaining media DNS consumers

Radarr, Sonarr and Prowlarr opt in to the same resolver (10.96.0.53). The
owner-provided pre-canary baseline for all three matched the Seerr search list
and ndots:5. Only their exact media namespace, app and default service-account
identities are added to the resolver's UDP/TCP 53 allowlist. The existing
apps-arr dependency on internal-dns orders the rollout; all three Deployments
retain their Recreate strategy, so expect a brief interruption during the
shared GitOps reconciliation. No storage, external ingress, public URL, proxy
policy or certificate changes. Jellyfin and SABnzbd remain DNS destinations
and do not opt in; LAN Jellyfin access is separate work.

After the owner merges, confirm the new Git revision is applied by
internal-dns-foundation, internal-dns, apps-arr and media-private-https.
Confirm each Deployment has rolled out and its resolver configuration matches:

```sh
for app in radarr sonarr prowlarr; do
  kubectl -n media rollout status deployment/"$app" --timeout=5m
  kubectl -n media exec deployment/"$app" -- cat /etc/resolv.conf
done
```

Use actual DNS (no --resolve and no --insecure) from each caller:

```sh
for pair in radarr:prowlarr radarr:sabnzbd sonarr:prowlarr sonarr:sabnzbd \
            prowlarr:radarr prowlarr:sonarr prowlarr:sabnzbd; do
  app=${pair%%:*}; target=${pair#*:}
  kubectl -n media exec deployment/"$app" -- curl -fsS --max-time 10 \
    -o /dev/null -w "$app -> $target HTTP %{http_code}; TLS %{ssl_verify_result}\n" \
    "https://$target.internal.cooked.beer/__media_tls_ready"
done
```

Expect HTTP 204 and TLS verify 0 for all seven paths. Also verify each app's
existing service discovery, external DNS and unknown private name NXDOMAIN;
verify TLS to an unapproved listener fails from a non-authorized source.
The readiness endpoint tests the proxy, not authenticated backend operations.

Before changing app settings, retain each existing URL and confirm public
access. In Prowlarr's existing application definitions use the internal HTTPS
Radarr and Sonarr URLs and the internal Prowlarr URL advertised to those apps;
test each before saving/syncing. For each existing SABnzbd download client in
Radarr, Sonarr and Prowlarr, set host sabnzbd.internal.cooked.beer, port 443,
SSL enabled, and preserve existing URL base, credentials, categories and paths.
If SABnzbd rejects the Host header, add only sabnzbd.internal.cooked.beer to
its existing host allowlist; never disable host verification. Test in each
app before saving. Verify indexer sync, download client tests, existing NAS
imports, Seerr requests and public access. Roll back any failing integration
to its former URL before reverting this DNS enrollment through Git.
Keep egress enrollment, public URL changes and maintenance schedules outside
the DNS opt-in.
