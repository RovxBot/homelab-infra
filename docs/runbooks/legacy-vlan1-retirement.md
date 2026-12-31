# Retire legacy VLAN1 paths

**Status** Prune protection implemented and verified. GitOps de-adoption is staged for review, pending disposition of legacy kubelet mounts and manual clients.

**Tracking issue** [#2834](https://github.com/RovxBot/homelab-infra/issues/2834), under [#2828](https://github.com/RovxBot/homelab-infra/issues/2828).

**Intended Wiki destination** [Network Architecture](https://github.com/RovxBot/homelab-infra/wiki/Network-Architecture) after retirement and publication approval.

## Read-only inventory

The audit followed the [accepted Storage VLAN70 cutover](https://github.com/RovxBot/homelab-infra/issues/2832) and used the #2868 Git revision, kubectl, UniFi Diagnostics, and NFS export advertisements. Keep tenant-specific client details, controller IDs, rule exports and switch configurations in the private network record.

| Area | Observed state and remaining evidence |
| --- | --- |
| Kubernetes storage | Six legacy and six replacement PV/PVC pairs were Bound. All 12 PVs use Retain. No nonterminal Pod or active workload template in the scanned built-in workload kinds referenced a legacy claim. Three terminal Pods and ten zero-replica ReplicaSets still carry old references, including Deployment rollback history. The old WotLK claim had no references in that scan. Confirm manual WotLK use, any custom workload controllers or ad hoc mounts, and kubelet mount state before retirement. |
| NAS firewall | Three enabled temporary UniFi zone policies allow Kubernetes to the old NAS endpoints, with automatic established/related return handling. They cover RackStation TCP and UDP separately and DiskStation TCP/UDP together. Three matching VLAN70 policies are enabled. The older firewall API returned zero rules because these entries are zone policies. A seven-day UniFi flow query returned one blocked NFS attempt per old endpoint and no allowed entries in that result. The same query returned no rows for the functioning new endpoints, so flow visibility cannot establish absence of usage. Confirm the old addresses are unassigned and the rules lack an allowed consumer before changing them. |
| DSM exports | Advertised RackStation media and DiskStation media exports each allow the Kubernetes subnet and the legacy LAN subnet. Obtain per-share DSM NFS permission settings and attributable client evidence for the legacy entry. Preserve the Kubernetes entry, NFS version and ports, squash, security flavour, subdirectory access and the live exports, including the Immich and WotLK subdirectories. |
| DNS and static clients | The audited workstation resolver returned no PTR for the two old NAS addresses or former API VIP. The [VLAN60 source audit](vlan60-restoration.md#address-audit-and-deliberate-exceptions) found no retired node or VIP in committed tunnel origins, internal DNS or monitoring. Inspect UniFi local DNS/host overrides, DHCP DNS and reservations, client hosts files and cached aliases. Check NAS names and Kubernetes/Talos aliases against the intended private resolvers. Check manual clients and scheduled jobs before removing aliases or changing their TTLs. |
| Kubernetes and traffic policy | The inspected kubeconfig and API EndpointSlice use VLAN60, and all eight nodes report VLAN60 internal addresses. Check other operators' kubeconfigs, Talos client configs, node/interface addresses, routes, Cilium underlay/host identities and static bindings. Legacy subnet source permissions remain in the Gitea, dashboard, WotLK and Mosquitto policies. Separate these from RFC1918 exclusions and historical Tuppr/HA migration inputs. |
| Management and switching | UniFi still has an enabled legacy Manage network with DHCP and a connected route. The client query found offline records and no connected legacy clients. UniFi APs and the adopted switch reported Management VLAN99, but seven visible port overrides still name the legacy network as native. Reconcile the saved Dell running/startup configurations, SVIs, routes, uplinks, native VLANs, switch profiles and offline equipment from current private readback. The running UniFi Network MCP Deployment and its egress policy use the gateway's legacy address. Prove a supported alternative API address, TLS identity and Portal access before removing that gateway address. |
| Edge and network policies | UniFi still has temporary Administration and Kubernetes-to-legacy rules and legacy address objects. The OCI/WireGuard source retains transitional old peer destinations. Confirm the actual running allowed IPs, forwarding, public Jellyfin/Immich and WotLK auth/world paths, Work VPN, IoT/cameras/casting/HA and the independent management path. Follow [#2812](https://github.com/RovxBot/homelab-infra/issues/2812), [#2833](https://github.com/RovxBot/homelab-infra/issues/2833) and [#2350](https://github.com/RovxBot/homelab-infra/issues/2350) for accepted baselines. |

### Storage candidates

| Owner | PV | PVC |
| --- | --- | --- |
| `apps-media` | `pv-emby-media` | `media/emby-media` |
| `apps-media` | `pv-plex-media` | `media/plex-media` |
| `apps-media` | `nfs-emby-media` | `media/nfs-emby-media` |
| `apps-media` | `nfs-plex-media` | `media/nfs-plex-media` |
| `apps-media` | `nfs-immich-uploads` | `immich/nfs-immich-uploads` |
| `apps-wotlk` | `nfs-wow-wotlk-client` | `wotlk/wotlk-client-files` |

## De-adoption checkpoint

The owner accepted the twelve prune annotations after [#2870](https://github.com/RovxBot/homelab-infra/pull/2870) and [#2871](https://github.com/RovxBot/homelab-infra/pull/2871). Direct readback showed `apps-media` and `apps-wotlk` Ready at the #2871 merge, `298556f578063945d0194eeb33dba89b98ec28c3`. All six legacy and six replacement pairs were Bound to the expected claims by UID. All twelve PVs use Retain. Both PV and PVC objects in all twelve pairs have prune disabled. The enabled Immich photo backup template uses the replacement claim.

The built-in workload scan found no nonterminal Pod, active workload template or inline NFS volume using a legacy NAS address or claim. Three terminal Pods and ten scaled-down ReplicaSets carry old references. Talos host mountinfo on all eight nodes found five remaining mounts to the legacy DiskStation endpoint:

| Node | Legacy PV | Mount owner |
| --- | --- | --- |
| metal2 | `nfs-immich-uploads` | Failed Immich Pod |
| metal4 | `pv-plex-media` | Pod UID absent from the API |
| metal5 | `nfs-plex-media` | Succeeded Sonarr Pod and a separate Pod UID absent from the API |
| metal8 | `nfs-plex-media` | Failed SABnzbd Pod |

Hold merge until the owner has reviewed and resolved these mounts and the host mountinfo check is clear. Inspect mount tables without traversing the old NFS paths. For rollback of an application change, reconcile the last known-good Git revision that uses VLAN70 claims. Identify the affected historical ReplicaSets by their claim references and exclude them from emergency Deployment rollback. The old WotLK client claim had no Kubernetes consumer or host mount. Confirm manual use of the ChromieCraft client directory and direct NFS mounts with the owner.

For de-adoption, capture each legacy PV/PVC UID, binding and live prune annotation again before the approved merge. Reconcile the two owners with kubectl and require Ready at the reviewed revision. Compare their inventories and the pre/post live UIDs, bindings, Retain policies and prune annotations. The reviewed render should remove exactly ten media objects and two WotLK objects. A Git revert restores the declarations and cannot restore an object that was independently deleted.

### Independent batches

| Classification | Batch and evidence gate |
| --- | --- |
| Ready for separate review | UniFi MCP VLAN99 endpoint and scoped egress. Retire the VLAN1 egress entry in a separate follow-up after the private Portal accepts the new path. |
| Storage retirement candidates | De-adopt the retained declarations after the mount and manual-client checks. Qualify RackStation TCP/UDP rules as their own batch. DiskStation's rule is held by the stale mounts and manual-client check. Stage each DSM export ACL change separately after private readback of client use and ACL fields. |
| Live policy and recovery references | Gitea HTTP/SSH, dashboard access, WotLK auth/world and Mosquitto contain VLAN1 source CIDRs. Review each policy independently against current translated identities and recovery clients. OCI/WireGuard legacy peer destinations and forwarding defaults require their own route and rollback review alongside #2836. |
| Live shared network references | Keep VLAN1 DHCP, IPv6 RA, mDNS membership, temporary Admin and Kubernetes transit, active legacy rule objects and tagged/native switch dependencies until client and management readback. Offline records, external kubeconfigs, static devices and DNS overrides require owner inventory. |
| Historical records and migration inputs | Keep accepted records and test fixtures. The HA proxy migration recognises old inputs for conversion. The old Tuppr activation script still probes the retired API VIP and should be reviewed for retirement with its owning workflow before any reuse. |

[#2812](https://github.com/RovxBot/homelab-infra/issues/2812) supplies accepted LAN/private HTTPS evidence. [#2350](https://github.com/RovxBot/homelab-infra/issues/2350) supplies accepted scoped Cilium behavior. Reuse both for baseline and keep service tests limited to the specific policies or routes changed here.

## Change sequence

1. **Protect legacy PVs and claims.** After PR review and approved merge, use the [kubectl source reconciliation procedure](nas-storage-vlan70.md#historical-consumer-reconciliation-procedure-after-approved-merge). Wait for the source to contain the approved merge. For the child reconciliation substitute `apps-media apps-wotlk` for the owner list. Verify both owners are Ready at the approved revision and all six legacy PVs and six claims have `kustomize.toolkit.fluxcd.io/prune: disabled`. Compare PV/PVC UIDs and bindings with pre-change readback. Confirm all replacement pairs are Bound and the scheduled Immich CronJob still points to its VLAN70 claim.
2. **Qualify the storage retirement batch.** Refresh the rendered and live workload-reference scan, including Pods, Deployment and ReplicaSet templates, StatefulSets, DaemonSets, ReplicationControllers, Jobs, CronJobs and applicable custom controllers. Capture claim UIDs, PV claimRefs and Retain state. Confirm terminal Pods have no residual mounts, record how to restore a known-good workload revision using VLAN70, and get owner disposition of manual clients and the old NAS addresses. Once qualified, open a separate GitOps PR to remove the six legacy declarations from their owning resource lists with live prune protection verified. The protected objects will remain available for explicit disposition. Keep any later object deletion behind separate authorization and proven recovery evidence. Preserve NAS contents, Retain policies and ordinary backup schedules.
3. **Revoke old NAS paths one NAS at a time after the storage gate.** Export rule order and matching settings privately. Disable only the old destination policy and its generated return handling in one reviewed batch per NAS. Check expected VLAN70 NFS reachability and a denied path against a known listening endpoint, and compare application health with the accepted baseline. Re-enable the same policies in their prior order on regression. In a separate stage, remove only a confirmed unused legacy DSM client entry from the affected share after capturing all ACL fields; restore that exact entry on regression. Keep the export itself and the Kubernetes client entry. Observe backups on their normal schedule. Remove disabled rules only after the owner accepts the observation and rollback disposition.
4. **Replace remaining live consumers before narrowing allowlists.** Move UniFi MCP off the legacy gateway endpoint with a reviewed GitOps PR covering the workload, egress and credential bootstrap endpoint. Validate TLS and private Portal operation on the new address, using the current address as rollback. Prepare separate reviewed policy or edge changes only after replacement source identities, OCI forwarding and WireGuard rollback routes are proven. Check additional DNS records and static clients before retiring their old paths. Keep recovery paths throughout.
5. **Retire switching and routed VLAN1 dependencies last.** Record port-by-port tagged/native assignments, STP and both running and startup configurations. Prove local console access, the independent management path and device adoption before a reversible switch batch. Retest required and denied paths and save startup configuration after each accepted switch batch. Resolve DHCP reservations, disconnected devices, routing/SVI clients and legacy zone references before removing legacy routing or changing the native VLAN. Review unused-port parking and STP changes separately. Restore the previous port and SVI settings from the console on loss of management. Record approvals, results and the final private as-built inventory under #2834.
