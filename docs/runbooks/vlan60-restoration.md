# VLAN60 restoration and Flux handback

Intended Wiki page is [Cluster Maintenance](https://github.com/RovxBot/homelab-infra/wiki/Cluster-Maintenance). Tracking is [remediation PR #2811](https://github.com/RovxBot/homelab-infra/pull/2811), following [OCI edge #2787](https://github.com/RovxBot/homelab-infra/pull/2787), [Home Assistant #2788](https://github.com/RovxBot/homelab-infra/pull/2788) and [Kubernetes maintenance #2793](https://github.com/RovxBot/homelab-infra/pull/2793). Status is implementation pending merge and production acceptance.

## Acceptance record — 30 December 2026 (ACDT)

Tracking: #2829, parent #2828. This dated record supersedes historical
pending-acceptance statements below; the handback procedure is retained
for recovery, not an instruction to replay it.

- Eight nodes Ready at Talos 1.13.14 / Kubernetes 1.35.12; three etcd voters
  healthy with matching Raft applied indices. Talos health checks executed
  successfully (node and DNS checks independently qualified).
- Eight Cilium agents Ready; each reported all eight peers reachable,
  with host and endpoint ICMP/HTTP checks successful.
- Both Flux sources Ready at the observed Git main revision
  `5a20aa2d89c89298854830669478d6a001cc6159`; 61/61 Kustomizations
  Ready, 60 applied that revision. Tuppr intentionally suspended at its
  prior revision. All 11 HelmReleases Ready; Tuppr HelmRelease remains
  suspended. All 16 CronJobs remain suspended.
- 53 PVCs Bound; 39 attached Longhorn volumes healthy, eight detached.
  Backup freshness and restore qualification remain #2432; no blanket
  backup acceptance. Schedule handback remains #2830.
- Operator passed 13 functional checks covering HA internal/public UI,
  AirTouch, Apollo, Fronius, Music Assistant Chromecast and Shield playback,
  Koito scrobbling, private/public Jellyfin, download/import, Immich,
  external WotLK login/persistence and authenticated Gitea access.
- All 13 media Services have ready endpoints, including two replicas
  per private HTTPS service. All 13 cert-manager Certificates and requests
  Ready; both DNS deployments 2/2 available. Full per-client TLS and LAN
  qualification remains #2812; future renewal not yet observed.
- OCI administrative WireGuard and public game forwarding passed; Caddy
  and NAT targets use migrated addresses. OS/security debt and legacy
  routes tracked in #2836, coordinated with #2834. Cloud-side exposure and
  reboot persistence not independently qualified.
- Music Assistant registry contains two Shield registrations under one
  integration; actual playback passed. Preserve entity IDs; identify
  active provider and dashboard references before any cleanup.
- Monitoring: nine active Zabbix problems at inspection, including
  security findings and missing assurance evidence. Existing Gatus
  incidents #2528 (registration), #2619 (failed reporting jobs), #2630
  (security publisher) and #2835 (Gitea backup HTTP 503) remain open.
  Their source-owned recovery criteria are not satisfied by this audit.
  Coordinate #2137, #2830, #2139, #2345 and #2432 respectively;
  no forced alert closure or schedule replay.

Operational evidence supports owner review of #2829 with explicit
exceptions. Exact NAS mount inventory, exhaustive inter-app TLS tests,
HA proxy negative tests and stale Shield identity are not independently
qualified; preserve existing behavior and track remaining qualification
through the relevant networking/application work. No live changes were
made during this audit.

The [UniFi firewall boundary audit](unifi-firewall-boundaries.md) records the
post-handback gateway and switching evidence and tracks network qualification.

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
maintenance. Current read-only MCP verification was blocked by connector
reauthentication. Reconfirm live state before applying the handback.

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

Obtain merge and handback approval and green CI. Pause unrelated merges and
other operators' Flux and CronJob writes for the handback. Review the
production diff from the last applied Flux revision to the approved merge,
including Kustomization inventories and Helm chart manifests for removed
resources, namespace deletion, Jobs and schedules. Confirm each of the three
original zero-scale workloads. Confirm no Helm hook, controller or external
schedule can reassert their scale or a frozen schedule during restoration.
The handback models direct Flux ownership, including all inventoried
CronJobs. Review native Longhorn recurring schedules separately.

Run from the approved merge checkout on Arch with kubectl access, Python
with PyYAML, and Kustomize. Use the workstation's synchronized clock.

```bash
git fetch origin main
REV='<approved 40-character merge SHA>'
git worktree add --detach "../vlan60-handback-${REV:0:12}" "$REV"
cd "../vlan60-handback-${REV:0:12}"
python3 -c 'import yaml'
kustomize version
k() { kubectl --context entra@homelab --request-timeout=30s "$@"; }
bash ops/vlan60/restore-flux.sh "$REV" plan
```

The script reads `flux-kustomizations.json`, `flux-helmreleases.json` and
`workloads.json` from `~/.talos-upgrade-path`. Its lock and
`vlan60-flux-handback.json` checkpoint live under `~/.homelab-restoration-path`.
Keep the original inventory, cutover evidence and checkpoint private. Use the
same directory, checkout and SHA when retrying. The plan prints each
Kustomization's owning Flux object and `dependsOn` edges, its HelmReleases,
the CronJob baseline and explicit Tuppr deviations.

Confirm that independent administration, API and etcd quorum, Cilium and
kube-proxy, and Longhorn are healthy. Verify the approved source artifact
before releasing any holds. The source-controller normally fetches main
during the freeze. If it does not serve the approved artifact, inspect its
suspension and status before changing anything.

```bash
k --server=https://10.70.60.5:6443 get --raw=/readyz
k get nodes -o wide
for node in 10.70.60.10 10.70.60.12 10.70.60.13; do
  talosctl -e "$node" -n "$node" etcd status
done
k -n kube-system get ds cilium kube-proxy
k -n longhorn-system get ds longhorn-manager
k -n longhorn-system get volumes.longhorn.io -o json |
  jq -e '[.items[] | [.status.state,.status.robustness]] as $v |
    ($v | length) == 47 and
    ([$v[] | select(.[0]=="attached" and .[1]=="healthy")] | length) == 39 and
    ([$v[] | select(.[0]=="detached")] | length) == 8 and
    all($v[]; .[1] != "degraded" and .[1] != "faulted")'
k get kustomizations,helmreleases,cronjobs -A
k get talosupgrades,kubernetesupgrades
k -n system-upgrade get jobs
k -n flux-system get gitrepository flux-system -o jsonpath='{.status.artifact.revision}{"\n"}'
```

With the freeze still in place, run:

```bash
bash ops/vlan60/restore-flux.sh "$REV" flux
bash ops/vlan60/restore-flux.sh "$REV" verify
```

The handback checks the saved identities and live ownership against the exact
Git render before writing. It records the holds it adds, protects all
inventoried child Kustomizations and HelmReleases, protects CronJobs and
Git-managed zero-scale workloads, and parks Tuppr. Only then does it release
the root. Each Kustomization waits for its owner and `dependsOn` prerequisites
to be Ready at the approved revision. The stage exposes only its own active
HelmReleases to the owner. Their suspension stays in place until the owner
applies Git or explicitly reasserts its approved active spec in that stage.
The handback verifies the HelmReleases and Kustomization before advancing.
It removes holds only when Git preserves the approved state. It reports the
retained holds, including Tuppr's HelmRelease and deferred schedules.

Flux v2.9.0's pinned kustomize-controller v1.9.1 [excludes held objects from
SSA and its owner-scoped inventory deletion](https://github.com/fluxcd/kustomize-controller/blob/v1.9.1/internal/controller/kustomization_controller.go),
skips them in implicit health checks, and publishes its health check phase
after apply and prune. The handback uses that phase to avoid deadlock when
a Kustomization waits on Helm. `spec.suspend` is the controller gate for the
held Flux objects. A Kustomize hold only covers the Kustomize owner's direct
writes and pruning of that object. Keep the separate review for namespace
cascades, Helm hooks, Helm pruning and other controllers. The approved root
already declares Tuppr suspended, including when its Kustomization is absent
from the saved inventory. The existing Tuppr HelmRelease must be present.
Keep both suspended; preparation confirms their live suspension before restoring the root,
and subsequent stages reject suspension drift. The script accepts the failed Kubernetes
plan or its explicitly parked Pending state with current-generation Suspended conditions
and the exact completed historical failure from v1.34.1 to v1.35.12. Both completed Talos
records, all eight Ready nodes at the target versions and terminal upgrade Jobs remain
mandatory. Do not edit the upgrade status or remove its suspension annotation.

If a run stops, inspect the last stage, artifact and named objects read-only.
Keep the remaining holds in place. Resolve the discrepancy and rerun
`flux` with the same checkpoint and SHA. The checkpoint records the active
stage before releasing it and supports interruption with the root already
active. A replaced UID, changed graph, unexpected controller or CronJob, or
lost hold requires review.

## Restore schedules individually

List names, schedules, timezones, last observed slots and current deadlines.
For each originally active CronJob, obtain approval for its **next regular
execution**. Keep backups and maintenance deferred until their independent
gates are met. Leave originally suspended jobs, including WotLK schedules,
suspended. Longhorn native RecurringJobs follow their separate procedure.

```bash
k get cronjobs -A -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,SCHEDULE:.spec.schedule,TZ:.spec.timeZone,LAST:.status.lastScheduleTime,DEADLINE:.spec.startingDeadlineSeconds,SUSPENDED:.spec.suspend'
read -r -p "Approved namespace/cronjob: " TARGET
NS=${TARGET%/*}
NAME=${TARGET#*/}
k -n "$NS" get cronjob "$NAME" -o json |
  jq '{schedule:.spec.schedule,zone:.spec.timeZone,last:.status.lastScheduleTime,deadline:.spec.startingDeadlineSeconds,active:.status.active}'
read -r -p "Most recent scheduled slot in UTC (YYYY-MM-DDTHH:MM:SSZ): " PREVIOUS
read -r -p "Next approved scheduled slot in UTC (YYYY-MM-DDTHH:MM:SSZ): " NEXT
bash ops/vlan60/restore-flux.sh "$REV" cron-start "$TARGET" "$PREVIOUS" "$NEXT"
```

Calculate the two consecutive slots from the live cron expression and its
timezone. For an empty timezone, verify the kube-controller-manager's timezone
before calculating. Use the most recent **scheduled** slot even if its Job
was missed. Arm the schedule well between those slots, between seconds 20
and 34 of a UTC minute. The script checks the time window and sets a temporary
deadline of at most 15 seconds in the same write that unsuspends the job.
That window excludes missed slots for the five-field cron schedules in this
inventory. Keep the Flux hold while the temporary deadline applies. Kubernetes v1.35 otherwise
[considers suspended executions missed](https://v1-35.docs.kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/).

At the approved slot, observe `lastScheduleTime` advance. Complete handback
within 50 seconds of the latest reviewed regular slot, using the timestamp
actually reported by the controller. The command restores the original
deadline, including an unset deadline, and removes only its own hold.
If the next slot is missed or the finish window expires, keep the temporary
deadline and review the next regular slot before trying again. `verify`
reports deferred and armed schedules separately from drift.

```bash
k -n "$NS" get cronjob "$NAME" -w -o custom-columns='NAME:.metadata.name,LAST:.status.lastScheduleTime'
# Stop the watch after the approved run is recorded.
LATEST=$(k -n "$NS" get cronjob "$NAME" -o jsonpath='{.status.lastScheduleTime}')
bash ops/vlan60/restore-flux.sh "$REV" cron-finish "$TARGET" "$LATEST"
bash ops/vlan60/restore-flux.sh "$REV" verify
```

## Validate cluster health

Repeat the API, node, etcd, Cilium, Longhorn and Tuppr checks above. Expect
Home Assistant (Recreate), Homepage, the Kubernetes MCP Portal and Gitea to
roll from this diff. StackRox's change takes effect as network policy.
Check the existing Gitea/Zabbix/Kubernetes MCP tools with approved read-only
access. Use the application procedures for Music Assistant and HA.

```bash
k -n home-assistant rollout status deploy/home-assistant --timeout=5m
k -n home-assistant logs deploy/home-assistant -c migrate-vlan60-proxies
k -n homepage rollout status deploy/homepage --timeout=5m
k -n gitea get deployments,statefulsets,pods
k -n diagnostics-pilot rollout status deploy/kubernetes-mcp-portal --timeout=5m
k -n stackrox get deployments,daemonsets
k -n music-assistant get svc music-assistant
k -n music-assistant get endpointslices -l kubernetes.io/service-name=music-assistant
curl -fsS --max-time 15 -o /dev/null -w '%{http_code}\n' https://home.cooked.beer/
curl -fsS --max-time 15 -o /dev/null -w '%{http_code}\n' http://10.70.60.17:32096/
curl -fsS --max-time 15 -o /dev/null -w '%{http_code}\n' https://jellyfin.cooked.beer/
bash ops/vlan60/restore-flux.sh "$REV" verify
```

Check HA through an authenticated browser, the supported Music Assistant
integration and Cast playback, and Gitea's LAN/web and SSH access. Record
the applied Flux revision, app health and each intentionally deferred
schedule. Shared internal HTTPS is tracked separately in [#2812](https://github.com/RovxBot/homelab-infra/issues/2812).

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
