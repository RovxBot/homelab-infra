# WireGuard (Oracle VPS ↔ Home K8s)

This sets up a **site-to-site WireGuard tunnel** where:

- The **Oracle VPS** is the WireGuard **server** (`wg0`, `10.77.0.1/24`, UDP `51820`).
- Your home cluster runs a **single** WireGuard **client gateway** pod on `metal7` (`wg0`, `10.77.0.2/24`) that **NATs** traffic into your LAN/cluster.

## Kubernetes pieces (this repo)

- Namespace: `wireguard` (`infra/namespaces/wireguard.yaml`)
- Gateway pod: `Deployment/wireguard-client` (`infra/wireguard/wireguard-client-deployment.yaml`)
- Flux-managed secret: `Secret/wireguard-client-conf` from `infra/wireguard/wireguard-client-conf.enc.yaml`

## Public-edge routes

The VPS cluster peer (`10.77.0.2/32`) routes only the required backend /32s:
- `10.70.60.17` (metal7: Immich 30283, Jellyfin 32096, WotLK auth 3724)
- `10.70.60.14` (metal4: WotLK world 8085)

Retain the legacy `192.168.1.197/32` and `192.168.1.47/32` peer routes
until an actual WotLK login is confirmed and their retirement is reviewed.
These routes do not grant general control-plane or LAN access.

Independent VPS administration uses the workstation peer `10.77.0.3/32`
with client AllowedIPs limited to `10.77.0.1/32`. Preserve its server-side
systemd drop-in and never expose public SSH. See the
[OCI edge runbook](../../terraform/oci-free-tier/ops/wireguard/README.md).

## Notes

- The gateway pod is pinned to `metal7`. Change `nodeSelector` if you want another node.
- If Talos doesn’t expose `/lib/modules` or the WireGuard kernel module, the `linuxserver/wireguard` container may not start; in that case we’ll switch to a `wireguard-go` userspace setup.
- Oracle Cloud also has a VCN/NSG firewall: you must allow inbound UDP `51820` to the VPS, otherwise the tunnel will show `sent` bytes but `0 received`.
