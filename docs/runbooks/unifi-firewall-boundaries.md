# UniFi firewall and VLAN boundaries

**Intended Wiki page** [Network Architecture](https://github.com/RovxBot/homelab-infra/wiki/Network-Architecture)

**Tracking** [#2833](https://github.com/RovxBot/homelab-infra/issues/2833) under [#2828](https://github.com/RovxBot/homelab-infra/issues/2828)

**Status** Draft, with partial live qualification on 31 December 2026 ACDT

The current Policy Engine baseline comes from the 31 December controller V2
readback via Homelab UniFi MCP. It supersedes the earlier console attachment
blocker and corrects the recorded Administration-to-Kubernetes rule order.
The private Revision 6 network plan and the earlier client probes supply
historical and functional evidence. This read-only audit made zero live
configuration changes. [31 December live audit](https://github.com/RovxBot/homelab-infra/issues/2833#issuecomment-8242611620)

## Live VLAN and zone reference

The controller returned 12 zones and 14 networks. Its route readback showed
12 connected IPv4 LAN prefixes, a policy-based IPv4 default, a DHCP IPv4
default, carrier NAT space and IPv6 routes. Route presence alone leaves
client routing, WAN failover and employer VPN use open.

| Zone | Network and IPv4 prefix length |
| --- | --- |
| Internal | Legacy Manage VLAN 1 /24, Wi-Fi VLAN 10 /26, IoT VLAN 20 /26, LAN VLAN 30 /27, Media VLAN 50 /27 |
| Work | Work VLAN 35 /29 |
| Hotspot | Guest VLAN 40 /26 |
| Kubernetes | Kubernetes VLAN 60 /27, DHCP off |
| Storage | Storage VLAN 70 /28, DHCP off. The active NAS endpoints remain on legacy Manage |
| Surveillance | Surveillance VLAN 80 /27 |
| Administration | Admin VLAN 90 /28 |
| Management | Management VLAN 99 /27 |
| External | Two WAN networks |
| Gateway, VPN, DMZ | No network bindings in the zone inventory. Inspect gateway-local, tunnel and WAN paths separately |

## Live firewall matrix

All 51 user policies were enabled. Of these, 50 were IPv4-only. The
Work→Gateway block covers both families. The inclusive inventory returned
234 predefined policies, including generated return rules and zone defaults.
The rows aggregate same-purpose entries. Order numbers below are first-match
positions within the named pair, ahead of its predefined rules. V2 policy
IDs and Integration API order IDs use separate namespaces.

| Source → destination | Live user policy and precedence | Relevant predefined behavior or remaining check |
| --- | --- | --- |
| Internal → Internal | 1 IPv4 established/related return, 2 Media → legacy HA group TCP 32096/8123, 3 IoT → legacy HA group TCP 8123, 4–6 IoT blocks to Manage/Wi-Fi/LAN, 7 IoT private IPv4 block, 8 Media private IPv4 block | Default allow follows these entries. Check routed IoT/Media negatives and same-segment isolation separately. |
| Internal → Hotspot / External / VPN | Each pair starts with IPv4 established/related return, then the legacy Media and HA allows. IoT private IPv4 and Media private IPv4 blocks follow. Hotspot also has an explicit IoT → Guest block. | The old group members belong to legacy Manage addressing. Keep zone matching when reviewing the cross-zone copies. |
| Internal → Gateway | IoT and Media each have IPv4 return, gateway administration TCP block and SNMP UDP block. The Media administration block also includes TCP 1025. | Verify lease, DNS and a management listener denial from a sourced client. |
| Internal → Kubernetes | 1 Media → Jellyfin node TCP 32096, 2 Wi-Fi/LAN → same node TCP 32096/30283, 3 Wi-Fi/LAN → new node group TCP 8123/8095, 4 two Media receivers → new node group TCP 8097, 5 Wi-Fi/LAN/Media → Jellyfin VIP TCP 443 | Generated return rules for permitted Kubernetes initiators and a default block follow. No new IoT-initiated HA callback allow appears in the pair. |
| Kubernetes → Internal | 1 temporary new-node → legacy-node allow, 2–4 exact legacy NAS NFS rules, 5–7 HA to AirTouch TCP 9200, Apollo TCP 6053 and Fronius TCP 80, 8 Chromecast control to the two Media receivers TCP 8008/8009/8443 | Preserve the independently targeted NAS rules and distinguish HA-initiated sessions from device-initiated callbacks. |
| Administration → Kubernetes | 1 temporary single-host IPv4 allow for all protocols/ports. No user entries after predefined rules. | The only predefined entry for this pair is Block All Traffic. The temporary pass wins for its source. |
| Administration → Internal, Storage, Surveillance, Management | The same Admin host has temporary passes. Administration → Management also allows TCP 22/443/1025 ahead of its temporary host pass. | Preserve existing administration. Internal → Management has a predefined default block. |
| Work → Gateway / External / Internal | Gateway order is 1 IPv4 DHCP UDP 67 allow, 2 both-family all-traffic block. External and Internal have no matching user policies. | The Gateway block precedes the default allow, including for gateway DNS. External has invalid-traffic block then default allow. Internal defaults to block. |
| Guest → Gateway / Internal / External | No Guest-specific user policy for these paths. | Hotspot predefined rules provide gateway DNS/DHCP and portal/control traffic before its default block. Internal has restricted DNS and return exceptions ahead of the default block. External has Hotspot authorization rules ahead of default allow. |
| VPN/WAN → private services | Keep published OCI and Cloudflare paths and approved tunnel routes. | External → Kubernetes has predefined return and invalid handling ahead of default block. Independently sourced WAN/VPN tests and forwarding inventory remain open. |
| Surveillance and legacy NAS | Preserve Protect recording and viewing, both legacy NAS endpoints and exact NFS exceptions. | Both NAS endpoints were online in controller inventory. Keep migration and retirement under [#2832](https://github.com/RovxBot/homelab-infra/issues/2832) and [#2834](https://github.com/RovxBot/homelab-infra/issues/2834). |

### Jellyfin VIP and legacy object disposition

- The controller has no Administration→Kubernetes VIP-specific non-443
  deny. The temporary Admin pass is evaluated before the predefined block
  and covers the VIP at every port. The deployed Jellyfin LoadBalancer
  exposes TCP 443 with local traffic policy. The earlier Admin TCP 80 and
  32096 failures and Host/SNI checks establish sampled behavior only. This
  audit found no new exposure or explicit gateway denial for those attempts.
  Keep the write batch empty for this path unless source-matched flow
  evidence demonstrates non-443 reachability or the owner requires a
  gateway-enforced invariant independently of the Service listeners.
  [Jellyfin acceptance](jellyfin-lan-https.md#dedicated-jellyfin-https-vip-activation)
- The seven groups include two eight-member legacy IPv4 groups with identical
  addresses, an eight-member VLAN60 node group, two Cast receivers, private
  IPv4 ranges, an IPv6 host object and a game port group. None of the eight
  old addresses appeared in the UniFi historical client query. Live HA
  EndpointSlice shows one Ready TCP 8123 endpoint on VLAN60. Music Assistant
  is Ready on a current VLAN60 node with host-network TCP 8095/8097.
  The existing Jellyfin NodePort and HTTPS VIP already have separate Media
  rules. The two active legacy NAS addresses are outside both old groups
  and have their own NFS policies. Keep the legacy-node transition rule
  under its retirement gate.
- Avoid repointing either shared legacy group across zones. If a real
  device-initiated HA callback is required, use a separate IoT-device to
  Kubernetes endpoint TCP 8123 rule only after capturing its source and
  destination and deciding how to maintain the host-network destination
  when the pod moves. Establish functional HA/Media coverage and confirm
  legacy rule use before retiring obsolete entries.

### Shield, discovery and Work

- At 01:41:37 UTC on 31 December two blocked TCP flows started from the
  Shield's source port 8009 toward two ephemeral ports on the same Wi-Fi
  client. They lasted about 200 ms and the flow records name position 8,
  the Media private IPv4 block. The reverse tuple query found no matching
  initiator and the audit's allowed-flow query returned no records. The
  flow schema supplies neither TCP flags nor conntrack state. The tuples
  fit Cast replies, but valid responses, late packets after conntrack
  expiry and asymmetric routing cannot be distinguished from these logs.
  Keep the preceding reply policy and the deny. The sample also contains
  blocked traffic to a legacy Jellyfin address on 8096 and unidentified
  UDP 65001 outside the Media subnet. Keep those drops.
- Site mDNS is `mode=all` with reflection scoped to live Manage, Wi-Fi,
  IoT, LAN and Media network IDs. Work, Guest and Kubernetes are excluded.
  To qualify narrower scope, first record service types and discovery on
  the actual controllers and receivers, including HA and Chromecast,
  then identify a candidate exclusion or service filter. Preserve the
  current relay settings pending functional comparisons.
- Work DHCP advertises two external public resolvers. Work→Gateway permits
  DHCP before blocking both address families, and Work→WAN permits ordinary
  egress through the predefined policy. One wired Work client was online.
  DHCP options as received, direct gateway DNS failure and employer VPN
  routes, DNS and data transfer were unobserved. The sampled controller
  logs supplied no Work, Guest or IoT verdicts and there were no online
  Guest clients in the inventory.

### IPv6 configuration and evidence

The primary WAN is configured for prefix delegation with a /56 request.
Legacy Manage is configured for delegated IPv6 and SLAAC. Wi-Fi, LAN, IoT
and Guest have an IPv6 interface type of `none` despite stored RA/SLAAC
fields. The other VLANs also show `none`. Controller IPv6 routes and a
legacy IPv6 host object exist. Verify the address, RA/default route,
listener, packet family and firewall verdict from each relevant source.
The IPv4 rules cannot establish IPv6 parity on legacy Manage or across
the WAN. Keep required ICMPv6 and neighbor discovery.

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

1. Initiate one Cast session from the affected Wi-Fi client to the Shield.
   Record discovery and playback. At the same time, use a narrowly filtered
   capture or controller conntrack view for the exact TCP 8009 tuple and its
   reverse. Correlate SYN, SYN-ACK and flow timestamps with the logged
   verdict. Compare the observation points if state is absent. Confirm the
   independent Music Assistant TCP 8097 callback during playback.
2. From each actual Work device, verify the lease, default route and
   advertised DNS. Resolve through an advertised resolver and check that
   DNS to the gateway is denied. Reconnect the employer VPN and observe
   routes, VPN DNS and a normal transfer. With the tunnel up and down, check
   an approved Internet destination and a denial to a known-live private
   service. From Guest, verify DHCP, DNS and Internet, then test a denial to
   the VIP and an Admin management listener and check client isolation.
   From IoT, confirm HA integration updates and test a denial to one live
   trusted listener. Record timestamps and policy matches, with forced IPv4
   and IPv6 on eligible paths. Test mDNS visibility from the actual Cast
   and HA clients and its absence from Work and Guest.
3. Keep a local wired Admin session and verify an independent authenticated
   controller and switch access path before changing policy. Verify the
   approved management listener from Admin and one denied source. Confirm
   independent gateway DNS, AP adoption, Protect recording and allowed VPN
   and public access. Read back Dell running/startup config, RSTP and LLDP.
   Reuse accepted VLAN60 and workload verdicts. Scope any additional
   NodePort check to affected, still-unqualified source boundaries.
   [Workload acceptance](https://github.com/RovxBot/homelab-infra/issues/2350)
4. The current approved-to-execute set is empty. Once measurements justify
   edits, prepare one private batch with policy IDs, match fields, before
   and after payloads and complete V2 pair orders. Re-read and compare live
   state before preview, verify the owner-only Portal path under
   [#2388](https://github.com/RovxBot/homelab-infra/issues/2388), then obtain
   explicit owner approval for the exact batch before any management write.
5. Capture the original policy fields and order, then apply only the
   approved edits. Read back after each write and abort on drift, ambiguous
   mutation status or a failed control. Read back uncertain outcomes before
   attempting rollback. Using the independent management path if needed,
   restore only the changed policy payloads, remove only newly created IDs
   from the batch, and restore the complete original order of affected
   pairs. Run the changed path's positive and negative checks and confirm
   management and affected service controls. Record the result in #2833.
   Update the epic checklist after owner acceptance.
