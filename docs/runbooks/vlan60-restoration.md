# VLAN60 restoration and Flux handback

Intended Wiki page is [Cluster Maintenance](https://github.com/RovxBot/homelab-infra/wiki/Cluster-Maintenance). Tracking is [remediation PR #2811](https://github.com/RovxBot/homelab-infra/pull/2811), following [OCI edge #2787](https://github.com/RovxBot/homelab-infra/pull/2787), [Home Assistant #2788](https://github.com/RovxBot/homelab-infra/pull/2788) and [Kubernetes maintenance #2793](https://github.com/RovxBot/homelab-infra/pull/2793). Status is implementation pending merge and production acceptance.

## Current platform

The operator reported the cutover complete on 28 December 2026. Cluster
`cooked-k8s` runs Talos v1.13.14, Kubernetes v1.35.12, Cilium v1.19.6,
Longhorn v1.13.0 and Flux v2.9.0. VLAN60 is `10.70.60.0/27` with gateway
`10.70.60.1`. Use API endpoint and service-account issuer
`https://10.70.60.5:6443`.

| Node | Role | Internal IPv4 |
| --- | --- | --- |
| metal0 | Control plane | 10.70.60.10 |
| metal2 | Control plane | 10.70.60.12 |
| metal3 | Control plane | 10.70.60.13 |
| metal4 | Worker | 10.70.60.14 |
| metal5 | Worker | 10.70.60.15 |
| metal6 | Worker | 10.70.60.16 |
| metal7 | Worker | 10.70.60.17 |
| metal8 | Worker | 10.70.60.18 |

The operator reported eight Ready nodes and three healthy etcd members, with
39 healthy attached Longhorn volumes and eight intentionally detached.
The Arch inventory records all eight nodes as untainted and schedulable before
maintenance. Restored read-only MCP access confirmed the eight Ready nodes,
the suspended Flux root, nine Ready StackRox deployments, eight Ready
collectors and the Ready Music Assistant endpoint on metal8. Reconfirm live
state before applying the handback.

## Application connectivity

- **StackRox.** Central's egress CIDR on TCP 6443 must match the API VIP used by
  its persisted Kubernetes service-account M2M integration. The operator has
  already updated the integration in Central and reported nine Ready
  deployments and eight Ready collectors. Confirm OIDC discovery and
  config-controller authentication after reconciliation. [StackRox runbook](stackrox.md)
- **Home Assistant.** Cloudflared is pod-networked and uses the Home Assistant
  ClusterIP on TCP 8123. The Cloudflared Cilium candidate for TCP 8123
  selects Cloudflared and matches host and remote-node destinations. It
  remains outside the production graph, as does the transitional Cloudflared
  Kubernetes NetworkPolicy. Keep those candidates staged. The reported
  HTTP 400 confirms that the live request reached the HA listener. Home
  Assistant runs on the host network. The Service follows the HA pod, but it
  does not give Cloudflared a stable source address. The reported HTTP 400
  identified the Cloudflared node address after translation. Cilium retains
  Geneve and legacy host routing with kube-proxy. Cloudflared has hostname
  spread and can schedule on all eight nodes, so the proxy list uses their
  eight explicit IPv4 /32s. The allowlist also trusts forwarded headers from
  any traffic that reaches HA with one of these same source addresses,
  including host-networked processes and other masqueraded flows already
  allowed to reach 8123. Avoid expanding reachability to the listener. A
  dedicated proxy source would require additional routing or a proxy
  listener. Pinning Cloudflared would constrain failover and would still
  share node identity. Review this list when a node or its address changes.
- **Home Assistant storage.** Version 2 runs in the existing Recreate
  Deployment's init container even when the first migration marker exists.
  It accepts only the expected HTTP 3.2 schema with a completed YAML import,
  no pending settings trial and an existing forwarded-header trust list.
  It removes exact retired control-plane /32s, preserves other entries and
  writes only the changed trust list. The atomic store replacement retains
  owner and private file mode. The v2 backup and marker are separate.
  A first install imports the same list from HTTP YAML. Validate external
  access from both tunnel connectors and check for new untrusted-proxy
  errors. Avoid rescheduling healthy connectors solely for a test.
- **Music Assistant.** Reconfigure the existing Home Assistant entry with
  `http://music-assistant.music-assistant.svc.cluster.local:8095` through the
  supported UI. Check DNS, API and WebSocket access from HA, plus the
  LAN-reachable Cast streaming address on 8097. [Exact procedure and playback checks](music-assistant.md#reconfigure-the-existing-home-assistant-integration-after-vlan60)

- **Internal Jellyfin HTTPS.** The new ingress waits for its delegated
  production certificate. Obtain separate UniFi and Cloudflare approval,
  publish the challenge CNAME before the handback, then validate the private
  listener, exact Jellyfin Known Proxy and monitoring. Existing NodePort
  and OCI access continue independently. [Internal Jellyfin runbook](jellyfin-internal-https.md)

## Address audit and deliberate exceptions

The tracked configuration audit covered Cilium and Kubernetes policies,
Cloudflare tunnel origins, internal DNS and Gatus, Zabbix, MCP and
authentication, API endpoints, application and NodePort references, backup
and maintenance scripts, Terraform/OCI and WireGuard, CI and runbooks.
The committed tunnel origins, internal DNS, Gatus and Zabbix checks, and the
MCP auth chain contain no retired node or VIP literal requiring migration.
This audit has Git scope. Validate workstation kubeconfig/Talos endpoints,
router configuration, and runtime or UI-only settings separately.

- Homepage now links Jellyfin via `10.70.60.17:32096` and Longhorn via
  `10.70.60.10:30080`. Its LAN host allowlist uses
  `10.70.60.10:30300`. The Gitea SSH clone address uses
  `10.70.60.10:30222`. Check reachability from the intended LAN/VPN
  client, including Gitea SSH advertisements and LAN HTTP on 30301.
- Household LAN policies retain `192.168.1.0/24` for the existing clients
  of Gitea, media, dashboard and security applications,
  Immich, MQTT and WotLK. NAS endpoints `192.168.1.153` and
  `192.168.1.154` remain in the NFS PVs and associated documentation.
- OCI uses Jellyfin `10.70.60.17:32096`, Immich `10.70.60.17:30283`,
  WotLK auth `10.70.60.17:3724` and world `10.70.60.14:8085` on public
  port 8443. Legacy `192.168.1.197/32` and `192.168.1.47/32` peer
  routes remain transitional pending OCI acceptance. The reconciliation
  helper, example and tests model these routes. The active edge script
  references the old addresses for DNAT cleanup. The separate
  `vps-wotlk-forwarding.sh` is historical and may have external callers.
  Preserve the independent administrative WireGuard peer. [OCI procedure](../../terraform/oci-free-tier/ops/wireguard/README.md)
- Retain the former VIP `192.168.1.199` in the historical Tuppr activation
  gate and qualification record. That dual-VIP gate belongs to the old
  maintenance procedure and cannot pass on the cutover cluster. Keep the
  suspended upgrade plans, corrected Tuppr default-deny, GPU schematic and
  system extensions. The staged Tuppr policy and Job fixture use the current
  node addresses. Its readiness wait uses `status.conditionStatus.ready`.
  [Tuppr runbook](tuppr.md)
- Test fixtures for migration inputs, household LAN policy, transitional
  edge routes and evidence under `docs/ci/evidence` deliberately retain
  the recorded addresses.

## Arch operator sequence

1. Obtain explicit merge and restoration approval and green CI. Use a
   checkout at the exact reviewed merge SHA. Keep unrelated main merges
   paused during handback. Review the diff from the last production Flux
   revision to the approved merge, including composed child roots, for
   retired or new workloads, Jobs and schedules. Confirm the three
   previously zero-scale workloads and intended suspension state.
   The script works against the saved names and UIDs and does not recreate
   missing resources or change workload replicas. Existing Flux desired
   state will still be reconciled. Review the three newly enrolled Jellyfin
   ingress Kustomizations and the separate certificate/DNS prerequisites.
2. Check the existing recovery inventory. The Arch baseline from
   `~/.talos-upgrade-path` is
   `~/homelab-backups/talos-upgrade/20261228-162236`. The restoration
   directory is selected by `~/.homelab-restoration-path`. Its
   `original-replicas.tsv` and the original `shutdown-group*.tsv` are
   evidence of the prior scale recovery. The cutover snapshot pointer is
   `~/.control-plane-cutover-path`. Keep all recovery material private.
   The script reads `flux-kustomizations.json`, `flux-helmreleases.json`,
   and `workloads.json` for original suspension and zero replicas.
   It never replays saved manifests or runs a new backup.
3. Confirm API readiness, the three etcd members and their common leader,
   and the live node, Cilium, kube-proxy, Longhorn and Tuppr safety gates.
   Confirm root and app reconciliation and CronJobs are still frozen. Keep
   administrative access independent of the in-cluster MCP Portal.

   ```bash
   k() { kubectl --context entra@homelab --request-timeout=30s "$@"; }
   k --server=https://10.70.60.5:6443 get --raw=/readyz
   k get nodes -o wide
   for node in 10.70.60.10 10.70.60.12 10.70.60.13; do
     talosctl -e "$node" -n "$node" etcd status
   done
   k -n kube-system get ds cilium kube-proxy
   k -n longhorn-system get ds longhorn-manager
   k -n longhorn-system get volumes.longhorn.io
   k get kustomizations,helmreleases,cronjobs -A
   k get talosupgrades,kubernetesupgrades
   k -n system-upgrade get networkpolicy tuppr-default-deny
   k -n system-upgrade get jobs
   ```

4. Run the reviewable [Arch shell script](../../ops/vlan60/restore-flux.sh)
   from the exact reviewed checkout. Replace the placeholder with the merge
   SHA. `plan` is offline and emits the saved restoration order. The
   `flux` phase holds the original zero-scale objects and suspended
   resources, parks Tuppr's Kustomization and HelmRelease and holds every
   inventoried CronJob before releasing the root. A resource-level
   `kustomize.toolkit.fluxcd.io/reconcile: disabled` hold prevents the
   parent from reasserting their desired specs. Active HelmReleases are
   resumed with their parents, and Kustomizations follow the saved Flux
   dependency order with exact revision and readiness checks. If it stops,
   inspect the named resource and keep remaining gates closed. A new run
   of the Flux phase requires the root to be suspended again. Review and
   account for any missing or replaced workload against Git and the
   inventory.

   ```bash
   REV='REPLACE_WITH_APPROVED_MERGE_SHA'
   bash ops/vlan60/restore-flux.sh "$REV" plan
   bash ops/vlan60/restore-flux.sh "$REV" flux
   ```

5. Expected workload rolls from this diff are Home Assistant (Recreate),
   Homepage, the MCP Portal, and the Gitea chart workload on SSH config
   change. Validate these explicitly. StackRox's CIDR change updates policy
   only. Review its deployments and collectors in their current rollout.
   The internal-DNS Deployment rolls for the Jellyfin alias and Gatus
   reconciles its Helm configuration for monitoring. The new ingress
   schedules its own Pod. Application-side Known Proxies acceptance is
   separate from the ingress rollout.

   ```bash
   k -n home-assistant rollout status deploy/home-assistant --timeout=5m
   k -n home-assistant logs deploy/home-assistant -c migrate-vlan60-proxies
   k -n homepage rollout status deploy/homepage --timeout=5m
   k -n gitea get deploy,statefulset,pods
   k -n diagnostics-pilot rollout status deploy/kubernetes-mcp-portal --timeout=5m
   k -n stackrox get deployments,daemonsets
   k -n music-assistant get endpointslices -l kubernetes.io/service-name=music-assistant
   curl -fsS --max-time 15 -o /dev/null -w '%{http_code}\n' https://home.cooked.beer/
   ```

   Check HA through an authenticated browser as well. Review MCP Portal
   readiness and Entra tier access with existing diagnostics. Complete the
   Music Assistant UI procedure and application checks above.

6. Compare each originally active CronJob's schedule, timezone, current
   `status.lastScheduleTime`, and `spec.startingDeadlineSeconds` against
   the freeze window. Unsuspending can immediately start work missed during
   the freeze, especially with no deadline. Release each named CronJob
   only after the owner approves the next or catch-up execution. Hold any
   maintenance or backup schedule whose recovery gate remains open, even
   if it was active before. The command restores only an originally active
   saved object with the same UID. Keep originally suspended jobs
   suspended. Use `verify` after all authorised schedules have returned to
   their saved states. It will report any deferred schedule as a difference.

   ```bash
   k get cronjobs -A -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,SCHEDULE:.spec.schedule,TZ:.spec.timeZone,LAST:.status.lastScheduleTime,DEADLINE:.spec.startingDeadlineSeconds,SUSPENDED:.spec.suspend'
   read -r -p "Approved namespace/cronjob: " TARGET
   bash ops/vlan60/restore-flux.sh "$REV" cronjobs "$TARGET"
   bash ops/vlan60/restore-flux.sh "$REV" verify
   ```

7. Inventory the remaining holds and remove only restoration-added holds
   whose reviewed Git explicitly preserves the original suspension or zero
   replicas. Review existing annotations before removing any. Keep Tuppr's
   Kustomization and its HelmRelease suspended. Keep the failed Kubernetes
   upgrade record and completed Talos records, and check for unexpected
   Jobs. Record the final Flux revision, counts, app checks and each
   intentionally deferred schedule in the acceptance record.

## Recovery if reconciliation fails

Pause the affected Flux Kustomization and its parent if the parent would
reassert the setting. Preserve logs and the exact revision before choosing
a Git revert or a focused corrective PR. A full revert would bring back
retired API/node addresses and would not undo Home Assistant's PVC changes.
Keep the VLAN60 policy and persisted StackRox issuer aligned.

For HA first inspect the init-container output. An unsupported schema,
pending settings trial, unsafe file ownership/mode or mismatched v2 backup
is a stop condition. Keep the original v1 and v2 snapshots and markers.
A Git revert alone leaves the migrated HTTP store in place. Prefer the
supported HA HTTP settings UI for any trust-list rollback. If the HTTP
store must be recovered offline, obtain a separate reviewed recovery
change, stop HA first and preserve the current store. Restore only the
verified `http.pre-vlan60-proxies-v2` from that PVC with the original
ownership and mode, atomically. Remove the v2 marker only if the
migration should run again on a corrected configuration. Do not restore
the pre-v1 store for a routine rollback. The old list can reintroduce
proxy HTTP 400 on eligible hosts. If Music Assistant reconfiguration fails,
retain the integration and repair connectivity before retrying the UI flow.
