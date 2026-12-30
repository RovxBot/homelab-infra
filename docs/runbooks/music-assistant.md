# Music Assistant — Tidal, SHIELD and Koito

- Intended Wiki page: Music Assistant (new).
- Tracking: Music Assistant deployment pull request; runtime acceptance awaits owner setup.
- Status: implemented in GitOps; production rollout and end-to-end qualification pending.

## Design

Music Assistant is a separate, single-instance service, not a Home Assistant
OS app. The official 2.11.0 OCI index is pinned to
`sha256:2cb55dec1724650df3c265bae5a5d9af259a32122b749ec39adbd2a6fb2d43fb`
([publisher package](https://github.com/music-assistant/server/pkgs/container/server/1783526133?tag=2.11.0)).
It reads Tidal through the supported provider; the phone is a controller, not
the Cast sender. Music Assistant sends audio to SHIELD and independently reports
listens to Koito.

The foundation owns a retained 10 GiB RWO Longhorn claim with three replicas,
node-level replica anti-affinity, and normal system-backup coverage; existing
backup schedules and cluster storage settings remain unchanged. One Deployment
with Recreate updates prevents multiple writers to /data. Persistent data includes
the application database, cache, authentication and provider credentials.

Google Cast requires LAN multicast and the player must be able to reach the
server's LAN streaming address. The rootless container uses host networking
with exactly one named Deployment exception to the host-network policy. The
privileged PSA label does **not** permit arbitrary Pod workloads: a fail-closed
namespaced Pod guard denies direct Pod creation, unexpected controller shapes,
root, privilege escalation, additional capabilities, host PID/IPC, host paths,
extra containers and ephemeral containers. Its Ready gate precedes app
reconciliation. The container needs no Kubernetes API credentials. Host network
traffic uses shared node identities, not ordinary pod-network isolation. Do not
claim a Cilium per-Pod firewall applies to it, or activate the staged Gatus
connectivity candidate without separate qualification.

The single ClusterIP exposes only port 8095 to cluster clients. Existing LAN
access to the scheduled node enables setup on TCP 8095 and local player streams
on 8097 (MA may allocate additional protocol ports); no new public tunnel, DNS,
NodePort, firewall rule or router forwarding is created. Use trusted LAN/VPN
first; enable the authenticated Music Assistant remote access feature only after
claiming the admin account. Do not publicly expose the unclaimed setup UI.

## Deployment and validation

After review/CI and merge, confirm the exact applied revision and app readiness:

```sh
flux get kustomizations music-assistant-foundation -n flux-system
flux get kustomizations apps-music-assistant -n flux-system
kubectl -n music-assistant get namespacedvalidatingpolicy music-assistant-pods -o yaml
kubectl -n music-assistant rollout status deployment/music-assistant --timeout=15m
kubectl -n music-assistant get pod,pvc,svc -o wide
kubectl -n music-assistant logs deployment/music-assistant --tail=100
PV=$(kubectl -n music-assistant get pvc music-assistant-data -o jsonpath='{.spec.volumeName}')
kubectl -n longhorn-system get volumes.longhorn.io "$PV" \
  -o jsonpath='{.spec.numberOfReplicas}{" "}{.status.robustness}{"\n"}'
kubectl -n longhorn-system get replicas.longhorn.io -l "longhornvolume=$PV" -o wide
```

Require the dedicated guard to report Ready, the Pod to become Ready with zero
restarts, and the volume to have three healthy replicas on distinct nodes.
Confirm the next existing scheduled B2 recovery point covers this volume
([existing backup procedure](longhorn-volume-backups.md)); do not start a new
fleet-wide backup just to qualify a fresh application. Gatus
`internal/music-assistant` checks TCP API reachability only. Readiness is not
proof of Tidal authentication, player playback, or scrobbling.

Before accepting the privileged PSA namespace, prove admission is fail closed
using server-side dry-runs of the approved Deployment and an owner-less direct
Pod, an adjacent Deployment with hostNetwork, and a Pod with a privileged,
root, or additional container shape. All negative cases must be rejected, and the
real controller-owned Pod must start. Do not schedule actual test Pods or
temporarily weaken policy. Verify the existing Home Assistant and Koito remain
Ready and neither has changed configuration. Verify LAN access from a trusted
client, that the Shield can reach the advertised stream IP, and that there is no
new WAN forwarding or public ingress.

## First login, sources and playback

1. From a trusted LAN client find the current server node with
   `kubectl -n music-assistant get pods -o wide` and open
   `http://<scheduled-node-LAN-IP>:8095`. Create the Music Assistant admin
   account privately; never log or commit credentials. The initial UI is
   reachable on the LAN, so claim it promptly. Confirm unauthenticated clients
   cannot control playback after setup.
2. In **Settings → Music → Add a music source**, add Tidal and approve the
   short-lived device code at `link.tidal.com` while signed into the existing
   Tidal account. Keep authentication material out of Git and chat.
3. In **Settings → Players → Player support**, ensure Google Cast is enabled.
   Wake the actual Shield and select SHIELD Android TV. If autodiscovery fails,
   validate LAN/mDNS and advertised streaming IP settings before using the
   per-provider manual IP option. Do not expose the stream externally.
4. Browse Tidal and queue one track from Music Assistant, then close the phone
   app and verify playback continues. Test pause, resume, skip, volume, sleep and
   wake; note that device/TV audio route and CEC may affect wake.
5. If other Cast audio fails as well as native Tidal phone casting, use a
   reviewed Android TV-compatible Sendspin client such as
   [SendspinDroid](https://github.com/chrisuthe/SendspinDroid) on the Shield.
   It is a third-party alternative, not part of the server image; pair it on
   the LAN and test background and wake behavior. Do not enable insecure
   debugging or automated sideloading. The server does not depend on Tidal's
   mobile Cast implementation in either path.
6. For remote control outside the LAN, prefer trusted VPN or the official
   authenticated Music Assistant remote-access flow. Enable it explicitly in
   Settings → System → Network after first login, using its Remote Access ID
   from the official app. Validate away from Wi-Fi and ensure no anonymous
   control; do not publish a raw listener.

## Direct scrobbling and Home Assistant

Koito v0.3.2 implements `/apis/listenbrainz/1/validate-token` and
`/apis/listenbrainz/1/submit-listens`. Music Assistant 2.11.0 appends those
versioned action paths to the configured root. In Koito, privately create or
retrieve a dedicated API key from Settings → API Keys. Add the ListenBrainz
Scrobbler plugin in Music Assistant; in advanced settings use:

- Base URL: `https://koito.cooked.beer/apis/listenbrainz` (no trailing `/1`).
- User token: the Koito API key.
- Players/users: select only the intended Shield player and listener if desired.

The existing TLS endpoint keeps the token encrypted in transit. No changes
to Koito or its ingress policy are necessary. Do not configure duplicate
Last.fm or ListenBrainz submissions for the same playback. The plugin current
documentation notes that a completed scrobble needs over 90% playback. Test
one fully played track, verify its artist/title and timestamp appear exactly
once in Koito, then test a skipped track and compare the result. Koito may
cache statistics; verify recent listens rather than interpreting totals alone.

### Reconfigure the existing Home Assistant integration after VLAN60

The API and WebSocket client use the existing ClusterIP Service at
`http://music-assistant.music-assistant.svc.cluster.local:8095`. Its selector
follows the current Music Assistant pod, including when the host-networked
pod moves to a different node. Home Assistant uses `ClusterFirstWithHostNet`.
The API Service exposes 8095 only. Music Assistant advertises its own
LAN-reachable stream address on 8097 to Cast players and still needs multicast.
Keep the Music Assistant network and provider settings as configured. If Cast
breaks after rescheduling, verify the advertised stream address from the
player network before changing any server setting.

1. Confirm the Service EndpointSlice points to the Ready Music Assistant pod
   and Gatus `internal/music-assistant` can reach port 8095. Check separately
   from Home Assistant's network namespace using the existing container:

   ```sh
   kubectl -n home-assistant exec deploy/home-assistant -c home-assistant -- \
     python3 -c 'import socket; s=socket.create_connection(("music-assistant.music-assistant.svc.cluster.local",8095),5); s.close()'
   ```

2. In Home Assistant 2026.12.3, open **Settings → Devices & services →
   Integrations → Music Assistant**. Use the existing integration entry's
   three-dot menu and select **Reconfigure**. Enter
   `http://music-assistant.music-assistant.svc.cluster.local:8095` as the
   server URL and submit. Use the direct Home Assistant LAN UI if the tunnel
   is still returning 400. The flow verifies the server ID and updates and
   reloads the same entry, preserving its credentials and entity IDs.
   [Tagged Home Assistant reconfigure flow](https://github.com/home-assistant/core/blob/2026.12.3/homeassistant/components/music_assistant/config_flow.py)
3. If the flow reports a different server or cannot connect, stop with the
   existing entry intact and check the Service, DNS and EndpointSlice. A
   successful Gatus TCP check alone does not prove the Home Assistant client
   can connect. Only reauthenticate through the UI if prompted. Confirm the
   legacy WebSocket errors have cleared, the Music dashboard plays a TIDAL
   track on SHIELD over the advertised 8097 stream, and the completed track
   appears once in Koito.

For a new installation, use **Add integration → Music Assistant**, specify
the same Service URL manually, and sign in through the integration. The
existing dashboard uses entity registry entries from the already configured
server.

## Music dashboard (GitOps)

The sidebar Music dashboard (`/homelab-music/music`) is registered in
`apps/home-assistant/config/configuration.yaml` and mounted through the
hashed Home Assistant ConfigMap. Its native media-control cards use the
Music Assistant playback entities verified in the live entity registry:
`media_player.shed_shield`, `media_player.living_room_living_room_tv` and
`media_player.shield_3` (the SHIELD without an assigned area). The companion
dashboard-display entities are not used for playback. Choose Browse media
on a player to start music from the Music Assistant library; the individual
controls also expose autoplay, crossfade and favoriting.

The legacy Cast and Last.fm cards are removed from the Home view, rather
than deleting their underlying integration entities. Koito's authenticated
listening-history page is embedded using the native HTTPS webpage card;
direct links to its history and statistics remain available. No API tokens,
new ingress, login-gate changes or iframe sandbox relaxation are required.
An authenticated browser session is needed; if the browser blocks embedding
or cookies, use the direct links instead. Embedded rendering has not yet
been validated after deployment.

After review and merge, verify the HA rollout and open the Music sidebar.
Confirm each player can browse its Music Assistant library, play and pause,
and that a completed test track appears in Koito. Confirm the history card
loads with an authenticated session (including mobile if used) and the
Home and Air conditioning views retain their other existing cards. Revert
the dashboard PR to roll back; do not remove the Music Assistant service or
the Koito scrobbler configuration.

## Rollback

Scale the Deployment to zero through a reviewed Git change, or prune only its
workload while retaining the foundation, guard, exception and RWO claim. Remove
the Gatus check if the app is intentionally stopped. Never remove the namespace,
retained PVC/PV, or compensating guard while the privileged namespace is active.
Do not downgrade across a data migration without an independently verified
backup. Revoke Tidal and Koito credentials privately if retiring the app.

## References

- [Server installation](https://www.music-assistant.io/installation/)
- [Tidal provider](https://www.music-assistant.io/music-providers/tidal/)
- [Google Cast](https://www.music-assistant.io/player-support/google-cast/)
- [Koito scrobbler setup](https://koito.io/guides/scrobbler/)
- [Home Assistant integration](https://www.music-assistant.io/integration/installation/)
- [Remote access](https://www.music-assistant.io/settings/remote-access/)
