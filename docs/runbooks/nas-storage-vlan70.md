# Serial NAS migration to Storage VLAN70

**Status** Draft. UniFi access policies staged and read back on 31 December 2026. GitOps definitions are proposed. Live mount and application acceptance are pending the physical move.

**Tracking issue** [#2832](https://github.com/RovxBot/homelab-infra/issues/2832)

**Intended Wiki destination** [Network Architecture](https://github.com/RovxBot/homelab-infra/wiki/Network-Architecture), after acceptance and publication approval.

Move the RackStation first. Complete its media and SMB checks before moving the DiskStation and Immich uploads.

## Confirmed physical mapping

| Device | Switch and ports | LACP | Storage IPv4 |
| --- | --- | --- | --- |
| RackStation RS812+ | UniFi USW Pro 24 PoE, ports 4 and 6 | Keep the working aggregate | `10.70.70.10/28` |
| DiskStation DS918+ | Dell N1524, Gi1/0/20 and Gi1/0/22 | Correct the current configuration with dynamic LACP on Po2 | `10.70.70.11/28` |

Use untagged Storage VLAN70, mask `255.255.255.240`, gateway and DNS `10.70.70.1`, MTU 1500 and IPv6 off on both bonds. VLAN70 has DHCP disabled. Before moving either device, check the static reservation and verify the target address is free from a VLAN70 access port. Confirm the existing uplinks already carry VLAN70. Record the current DSM addresses, bond modes, interface memberships, routes, switch profiles and ACLs privately. Test a local switch console and a direct DSM recovery path that survive loss of the current routed session before changing the LAG.

## Staged UniFi policies and preflight

The four enabled IPv4 allows precede their zone defaults. Controller readback showed their generated established/related return policies and all existing rules preserved. The NFS rules use the same Kubernetes node address group and protocol-specific RPC ports as the live legacy rules. Recheck registrations after changing an address or restarting NFS. Review any port drift before mounting.

| From | To | Protocol and destination ports |
| --- | --- | --- |
| Kubernetes node group | RackStation `10.70.70.10` | TCP `111,892,2049,44272,56187` |
| Kubernetes node group | RackStation `10.70.70.10` | UDP `111,892,2049,42824,57761` |
| Kubernetes node group | DiskStation `10.70.70.11` | TCP and UDP `111,662,892,2049,4045` |
| Legacy DiskStation `192.168.1.154` | RackStation `10.70.70.10` | TCP `445` during the split-VLAN window |

Storage → Gateway and Storage → External are already allowed in the current zone policy. The existing Administration recovery rule is in place. From Administration, `10.70.70.1` answered the `www.synology.com` query over UDP and TCP. Before the physical move, use an authorised VLAN70 access port and an unused, reserved test IP to run the following checks against the actual gateway and the configured egress endpoints. Repeat source-specific checks from each NAS after its move. Check NTP with the configured DSM time server if configured, and verify any enabled DSM update, backup or sync destination that the device actually uses. Review failed paths before proceeding.

```sh
dig @10.70.70.1 www.synology.com A
dig +tcp @10.70.70.1 www.synology.com A
curl -I --connect-timeout 5 https://www.synology.com/
```

The HTTPS probe checks general egress. Use the actual configured HTTPS hostname for any required DSM service. For a configured NTP dependency, query the existing server with a read-only NTP client or use DSM's time-server test. The photo backup's B2 client runs in Kubernetes. Any separately configured NAS-originated B2 flow needs to be identified in DSM before adding an exception. Record NAS-source outcomes during cutover.

## GitOps staging and consumer switch

All six replacement pairs use the suffix `-vlan70` on both object names. Each PV reserves its exact namespaced claim and each claim names its PV. The replacements use `Retain` and per-object Flux prune protection. Paths, capacities, access modes, storage classes and NFSv3 mount options match the legacy pairs. The legacy objects remain declared and bound. The existing `apps-media` and `apps-wotlk` Flux Kustomizations own the new pairs alongside the legacy pairs.

| NAS and export or subdirectory | Legacy PV → namespaced PVC | Consumers for the later claim switch |
| --- | --- | --- |
| RackStation `/volume1/emby_media` | `pv-emby-media` → `media/emby-media` | Jellyfin, read-only |
| RackStation `/volume1/emby_media` | `nfs-emby-media` → `media/nfs-emby-media` | Radarr movies and imports |
| DiskStation `/volume1/Plex Media` | `pv-plex-media` → `media/plex-media` | Jellyfin, read-only |
| DiskStation `/volume1/Plex Media` | `nfs-plex-media` → `media/nfs-plex-media` | Radarr download input, Sonarr, SABnzbd |
| DiskStation `/volume1/Plex Media/images` | `nfs-immich-uploads` → `immich/nfs-immich-uploads` | Immich server and `infra/backups/restic-immich-photos.yaml`, which mounts the claim read-only |
| DiskStation `/volume1/Plex Media/Games/ChromieCraft` | `nfs-wow-wotlk-client` → `wotlk/wotlk-client-files` | No current GitOps workload reference. Check live and manual use. |

After separate approval and merge of the staging PR, verify Flux has reconciled and every replacement claim is `Bound` to its exact PV. Binding can occur before the new IP is reachable and is only an object check. Prepare reviewed per-device GitOps changes to quiesce, switch and resume consumers. For each device, confirm pods and jobs using its old claims have stopped before moving it. Jellyfin and Radarr use both NAS devices, so quiescing those workloads affects both libraries. Switch only the listed claim references, retaining container paths and mount flags. On DiskStation, update the Restic template with Immich's claim switch. Preserve both sets of PV/PVC definitions through rollback and acceptance. [Kubernetes PV binding](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#reserving-a-persistentvolume) · [Flux prune protection](https://fluxcd.io/flux/components/kustomize/kustomizations/#prune)

The owner accepts the existing Backblaze photo backup for this migration. Keep photos on the DiskStation and retain the existing Restic B2 backup. The schedule is Fridays at 04:45 Australia/Adelaide. Choose a DiskStation window without an active photo-backup job and finish or roll back before the next scheduled start. Keep the schedule, B2 target, credentials, snapshot identity and retention settings. Preserve the separate Longhorn B2 protection for Immich PostgreSQL. Confirm that the new claim contains the expected photo tree before resuming Immich or letting Restic use that claim. Observe the next normal scheduled run as operational follow-up.

## Owner cutover

### RackStation and interim SMB

1. Once the staging claims bind and the RackStation consumers are quiesced, also pause use of the DiskStation SMB mount. Record its current UNC, account, mount and reconnect settings, plus any dependent tasks. Capture the existing RackStation SMB share ACL and DSM firewall scope.
2. In UniFi Network, open **Devices → USW Pro 24 PoE → Port Manager**. Edit the existing logical aggregate for ports **4 and 6**. Keep **Operation → Aggregation** with the same members. Set **Native VLAN / Network → Storage (70)** and **Tagged VLAN Management → Block All** on the aggregate. Save and confirm both members are up under the same LAG. Use the preflight local path for the DSM change. [UniFi switch settings](https://help.ui.com/hc/en-us/articles/33402927617047-UniFi-Switch-Settings) · [UniFi access-port VLANs](https://help.ui.com/hc/en-us/articles/26136855808919-Switch-Port-VLAN-Assignment-Trunk-Access-Ports)
3. In DSM **Control Panel → Network → Network Interface**, edit the existing IEEE 802.3ad bond. Set the IPv4 address to `10.70.70.10` using the common settings above and apply. Validate direct DSM access, gateway/DNS and the media export per the checks below.
4. On the still-legacy DiskStation, use **File Station → Tools → Mount Remote Folder → CIFS Shared Folder** to remount `\\10.70.70.10\emby_media` at the existing local folder `/volume1/Mount/emby_media`. In File Station browse to the existing `Mount/emby_media` under the appropriate share. Unmount the old remote folder first using the same interface and confirm the mountpoint is empty. Preserve the existing account, reconnect and access settings. Confirm the RackStation permits SMB TCP 445 from the old DiskStation address during this phase and from `10.70.70.11` after its move, using the existing DSM share permissions. Test representative files and the dependent task. [Synology remote folder mounts](https://kb.synology.com/en-me/DSM/help/FileStation/mountremotevolume?version=6)
5. Switch the two RackStation claims via GitOps and verify Jellyfin playback and Radarr import. Accept the RackStation before scheduling DiskStation.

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
4. Reconnect the same DiskStation SMB mount to `10.70.70.10` and verify its files and dependent task. Both NAS are now in the same VLAN, so check the DSM SMB firewall and any switch port isolation if this path fails. SMB between these hosts at this stage stays at Layer 2. Keep the temporary inter-VLAN rule for rollback and retire it via [#2834](https://github.com/RovxBot/homelab-infra/issues/2834).
5. Validate the new NFS endpoint, switch the DiskStation claims and the Restic template through GitOps, and verify fresh mounts. Check Jellyfin playback, Sonarr and Radarr imports, SABnzbd paths and queue, representative Immich photos and an ordinary upload, and the WotLK client files and existing WotLK connectivity.

### Common DSM and NFS checks

On each DSM bond select manual IPv4, enter the assigned address, mask `255.255.255.240` and gateway `10.70.70.1`, and select the bond as the intended default route. Enter `10.70.70.1` as manual DNS in the IPv4 dialog or **Control Panel → Network → General**, depending on DSM version. Clear VLAN tagging and jumbo frames, confirm MTU 1500, and set the IPv6 configuration to **Off**. [Synology bond configuration](https://kb.synology.com/index.php/en-global/DSM/help/DSM/AdminCenter/connection_network_linkaggr?version=7) · [Synology LAN settings](https://kb.synology.com/en-us/DSM/help/DSM/AdminCenter/connection_network_lan?version=7)

In DSM, confirm NFS is enabled and review **Control Panel → Shared Folder → Edit → NFS Permissions** for the target share. Preserve the current eligible client scope, access mode, squash, security flavour and subdirectory policy. From an approved Kubernetes node path, run `rpcinfo -p <new-ip>` and `showmount -e <new-ip>`. Mount the expected path with the corresponding manifest options (`nfsvers=3,ro` or `nfsvers=3,nolock`) and check known files, UID/GID and the intended read or write behaviour before workload resume. Include the DiskStation's photo-tree and WotLK subdirectory mounts. Use a known-listening NFS or SMB endpoint for a denied-source check. Check existing private DNS aliases and static clients and update only confirmed references to the moving NAS. Keep a record of the previous values.

## Rollback

Stop the current unit for lost management, LACP, DNS or required egress, incorrect RPC ports or exports, wrong mount contents, SMB failure or failed application checks.

1. Quiesce consumers of the affected NAS through GitOps. If DiskStation is affected, keep its photo job away from the failing claim and restore its old template before the next scheduled start.
2. Through the local recovery path, restore the captured DSM bond/member settings, IPv4, default route, DNS and IPv6/MTU settings. For RackStation, restore the captured native VLAN and tagged VLAN settings on the existing aggregate. For DiskStation, shut Gi1/0/20 and Gi1/0/22, remove their Po2 membership, restore their captured configuration and original membership, and restore or remove Po2 according to its saved prior state. Re-enable only the ports that were enabled previously. Restore any changed DNS records and verify the old endpoint's management, RPC and expected export contents before remounting.
3. If rolling back RackStation, restore the DiskStation's captured old SMB UNC at `/volume1/Mount/emby_media` and verify the mount. If rolling back DiskStation alone, keep the RackStation at `10.70.70.10` and reconnect that UNC from the restored DiskStation legacy address using the staged SMB rule.
4. Revert only the current unit's consumer claim references, including the Restic template for DiskStation, through GitOps. Verify fresh mounts and rerun the relevant workload checks. Retain all legacy and replacement objects, data and recovery points. If the old endpoint cannot be recovered or Restic reaches a faulty mount, stop and record the state for recovery.

Restore a rule's prior state if the firewall staging itself causes a problem by disabling the four new `VLAN70 -` policies in UniFi and verifying their generated reply rules are inactive. Keep legacy firewall retirement under [#2834](https://github.com/RovxBot/homelab-infra/issues/2834).
