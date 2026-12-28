# Internal Jellyfin HTTPS

Intended Wiki page is Jellyfin. Tracking is [VLAN60 remediation PR #2811](https://github.com/RovxBot/homelab-infra/pull/2811). Status is GitOps implementation pending approval, DNS delegation and production acceptance.

## Endpoint and trust boundaries

Household devices connect to [jellyfin.internal.cooked.beer](https://jellyfin.internal.cooked.beer)
at `10.70.60.17:443` on metal7. The reusable NGINX instance proxies Jellyfin
through `jellyfin.media.svc.cluster.local:8096` over the cluster network.
Jellyfin pod placement, its GPU scheduling and the public OCI edge are
independent of this listener. NodePort `10.70.60.17:32096` is retained.

| Approach | Fit |
| --- | --- |
| Cilium Ingress and L2 LoadBalancer | Require kube-proxy replacement. This cluster deliberately runs kube-proxy. [Cilium Ingress prerequisites](https://docs.cilium.io/en/v1.19/network/servicemesh/ingress/) |
| Rootless host-network NGINX on the reserved metal7 address | One private socket, a stable upstream source for Jellyfin's Known Proxies and no cluster dataplane changes. A metal7 outage also takes the local HTTPS listener offline. |

The proxy binds only the private IPv4 address. UniFi remains the routed VLAN
boundary. NGINX also checks the client socket address against the household
`192.168.1.0/24` and administrative VLAN90 `10.70.90.0/28` source ranges.
Only the anonymous GET/HEAD `/health` path is available to cluster pod and
node addresses for monitoring. Host-network traffic is subject to these
listener ACLs and UniFi controls. The dedicated fail-closed Pod guard and
exact workload exception allow this rootless proxy to bind TCP 443. Existing
Cilium settings, app policies and public routes stay in place.

NGINX replaces forwarded host, protocol, port and client addresses using the
checked virtual host and actual source connection. It forwards WebSocket
upgrade headers, leaves range requests intact and disables proxy buffering
for streaming. Access logging is disabled because Jellyfin may carry
authentication information in request URLs. [Jellyfin reverse proxy guide](https://jellyfin.org/docs/general/post-install/networking/reverse-proxy/)

## External changes for separate approval

1. In public Cloudflare DNS create a **DNS-only CNAME**
   `_acme-challenge.jellyfin.internal.cooked.beer` →
   `jellyfin-internal.samflix.win`. The target is the delegated challenge
   name for the existing scoped token. Confirm there is no public A or AAAA
   record for the application hostname. The 28 December read-only lookup
   found neither the challenge delegation nor an application record.
2. In UniFi DNS create a local A record
   `jellyfin.internal.cooked.beer` → `10.70.60.17` for household and
   administrative clients using the gateway resolver. Confirm both DHCP
   scopes supply that resolver, or publish the same local record at their
   approved resolver. Clients using public DNS or DoH alone will need
   their approved split-DNS configuration. The in-cluster CoreDNS alias
   is separate and is for Gatus and Zabbix.
3. In UniFi permit household and administrative sources to
   `10.70.60.17:443/TCP` across VLAN60 and retain the deny boundary for
   other sources including guest, WAN, and OCI. Keep source IP preservation
   on the LAN path and retain existing return traffic rules. No destination
   NAT, public port forward or route through OCI is needed.
4. Confirm metal7 owns the expected address and that TCP 443 is unclaimed
   on that address before activating the ingress. Workspace TCP connect got
   a refusal before deployment. Verify with owner diagnostics and check
   deployment reservations as well.

## Certificate, proxy trust and activation

Flux reconciles the namespace and guard before the ingress. Cert-manager
uses the existing Let's Encrypt production API and consumes the same SOPS
encrypted `samflix.win` token source in the ingress namespace. The Issuer
selects exactly this hostname, follows the public DNS-01 CNAME, and lets
cert-manager present and clean up the TXT record. Normal renewal rotates the
key and updates the projected Secret. NGINX reads the certificate and key
during new TLS handshakes, with a ten-second cache after kubelet has projected
the new Secret. An established TLS session can continue uninterrupted.

In Jellyfin **Dashboard → Networking → Known Proxies**, add the exact
address `10.70.60.17` and preserve any previously configured proxy addresses.
Save the setting and perform a controlled Jellyfin restart only if the
installed version requires one to load it. Keep this separately approved
application-side step in the activation window. Compare the observed peer
address on the upstream request with the stable source before accepting the
setting. The public OCI path retains its prior configuration.

## Acceptance

Run TLS probes from a household device and an admin client. Check that a
representative denied guest network cannot reach the listener. Check DNS
with the client's actual resolver and public DNS separately.

```bash
name=jellyfin.internal.cooked.beer
dig +short "$name" A
dig +short @1.1.1.1 "$name" A
dig +short @1.1.1.1 "$name" AAAA
dig +short @1.1.1.1 "_acme-challenge.$name" CNAME
curl --fail --show-error --max-time 5 "https://$name/health"
openssl s_client -connect "$name:443" -servername "$name" \
  -verify_hostname "$name" -verify_return_error </dev/null
openssl s_client -connect "$name:443" -servername "$name" </dev/null 2>/dev/null |
  openssl x509 -noout -issuer -serial -dates -ext subjectAltName
curl --fail --show-error --max-time 5 http://10.70.60.17:32096/health
curl --fail --show-error --max-time 10 https://jellyfin.cooked.beer/health
kubectl -n internal-ingress get issuer,certificate,certificaterequest,order,challenge
kubectl -n internal-ingress get endpointslices -l kubernetes.io/service-name=internal-ingress
flux get kustomizations internal-ingress -n flux-system
```

Verify the internal address is `10.70.60.17`, the public application queries
have no address answers, and the public CNAME is correct. Compare the
presented leaf serial to the issued certificate without reading the private key.
On the next scheduled renewal record the new presented serial and unchanged
NGINX pod UID; existing sessions can keep their negotiated certificate until
reconnecting. Avoid forcing a production renewal for routine validation.

Sign in on a household client, start a local stream, seek in both directions,
and confirm WebSocket upgrade and a 206 response for a range request in the
client's network inspector. Test a direct-play stream and a hardware
transcode. Check playback on the existing OCI URL separately. Keep client
tokens and full authenticated URLs out of copied output. Send an incorrect
SNI and confirm TLS rejection. The cluster monitoring check should read
`/health` successfully while a cluster client outside the household/admin
source set gets 403 on app paths.

Gatus checks HTTPS availability and the certificate actually served, with
14 days of expiry headroom. Zabbix verifies the same hostname and HTTPS
status and monitors the exact issued Certificate's expiry from its existing
cert-manager metrics collection. Build the additive Zabbix template and
preview import before linking it to the existing internal HTTPS monitoring
host. Enable create/update and leave every Delete missing option off.

```bash
python3 scripts/zabbix/build_jellyfin_https_profile.py --output /tmp/jellyfin-https.yaml
```

Confirm fresh, verified Zabbix HTTPS and expiry samples, then check the
Gatus `internal/jellyfin-internal-https` result. Missing or invalid samples,
expired chain, stale serial after projection or an unexpected source address
block acceptance.

## Rollback

Remove the UniFi DNS and TCP 443 allow via the approved network procedure.
Revert the ingress and monitoring composition through GitOps and unlink only
the additive Zabbix template. Remove the public challenge CNAME after orders
have stopped. Restore the prior Jellyfin Known Proxies setting if it changed.
The retained foundation's privileged namespace and its compensating guard
must be retired together in a separately reviewed cleanup after confirming
no pods or references remain. Keep the existing NodePort and OCI listener
throughout.
