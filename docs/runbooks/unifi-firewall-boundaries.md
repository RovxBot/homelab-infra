# UniFi firewall and VLAN boundaries

**Intended Wiki page** [Network Architecture](https://github.com/RovxBot/homelab-infra/wiki/Network-Architecture)

**Tracking** [#2833](https://github.com/RovxBot/homelab-infra/issues/2833) under [#2828](https://github.com/RovxBot/homelab-infra/issues/2828)

**Status** Draft, with partial live qualification on 31 December 2026 ACDT

The matrix combines the 29 December UniFi audit and owner-applied changes
recorded in the private *Homelab Network Reference and Implementation Plan*,
Revision 6 §§25–26 and 34, with 31 December Admin client and read-only Homelab
MCP observations. The live UniFi settings tab was visible, but the desktop
app refused attachment because it required a browser network policy. The
Homelab MCP upstreams available in this session provided Kubernetes
observations and had no UniFi console adapter. Current Policy Engine order,
object membership, rule counters, effective defaults and per-network IPv6
settings remain unverified. This audit made zero live configuration changes.

## VLAN and zone reference

These are migration-record assignments. The private network plan retains
exact addresses, scopes, object members and port maps. Admin routing to
Kubernetes and Management was observed again on 31 December.

| Zone in migration record | Network and IPv4 prefix length |
| --- | --- |
| Internal | Legacy Manage VLAN 1 /24, Wi-Fi VLAN 10 /26, IoT VLAN 20 /26, LAN VLAN 30 /27, Media VLAN 50 /27 |
| Work | Work VLAN 35 /29 |
| Hotspot | Guest VLAN 40 /26 |
| Kubernetes | Kubernetes VLAN 60 /27, static nodes, no DHCP |
| Storage | Storage VLAN 70 /28, staged while production NAS remains on VLAN 1 |
| Surveillance | Surveillance VLAN 80 /27 |
| Administration | Admin VLAN 90 /28 |
| Management | Management VLAN 99 /27 |
| VPN, Gateway, External | Inspect tunnel interfaces, gateway-local services and WAN bindings separately from VLAN networks |

## Firewall matrix

| Source → destination | Recorded policy or intended boundary | Evidence and remaining check |
| --- | --- | --- |
| Guest → Gateway, WAN, private networks | Required DHCP/DNS and Internet, private destinations and management denied. Check same-SSID client isolation separately. | Test lease, DNS and Internet, then deny to a live VIP, node and management listener. Check discovery and peer isolation. |
| IoT ↔ trusted networks and Kubernetes | IoT shares Internal with Wi-Fi, LAN, Media and legacy Manage. Keep the exact HA-to-device exceptions for AirTouch TCP 9200, Apollo TCP 6053 and Fronius TCP 80. Restrict new IoT-initiated sessions to approved destinations. | The migration handback passed functional HA integrations. Current Internal→Internal policy and its IoT negatives remain untested. Verify IoT and legacy Manage are excluded from trusted source groups. |
| Work → WAN and private networks | Permit required Internet, DNS and employer VPN traffic with stateful replies. No unsolicited inbound, home-service access, forced DNS redirect or mDNS exposure intended. | Test both devices on their actual access ports, VPN reconnect, routes, VPN DNS and a real transfer. Test private destinations with VPN up and down where practical. |
| Kubernetes ↔ Media | Cast control goes from the node group to the two receivers on TCP 8008/8009/8443. The independent stream callback goes from those receivers to the node group on TCP 8097. mDNS discovery is a separate relay scope. | Receiver control and actual Chromecast/Shield playback were recorded during handback. MCP found the current Music Assistant endpoint Ready on its host-networked node. Capture discovery visibility and a playback callback from Media, with Guest and Work discovery negatives. |
| Admin, Wi-Fi, LAN, Media → Jellyfin VIP | Owner reported TCP 443 permits with stateful return, using exact source networks and VIP. A VIP-specific deny for other Administration traffic precedes the temporary Admin-to-Kubernetes pass in the approved order. | Admin HTTPS and local DNS verified. Admin non-443 attempts failed to connect. Confirm matching UniFi rule, Wi-Fi/LAN/Media playback, denied VLANs, health-check NodePort isolation, source preservation and failover. [Jellyfin acceptance and rollback](jellyfin-lan-https.md#dedicated-jellyfin-https-vip-activation) |
| Trusted clients and Media → Kubernetes NodePorts | Prior audit recorded Media to Jellyfin TCP 32096 and Wi-Fi/LAN to Jellyfin 32096 and Immich 30283, scoped to the designated entry node. Confirm the trusted HA/MA port object and sanctioned Gitea HTTP 30301/SSH 30222 sources. | Admin reached Jellyfin and both Gitea listeners through local and forwarded entry nodes. Guest/IoT/Work negatives and forwarded source identity remain untested. Keep Gitea's public route separate from its LAN NodePorts. |
| Admin → Management and Gateway | Preserve Admin-to-switch SSH, intended UDM/USW/AP management, and gateway DNS. Restrict management listeners to approved sources. | Admin reached both Dell SSH listeners and the independent gateway DNS address. Confirm approved authenticated access, AP adoption, an independent fallback and a deny from Guest or IoT. |
| Surveillance ↔ Protect and Admin | Target only approved recording, viewing and management paths. Restrict unrelated camera-initiated traffic. | Cameras were online and recording during migration. Confirm present Protect recording and a negative from an unapproved segment. |
| VPN and WAN ↔ private services | Preserve published OCI and Cloudflare paths. Restrict private tunnel peers to approved routes and management access. The Jellyfin VIP and Gitea LAN NodePorts have no intended WAN forward. | OCI administration and public game forwarding passed at handback. Public Jellyfin and Gitea URLs responded from Admin on 31 December. Direct WAN and unauthorized VPN peer negatives remain untested. |
| Kubernetes ↔ legacy NAS and Storage | Preserve active legacy NAS NFS paths and their required replies pending storage cutover. | The migration record showed NAS rule hits. Retire only after the [NAS cutover](https://github.com/RovxBot/homelab-infra/issues/2832) and [legacy cleanup](https://github.com/RovxBot/homelab-infra/issues/2834) gates. |

## Live evidence on 31 December 2026 ACDT

- From the wired Admin VLAN with system DNS and again pinned to the
  dedicated VIP, Jellyfin returned HTTP 204 with TLS verification result 0.
  The Admin gateway answered the A record via UDP and TCP. The AAAA query
  returned NOERROR with zero answers. Private playback was separately
  confirmed by the owner. [#2812 acceptance](https://github.com/RovxBot/homelab-infra/issues/2812#issuecomment-8211119859)
- On the same VIP, wrong HTTP Host returned 421 and wrong TLS SNI failed the
  handshake with an unrecognized-name alert. TCP 80 failed immediately and
  TCP 32096 timed out. Those four negatives show application rejection or
  lack of connectivity from Admin. A matching gateway verdict is still
  needed to attribute the non-443 results to firewall policy.
- Homelab MCP returned a TCP 443 LoadBalancer with external traffic
  policy `Local` for the VIP, and Ready IPv4 EndpointSlices for the original
  Jellyfin and Gitea Services. Using those endpoints to select the test
  nodes, the Admin client received Jellyfin HTTP 302, Gitea HTTP 200 and
  a Gitea SSH banner from both backend-local and cross-node entry. This
  measured reachability, with authentication and translated backend
  identity outside the probe. Public URLs returned Jellyfin HTTP 302 and
  Gitea HTTP 200 with normal TLS verification from the same Admin client.
- Both Dell management addresses returned SSH banners from Admin. The
  workstation had no IPv6 address or IPv6 default route in this sample.
  This sample and the VIP's empty AAAA response leave IPv6 on every other
  network and on WAN unqualified. Prior functional evidence for casting,
  cameras, private integrations and OCI is retained with the migration
  checkpoint. [VLAN60 handback](vlan60-restoration.md#acceptance-record--30-december-2026-acdt)

## Dell switching evidence

The two 27 December running-config exports predate the cutover and show
VLAN 1 management and General-mode uplinks with the old tagged set. Use the
later migration evidence for the post-change checkpoint. It recorded both
Dell management interfaces on VLAN 99, 10 GbE General-mode uplinks with
native VLAN 1 and tagged migrated networks, tagged Management on the AP
ports, and tagged Kubernetes plus native VLAN 1 on the Talos-facing ports.
The office switch was the observed RSTP root at default priority. The server
switch's office-facing link was the root port and its upstream-facing link
was designated forwarding. The proposed priority changes had no execution
evidence. Office startup save preceded the final AP tag edits, and final
server startup save was unverified. SSH reachability confirms a management
path today. Current root/port roles, final running-to-startup parity and
unused-port inventory still require switch readback. Keep the native VLAN
and current spanning-tree settings while their tracked dependencies remain.

## Remaining acceptance and change gate

1. Restore console attachment or review a current private Policy Engine
   export with its matching network/object and mDNS views. Capture per-pair
   order, built-ins, enabled state, address family, stateful return,
   counters and exact object members. Start with Internal→Internal and
   Internal/Administration→Kubernetes. Check the VIP allow and non-443 deny
   before the temporary Admin pass, verify obsolete addresses and duplicate
   rules against recent hits and offline clients, and check peer, Gateway
   and WAN exceptions. A zero-hit rule alone is insufficient for retirement.
   [UniFi zone policy precedence and return behavior](https://help.ui.com/hc/en-us/articles/115003173168-Zone-Based-Firewalls-in-UniFi)
2. Collect one positive and one negative against the same known-live
   destination per affected boundary, with timestamps and matching UniFi
   rule or flow evidence. Use the matrix to batch the actual Guest, IoT,
   Work, Media and approved Wi-Fi/LAN client checks. Include VPN and WAN
   ingress from their own sources. For NodePorts, note the backend-local
   and forwarded entry and record the backend-visible source via the
   existing operator capture. Reuse the accepted workload verdicts from
   [#2350](https://github.com/RovxBot/homelab-infra/issues/2350).
3. Compare WAN delegation, each VLAN's router advertisements, SLAAC and
   DHCPv6, routed global/ULA prefixes, DNS and per-rule IP versions. Test
   eligible VLANs using forced IPv4 and IPv6 and actual listener addresses.
   Check direct IPv6 access independently of DNS, preserve required ICMPv6
   and neighbor discovery, and document networks with no routed IPv6
   evidence. [UniFi IPv6 configuration](https://help.ui.com/hc/en-us/articles/36378535649687-Configuring-IPv6-in-UniFi)
4. Before applying a proven narrow correction, retain the original policy
   state and order privately and verify independent management reachability.
   Batch compatible matches, then rerun the affected allow, deny, management
   and public/integration controls. If a control regresses, restore the
   exact edited rules and order, then reconfirm the baseline. Keep current
   broad temporary Admin and legacy NAS exceptions under their linked
   retirement gates. Read back Dell running/startup config, RSTP and LLDP
   before closing the switch review.
