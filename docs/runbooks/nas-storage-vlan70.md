# Serial NAS migration to Storage VLAN70

**Status** Qualified and published. The owner accepted the physical migration and consumer cutover on 31 December 2026.

**Tracking issue** [#2832](https://github.com/RovxBot/homelab-infra/issues/2832)

**Published Wiki** [Network Architecture](https://github.com/RovxBot/homelab-infra/wiki/Network-Architecture#storage-vlan70-migration) at Wiki commit `c91896edff3434dc5e73eee7f6e695038b2cbe83`. The Wiki is the operational summary. This runbook retains the cutover and rollback procedure.

## Acceptance record

The owner confirmed both NAS devices on their Storage VLAN70 addresses, both LACP bonds with two active 1 Gbps members, and the Dell startup configuration saved. All six replacement PV/PVC pairs were Bound. [PR #2868](https://github.com/RovxBot/homelab-infra/pull/2868) merged at `9418d1eb4673983986a7fbdbcbd9d2b5d8246ea3`; kubectl readback showed the affected Flux owners at that revision. The stuck legacy Jellyfin and Radarr Pods were removed. The owner functionally tested Jellyfin, Radarr, Sonarr, SABnzbd and Immich.

The live Restic CronJob uses `nfs-immich-uploads-vlan70` and remains enabled on the ordinary Friday 04:45 Australia/Adelaide schedule. Photos remain on the NAS and Backblaze protection continues through the existing jobs. Observe the next ordinary run as operational follow-up.

Persistent RackStation NTP and NAS bond IPv6 verification are tracked in [#2869](https://github.com/RovxBot/homelab-infra/issues/2869). Legacy claims, NFS exceptions and export ACLs are tracked in [#2834](https://github.com/RovxBot/homelab-infra/issues/2834).

## Confirmed physical mapping

| Device | Switch and ports | LACP | Storage IPv4 |
| --- | --- | --- | --- |
| RackStation RS812+ | UniFi USW Pro 24 PoE, ports 4 and 6 | Existing aggregate, two active members | `10.70.70.10/28` |
| DiskStation DS918+ | Dell N1524, Gi1/0/20 and Gi1/0/22 | Corrected to dynamic Po2, access VLAN70, two active members | `10.70.70.11/28` |

The owner confirmed both bonds have two active 1 Gbps full-duplex links, MTU 1500, and gateway and DNS `10.70.70.1`. SSH, gateway access, DNS and outbound HTTPS passed from both NAS devices. NFS RPC ports and export permissions for Kubernetes `10.70.60.0/27` were preserved. The RackStation clock was corrected with `ntpdate` against `0.au.pool.ntp.org`. Persistent DSM synchronization is a follow-up under #2869.

The owner removed the experimental inter-NAS SMB mount. The split-VLAN TCP 445 allowance was removed in UniFi and readback confirmed its absence.

Use untagged Storage VLAN70, mask `255.255.255.240`, gateway and DNS `10.70.70.1`, MTU 1500 and IPv6 off on both bonds. VLAN70 has DHCP disabled. Before moving either device, check the static reservation and verify the target address is free from a VLAN70 access port. Confirm the existing uplinks already carry VLAN70. Record the current DSM addresses, bond modes, interface memberships, routes, switch profiles and ACLs privately. Test a local switch console and a direct DSM recovery path that survive loss of the current routed session before changing the LAG.

## Staged UniFi policies and preflight

The three IPv4 NFS allows precede their zone defaults and use generated established/related return policies. The legacy NFS rules remain in place for [#2834](https://github.com/RovxBot/homelab-infra/issues/2834). The NFS rules use the same Kubernetes node address group and protocol-specific RPC ports as the live legacy rules. Recheck registrations after changing an address or restarting NFS. Review any port drift before mounting.

| From | To | Protocol and destination ports |
| --- | --- | --- |
| Kubernetes node group | RackStation `10.70.70.10` | TCP `111,892,2049,44272,56187` |
| Kubernetes node group | RackStation `10.70.70.10` | UDP `111,892,2049,42824,57761` |
| Kubernetes node group | DiskStation `10.70.70.11` | TCP and UDP `111,662,892,2049,4045` |

Storage → Gateway and Storage → External are already allowed in the current zone policy. The existing Administration recovery rule is in place. From Administration, `10.70.70.1` answered the `www.synology.com` query over UDP and TCP. Before the physical move, use an authorised VLAN70 access port and an unused, reserved test IP to run the following checks against the actual gateway and the configured egress endpoints. Repeat source-specific checks from each NAS after its move. Check NTP with the configured DSM time server if configured, and verify any enabled DSM update, backup or sync destination that the device actually uses. Review failed paths before proceeding.

```sh
dig @10.70.70.1 www.synology.com A
dig +tcp @10.70.70.1 www.synology.com A
curl -I --connect-timeout 5 https://www.synology.com/
```

The HTTPS probe checks general egress. Use the actual configured HTTPS hostname for any required DSM service. For a configured NTP dependency, query the existing server with a read-only NTP client or use DSM's time-server test. The photo backup's B2 client runs in Kubernetes. Any separately configured NAS-originated B2 flow needs to be identified in DSM before adding an exception. Record NAS-source outcomes during cutover.

## GitOps staging and consumer switch

All six replacement pairs use the suffix `-vlan70` on both object names. Each PV reserves its exact namespaced claim and each claim names its PV. The replacements use `Retain` and per-object Flux prune protection. Paths, capacities, access modes, storage classes and NFSv3 mount options match the legacy pairs. The legacy objects remain declared and bound. The existing `apps-media` and `apps-wotlk` Flux Kustomizations own the new pairs alongside the legacy pairs.

| NAS and export or subdirectory | Legacy PV → namespaced PVC | Consumers moved to the replacement claim |
| --- | --- | --- |
| RackStation `/volume1/emby_media` | `pv-emby-media` → `media/emby-media` | Jellyfin, read-only |
| RackStation `/volume1/emby_media` | `nfs-emby-media` → `media/nfs-emby-media` | Radarr movies and imports |
| DiskStation `/volume1/Plex Media` | `pv-plex-media` → `media/plex-media` | Jellyfin, read-only |
| DiskStation `/volume1/Plex Media` | `nfs-plex-media` → `media/nfs-plex-media` | Radarr download input, Sonarr, SABnzbd |
| DiskStation `/volume1/Plex Media/images` | `nfs-immich-uploads` → `immich/nfs-immich-uploads` | Immich server and `infra/backups/restic-immich-photos.yaml`, which mounts the claim read-only |
| DiskStation `/volume1/Plex Media/Games/ChromieCraft` | `nfs-wow-wotlk-client` → `wotlk/wotlk-client-files` | No current GitOps workload reference. Check live and manual use. |

[PR #2863](https://github.com/RovxBot/homelab-infra/pull/2863) merged and Kubernetes showed all six replacements Bound to their expected PVs. The consumer change switches eight claim references across five Deployments and the Immich Restic CronJob. The GitOps and live workload inventory found no additional consumers or WotLK claim references. A temporary probe on Kubernetes node `metal5` mounted `media/emby-media-vlan70` and `media/plex-media-vlan70` over NFSv3 from `10.70.70.10` and `10.70.70.11`. Both read-only directory reads passed. The probe Pod was deleted and its absence verified. The owner subsequently accepted application behavior after the consumer cutover.

The owner accepts the existing Backblaze photo backup for this migration. Keep photos on the DiskStation and retain the existing Restic B2 backup. The schedule is Fridays at 04:45 Australia/Adelaide. Choose a DiskStation window without an active photo-backup job and finish or roll back before the next scheduled start. Keep the schedule, B2 target, credentials, snapshot identity and retention settings. Preserve the separate Longhorn B2 protection for Immich PostgreSQL. Confirm that the new claim contains the expected photo tree before resuming Immich or letting Restic use that claim. Observe the next normal scheduled run as operational follow-up.

## Physical cutover reference

### RackStation

1. Confirm staging claims are bound and RackStation consumers are quiesced.
2. In UniFi Network, open **Devices → USW Pro 24 PoE → Port Manager**. Edit the existing logical aggregate for ports **4 and 6**. Keep **Operation → Aggregation** with the same members. Set **Native VLAN / Network → Storage (70)** and **Tagged VLAN Management → Block All** on the aggregate. Save and confirm both members are up under the same LAG. Use the preflight local path for the DSM change. [UniFi switch settings](https://help.ui.com/hc/en-us/articles/33402927617047-UniFi-Switch-Settings) · [UniFi access-port VLANs](https://help.ui.com/hc/en-us/articles/26136855808919-Switch-Port-VLAN-Assignment-Trunk-Access-Ports)
3. In DSM **Control Panel → Network → Network Interface**, edit the existing IEEE 802.3ad bond. Set the IPv4 address to `10.70.70.10` using the common settings above and apply. Validate direct DSM access, gateway/DNS and the media export per the checks below.
### DiskStation and Dell Po2

1. Quiesce DiskStation consumers and verify the photo backup window. Open the Dell console and capture this output before editing. Verify VLAN70 is present and tagged on the existing uplink, and Po2 is unused or contains only the two confirmed DiskStation links. Stop if Po2 contains any other port or carries another service.

   ```text
   show running-config interface gi1/0/20
   show running-config interface gi1/0/22
   show running-config interface port-channel 2
   show interfaces port-channel
   show vlan id 70
   show interfaces trunk
   ```

2. Shut both NAS-facing ports while correcting the LAG. Run `no channel-group` on each member only if its captured configuration shows existing membership. Preserve the captured standalone port settings for rollback. Configure Po2 as an untagged access port and add both members in active mode. If old member-specific VLAN or security settings conflict with aggregation, reconcile only the conflicting settings on these two ports using the saved configuration.

   ```text
   configure
   interface gi1/0/20
   shutdown
   no channel-group
   exit
   interface gi1/0/22
   shutdown
   no channel-group
   exit
   interface port-channel 2
   switchport mode access
   switchport access vlan 70
   no shutdown
   exit
   interface gi1/0/20
   channel-group 2 mode active
   no shutdown
   exit
   interface gi1/0/22
   channel-group 2 mode active
   no shutdown
   exit
   end
   show interfaces port-channel 2
   show interfaces switchport port-channel 2
   ```

   [Dell N-Series LACP CLI reference](https://dl.dell.com/manuals/common/n-series-v663_cli_en-us.pdf#page=675) · [Dell N-Series VLAN configuration](https://dl.dell.com/manuals/all-products/esuprt_ser_stor_net/esuprt_networking/esuprt_net_fxd_prt_swtchs/networking-n1500-series_administrator-guide10_en-us.pdf#page=793)

3. On the DS918+, edit the existing bond to **IEEE 802.3ad Dynamic Link Aggregation**, or use **Create → Create Bond** for the two mapped NICs if there is no bond. If Open vSwitch is already enabled, DSM labels its dynamic LACP mode **Balance-TCP**. Apply `10.70.70.11` and the common settings. Use the tested local management path while establishing the bond. Verify both members are active in Po2 and Po2 reports access VLAN70. Save the Dell running configuration with `copy running-config startup-config` after acceptance.
### Common DSM and NFS checks

On each DSM bond select manual IPv4, enter the assigned address, mask `255.255.255.240` and gateway `10.70.70.1`, and select the bond as the intended default route. Enter `10.70.70.1` as manual DNS in the IPv4 dialog or **Control Panel → Network → General**, depending on DSM version. Clear VLAN tagging and jumbo frames, confirm MTU 1500, and set the IPv6 configuration to **Off**. [Synology bond configuration](https://kb.synology.com/index.php/en-global/DSM/help/DSM/AdminCenter/connection_network_linkaggr?version=7) · [Synology LAN settings](https://kb.synology.com/en-us/DSM/help/DSM/AdminCenter/connection_network_lan?version=7)

In DSM, confirm NFS is enabled and review **Control Panel → Shared Folder → Edit → NFS Permissions** for the target share. Preserve the current eligible client scope, access mode, squash, security flavour and subdirectory policy. From an approved Kubernetes node path, run `rpcinfo -p <new-ip>` and `showmount -e <new-ip>`. Mount the expected path with the corresponding manifest options (`nfsvers=3,ro` or `nfsvers=3,nolock`) and check known files, UID/GID and the intended read or write behaviour before workload resume. Include the DiskStation's photo-tree and WotLK subdirectory mounts. Use a known-listening NFS endpoint for a denied-source check. Check existing private DNS aliases and static clients and update only confirmed references to the moving NAS. Keep a record of the previous values.

## Historical consumer reconciliation procedure after approved merge

Live readback on 31 December showed `flux-system`, `apps-media`, `apps-arr` and `infrastructure` active. The root `flux-system` Kustomization owns the three children and can overwrite a suspension patched only onto a child. Active children can also undo manual Deployment scaling and CronJob suspension. Jellyfin and Radarr were pending with one desired replica each. Sonarr, SABnzbd and Immich server were running with their legacy claim references. The Restic CronJob was enabled with zero active Jobs.

Treat the merge as the rollout trigger while the source and children are active. Coordinate the application window before merging. If workloads must remain stopped, establish and verify the hold with the owner across the root and affected children before merging. These commands request reconciliation only and assume the owner has approved rollout and confirmed the controllers are active.

```sh
kubectl -n flux-system get gitrepository flux-system
kubectl -n flux-system get kustomization flux-system apps-media apps-arr infrastructure \
  -o custom-columns='NAME:.metadata.name,SUSPENDED:.spec.suspend,APPLIED:.status.lastAppliedRevision'

request=$(date -u +%Y-%m-%dT%H:%M:%SZ)
kubectl -n flux-system annotate gitrepository flux-system \
  reconcile.fluxcd.io/requestedAt="$request" --overwrite
kubectl -n flux-system wait gitrepository/flux-system \
  --for="jsonpath={.status.lastHandledReconcileAt}=$request" --timeout=2m
kubectl -n flux-system get gitrepository flux-system \
  -o jsonpath='{.status.artifact.revision}{"\n"}'
```

Confirm the source artifact contains the approved merge before requesting the children. Set `approved_revision` to that artifact revision, including the `main@sha1:` prefix.

```sh
(
set -eu
: "${approved_revision:?Set the approved Flux artifact revision}"
request=$(date -u +%Y-%m-%dT%H:%M:%SZ)
for owner in apps-media apps-arr infrastructure; do
  kubectl -n flux-system annotate "kustomization/$owner" \
    reconcile.fluxcd.io/requestedAt="$request" --overwrite
  kubectl -n flux-system wait "kustomization/$owner" \
    --for="jsonpath={.status.lastAppliedRevision}=$approved_revision" --timeout=12m
  kubectl -n flux-system wait "kustomization/$owner" \
    --for=condition=Ready --timeout=2m
done

kubectl -n media rollout status deployment/jellyfin --timeout=5m
kubectl -n media rollout status deployment/radarr --timeout=5m
kubectl -n media rollout status deployment/sonarr --timeout=5m
kubectl -n media rollout status deployment/sabnzbd --timeout=5m
kubectl -n immich rollout status deployment/immich-server --timeout=5m
kubectl -n immich get cronjob restic-immich-photos \
  -o jsonpath='{range .spec.jobTemplate.spec.template.spec.volumes[*]}{.persistentVolumeClaim.claimName}{"\n"}{end}'
)
```

Confirm the deployments use their replacement claims and check pod mount events. Verify expected files, ownership and intended access in the mounted paths. Test Jellyfin playback from both libraries, Radarr and Sonarr imports, SABnzbd download paths and queue, and representative Immich photos plus an ordinary upload. Confirm the Restic template points to `nfs-immich-uploads-vlan70` and observe the next normal run as operational follow-up. Check the WotLK subdirectory through an approved read-only mount if manual use is confirmed. Verify the expected denied NFS path and confirm persistent RackStation NTP.

## Rollback

Stop the current unit for lost management, LACP, DNS or required egress, incorrect RPC ports or exports, wrong mount contents or failed application checks.

1. Quiesce consumers of the affected NAS through GitOps. If DiskStation is affected, keep its photo job away from the failing claim and restore its old template before the next scheduled start.
2. Through the local recovery path, restore the captured DSM bond/member settings, IPv4, default route, DNS and IPv6/MTU settings. For RackStation, restore the captured native VLAN and tagged VLAN settings on the existing aggregate. For DiskStation, shut Gi1/0/20 and Gi1/0/22, remove their Po2 membership, restore their captured configuration and original membership, and restore or remove Po2 according to its saved prior state. Re-enable only the ports that were enabled previously. Restore any changed DNS records and verify the old endpoint's management, RPC and expected export contents before remounting.
3. Revert only the current unit's consumer claim references, including the Restic template for DiskStation, through GitOps. Verify fresh mounts and rerun the relevant workload checks. Retain all legacy and replacement objects, data and recovery points. If the old endpoint cannot be recovered or Restic reaches a faulty mount, stop and record the state for recovery.

Restore a rule's prior state if the firewall staging itself causes a problem by disabling the affected new `VLAN70 -` NFS policies in UniFi and verifying their generated reply rules are inactive. Keep legacy firewall retirement under [#2834](https://github.com/RovxBot/homelab-infra/issues/2834).
