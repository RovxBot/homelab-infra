# Oracle VPS Edge over WireGuard

This folder contains the Oracle-side pieces for exposing selected home services through the VPS.

## Intended layout

- `80/TCP` and `443/TCP` terminate on the VPS itself for web apps.
- `3724/TCP` forwards over WireGuard to the home authserver on `metal7` (`10.70.60.17:3724`).
- `8443/TCP` forwards over WireGuard to the home worldserver (`10.70.60.14:8085` on `metal4`).
- `immich.cooked.beer` terminates TLS on the VPS and proxies over WireGuard to `10.70.60.17:30283`.
- `jellyfin.cooked.beer` terminates TLS on the VPS and proxies over WireGuard to `10.70.60.17:32096`.

Immich and Jellyfin are intentional public application routes. Each service's
own login is the access control; do not add Cloudflare Access in front of
these paths unless every intended client is tested with it. The Caddyfile
enforces HTTPS and response security headers, but it is not an authentication
layer. Keep both applications patched, disable unneeded self-registration,
and use unique strong user passwords with MFA where the application supports
it.

## Why the WotLK world port moves off 443

The former WotLK setup used public `443/TCP` as a raw TCP forward. Public `443` now belongs to Caddy; the realm advertises `grim.cooked.beer:8443` and the VPS forwards that port to world TCP 8085.

Relevant current cluster settings:

- Realm public port: the production `realmlist` database setting advertises `grim.cooked.beer:8443`.
- Immich NodePort: [apps/immich/server.yaml](../../../../apps/immich/server.yaml)

## Files

- `vps-public-edge.sh`: iptables rules for web ingress plus WireGuard forwarding.
- `Caddyfile`: TLS reverse proxy config for `immich.cooked.beer` and `jellyfin.cooked.beer`.

`vps-public-edge.sh` accepts separate backend overrides via `WOTLK_AUTH_HOME_IP` and `WOTLK_WORLD_HOME_IP` if auth and world do not live on the same node.

## Administrative SSH access

The preferred management path is a dedicated WireGuard peer for the
administrator's workstation. A dynamic home public IP is not a problem: the
workstation initiates its UDP connection to the VPS, so it needs neither a
static address nor inbound port forwarding. Restrict that peer's client
`AllowedIPs` to the VPS's `wg0` address only; it is an SSH management path,
not a route into the home LAN.

Generate the workstation private key locally, retain it locally (or in the
administrator's password manager), and provide only its public key to the
person performing the server change. Never commit the workstation private key
or the resulting client configuration. On the current edge, use the reserved
client address `10.77.0.3/32` and restrict its client route to `10.77.0.1/32`.

Run `install-admin-wireguard-peer.sh` on the VPS as root with
`ADMIN_PUBLIC_KEY` set to that public key. It persists only the public key in
a `wg-quick@wg0` systemd drop-in; it does not read or overwrite `wg0.conf`.
After the workstation connects, test `ssh ubuntu@10.77.0.1`. Only then run
`restrict-ssh-to-wireguard.sh` as root with `SSH_MIGRATION_CONFIRMED=yes`.
The latter retains the public WireGuard listener but removes the known
unrestricted host SSH rule.

Use [sshd-hardening.conf](./sshd-hardening.conf) as
`/etc/ssh/sshd_config.d/99-homelab-hardening.conf`. Validate it with
`sshd -t` before reloading SSH. It intentionally permits the existing `ubuntu`
and `opc` accounts rather than guessing which one should be removed.

Use [fail2ban-sshd.local](./fail2ban-sshd.local) as
`/etc/fail2ban/jail.d/homelab-sshd.local` while public SSH is still open. It
contains no credentials and rate-limits repeated failed SSH authentication;
it is not a substitute for closing public SSH after the management peer works.

Do not close public `22/TCP` in the host firewall or OCI NSG until the
workstation peer connects and `ssh` over the WireGuard address succeeds. Once
it does, permit TCP/22 only on `wg0`, remove the OCI SSH ingress rule, and
retain public UDP/51820 for WireGuard. This leaves the intended public
Immich/Jellyfin routes and WotLK forwarding unchanged.

## Ubuntu 20.04 ESM bridge

**Status:** Draft. [Tracking issue #2836](https://github.com/RovxBot/homelab-infra/issues/2836).
Intended publication is the OCI edge section of the
[Network Architecture Wiki](https://github.com/RovxBot/homelab-infra/wiki/Network-Architecture).

### Recovery before attachment

1. From the authorized administration peer, verify WireGuard SSH with the
   existing pinned host key. Baseline the public Immich and Jellyfin HTTPS
   paths, both WotLK listeners, a real external WotLK login and world session,
   and the two WireGuard peer paths.
2. In the existing OCI tenancy, identify the running gateway and prove the
   [OCI serial console](https://docs.oracle.com/en-us/iaas/Content/Compute/References/serialconsole.htm)
   works independently of guest SSH, WireGuard and routing. Use the owner's
   existing OCI Console permissions and an independent management connection.
   Reach the running guest's console, sign in with the approved recovery
   identity and verify administrative access with a read-only command such as
   `sudo -n id -u`. An active console connection or a login prompt alone leaves
   recovery unproven. Stop if login requires a reboot or a credential, IAM or
   guest configuration change. Record the result privately and end any
   temporary console connection created for the drill.

### Eligibility and cost

1. In the owner's Ubuntu Pro dashboard, confirm the account's personal
   subscription is free, the gateway's use meets the terms, and the account has
   capacity for this VM. Record the subscription type and eligibility without
   recording the token. Canonical offers
   [personal subscriptions](https://canonical.com/legal/ubuntu-pro/personal)
   and [Ubuntu 20.04 ESM](https://ubuntu.com/20-04).
2. In OCI, confirm the gateway's existing image and subscription, compute
   shape, boot storage and public IP billing metadata. Check
   [Cost Analysis](https://docs.oracle.com/en-us/iaas/Content/Billing/Concepts/costanalysisoverview.htm)
   and usage reports for the resource and associated SKUs, including
   Marketplace or license charges. Check metered usage and gross cost before
   credits as well as the net amount. The candidate path attaches the
   confirmed free Canonical account to the existing guest. It requires no
   Marketplace subscription, new image or OCI resource. Compare the same
   billing scope after attachment once the reporting interval is complete.
   Record eligibility and any expenditure or metering privately. Stop if the
   account or billing evidence is unavailable or shows a new paid service.

### Approved attachment and ESM enablement

From the authorized peer, first read the installed client version, local help,
current entitlement, security status and automatic update configuration.

```sh
cat /etc/os-release
pro version
pro attach --help
pro status --all
pro security-status
apt-config dump | grep -E 'APT::Periodic|Unattended-Upgrade::(Allowed-Origins|Origins-Pattern|Automatic-Reboot)'
systemctl list-timers apt-daily.timer apt-daily-upgrade.timer
```

Proceed with a separate owner approval only after recovery and cost preflight.
If the installed client lacks the required options or an existing updater
could install ESM packages or reboot when the sources appear, stop for an
approved maintenance plan. Check both system timers and any other configured
update automation. Keep the serial recovery path available during the change.

Use the [Canonical attach flow](https://documentation.ubuntu.com/pro-client/en/docs/howtoguides/how_to_attach/)
to select the verified free personal subscription in the owner's browser.

```sh
sudo pro attach --no-auto-enable
pro status --all
```

Verify the subscription and check that attach left the services disabled.
When explicitly approved to enable the ESM sources, enable only the two
security feeds and inspect coverage and the simulated package transaction.

```sh
sudo pro enable esm-infra esm-apps
pro status --all
pro security-status
apt-get -s upgrade
```

Record ESM entitlements, enabled feeds, package candidates and the existing
reboot-required state. Repeat the baseline service and peer checks. Check the
OCI billing interval after it appears. Across this bridge phase, package
installation, reboot and network or security configuration changes require
their own approval. Track supported-LTS migration separately in #2836.

If approved rollback is needed after attachment, disable the ESM feeds and
detach the subscription using [the Pro client](https://ubuntu.com/pro-client/docs/en/docs/references/commands/).
Recheck status and service paths. Detach removes entitlement and feed access.
Any later installed package requires its own rollback and recovery plan.

## Oracle setup order

1. Install and configure WireGuard on the VPS so `wg0` can reach the required home backend IPs, currently `10.70.60.17/32` and `10.70.60.14/32` on the cluster peer `10.77.0.2/32`. Retain the old `192.168.1.197/32` and `192.168.1.47/32` routes during acceptance.
2. Install Caddy on the VPS.
3. Put `Caddyfile` at `/etc/caddy/Caddyfile`.
4. Run `vps-public-edge.sh` as root to install the iptables rules.
5. Open Oracle NSG/VCN ingress for `80/TCP`, `443/TCP`, `3724/TCP`, and `8443/TCP`.
6. Point `immich.cooked.beer` and `jellyfin.cooked.beer` DNS at the VPS public IP.
7. Verify the WotLK realm advertises public `8443` (PR #2767); test a real login from outside VLAN60 and separately test a VLAN60 client.

Terraform's cloud-init now manages this as
`wireguard-edge-forwarding.service`. It waits for `wg-quick@wg0` before
installing the NAT rules and runs again on boot. During initial provisioning it
also reconciles the four exact backend /32 routes on the cluster peer
identified by `10.77.0.2/32`. The same helper runs when materializing the
SOPS-encrypted input for Terraform. It does not change peer keys, routes on
the independent admin peer (`10.77.0.3/32`), or existing AllowedIPs. It
refuses ambiguous peer ownership rather than adding routes to the wrong peer.
The encrypted blob itself is not modified by this change.

The live edge was cut over on 28 December 2026; Immich ping, Jellyfin health
and public game TCP connectivity passed. Actual game login is still pending.
Do not remove the two legacy /32 routes until that test passes and a separate
route-retirement change is approved. Do not run the legacy forwarding script.
The canonical script removes the exact superseded legacy game NAT/FORWARD
rules while leaving peer routes and unrelated firewall rules alone.

No Terraform apply or instance replacement is needed. Verify the installed
canonical script and the existing admin systemd drop-in match the reviewed
configuration before any independently approved live repair. If the public
WotLK ports are unreachable after a host recovery, inspect the unit through
the private WireGuard administration path (restart only after review):

```bash
sudo systemctl status wireguard-edge-forwarding.service
sudo systemctl restart wireguard-edge-forwarding.service
sudo iptables -t nat -S PREROUTING | grep -E '3724|8443'
```

Changes to the OCI instance's `user_data` are intentionally ignored after the
initial boot: the OCI provider would otherwise replace the live WireGuard VM.
Bootstrap improvements take effect on its next deliberate replacement; use the
private administration path for an urgent live repair instead.

## Example systemd bootstrap

```ini
[Unit]
Description=Homelab public edge rules
After=network-online.target wg-quick@wg0.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/opt/homelab/ops/wireguard/vps-public-edge.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
```

## Notes

- `immich.cooked.beer` and `jellyfin.cooked.beer` should be DNS-only in Cloudflare if you keep Cloudflare DNS in front of the VPS. DNS-only records do not hide or protect the VPS IP; the direct public application model above is intentional.
- Caddy targets `metal7` at `10.70.60.17` for the Immich and Jellyfin NodePorts; the Services retain `externalTrafficPolicy: Cluster`.
- The canonical forwarding script defaults auth traffic to `10.70.60.17` and world traffic to `10.70.60.14`.
- Set an explicit `MTU = 1370` in the Oracle-side `wg0.conf`. OCI exposes a jumbo-MTU NIC, and letting WireGuard auto-derive an MTU from that can produce an oversized tunnel MTU for Internet-bound traffic.
- `vps-wotlk-forwarding.sh` is a historical standalone script with old backend defaults. The repository bootstrap uses `vps-public-edge.sh`, not that script. Leave the historical file untouched until any remaining external callers have been ruled out.
