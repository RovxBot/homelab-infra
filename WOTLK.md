# WotLK Server Stack

This repo contains my WotLK (AzerothCore + Playerbots) deployment and related tooling. It is designed for my homelab and may require adjustments for other environments.

## What is included

- Auth server, world server, and MariaDB statefulset
- Deterministic `db-import` init containers that apply schema/data updates before the servers start
- World/auth configuration templates
- CronJobs for realm updates, bot maintenance, and custom content
- Optional account management portal assets

Key manifests live under:

- `apps/wotlk/worldserver-deployment.yaml`
- `apps/wotlk/authserver-deployment.yaml`
- `apps/wotlk/mariadb-statefulset.yaml`
- `apps/wotlk/kustomization.yaml` (ConfigMap generator for worldserver config)
- `apps/wotlk/authserver-config.yaml`
- `apps/wotlk/db-bootstrap-cronjob.yaml`
- `apps/wotlk/CLUSTERING.md` (staged ToCloud9 cluster cutover)
- `apps/wotlk/SOLO_COLLECTIONS.md` (SoloCollections deployment and client rollout)

## Prebuilt images

Images are published to GHCR under:

- `ghcr.io/rovxbot/homelab-infra/azerothcore-wotlk`

Tags vary by build and component. The deployments in `apps/wotlk/` reference the exact image tags used by this cluster. To update:

1. Build/publish new images.
2. Update the image tags in:
   - `apps/wotlk/worldserver-deployment.yaml`
   - `apps/wotlk/authserver-deployment.yaml`
   - `db-import` initContainer tags inside those deployment manifests
   - `apps/wotlk/db-bootstrap-cronjob.yaml` (if used)
3. Commit + push to `main` so Flux applies the changes.

Important:
- `db-import` must be rebuilt and redeployed whenever `worldserver` or `authserver` images are rebuilt for an AzerothCore update, because it is the component that applies the database migrations before the servers start.
- Clustering is a deliberate cutover, not a replica-count change. Build a
  libsidecar-enabled image and follow `apps/wotlk/CLUSTERING.md`; clustered
  worldservers must only accept traffic from the ToCloud9 gateway.

## Production MySQL image maintenance

The production database uses an explicitly qualified MySQL 8.4 digest in
`apps/wotlk/mariadb-statefulset.yaml`. Renovate must not update that digest:
an untagged digest update can select a different MySQL release line even when
classified as routine maintenance. Retain `upgrade = NONE`; do not bypass it to
recover from an incompatible image. Validate any future image against an
isolated restore and secure a recovery point before a separately reviewed
production promotion. If an unqualified image is blocked at startup, restore
the last qualified image through GitOps on the existing production PVC, and
verify database readiness, version, and application recovery. A rollback to
an older binary is not safe after a successful data dictionary upgrade.

## Player guild maintenance and tier tokens

**Pending realm qualification** · Wiki destination [AzerothCore WotLK](https://github.com/RovxBot/homelab-infra/wiki/AzerothCore-WotLK)

Apply this configuration only after the worldserver includes [maintenance execution](https://github.com/RovxBot/mod-playerbots/pull/24) and [tier reconciliation](https://github.com/RovxBot/mod-playerbots/pull/25). The image job checks out the module branch at build time. Verify the merged source revision, run the all-images build and review its separate image update before enabling this switch. A config rollout alone can expose older alt enchant replacement behaviour.

1. Group a level 70+ Git Commit bot with a human guildmate. Record gear GUIDs, durability, empty and occupied sockets, permanent enchants and stock counts. Run `maintenance` twice and relog. Verify repairs and replenishment with free bag space. Confirm existing gems, enchants and gear are unchanged. Check an ordinary alt too. The switch covers both. Glyphs remain disabled.
2. Repeat with a protected autonomous guild bot and an unrelated requester. Verify denial and unchanged inventory.
3. Check an eligible token with a missing prerequisite. After login, combat and maintenance it should remain intact. Supply the missing item and check for one exchange, including after another login. Inspect bags as well as equipped gear. A valid vendor cost can consume a base tier piece.
4. To roll back, restore the previous configuration before reverting images. Disable `Playerbots.AutoConvertTierTokens` to halt exchanges. Reverting code cannot undo completed inventory changes.

## Random-bot population and activity

Status: proposed; runtime qualification pending the configuration PR. Intended Wiki destination: AzerothCore-WotLK (population tuning).

Realm configuration is in `apps/wotlk/config/playerbots.conf` and is reconciled against [the fork configuration at 711b02eceaee](https://github.com/RovxBot/mod-playerbots/blob/711b02eceaee6d838755543ffae61b1c8daa0ae3/conf/playerbots.conf.dist). Keep the compare revision current on future image changes; preserve realm overrides.

- Random bots remain online independently of real-player sessions. Use count mode 2 for a 2,000–3,800 daily population target (05:00 trough, 20:00 peak, Australia/Adelaide); re-evaluate every five minutes. Counts are targets, not exact session counts: login/trim work is batched and unsafe/protected bots are skipped.
- Rotate approximately 50% background activity each minute, subject to SmartScale. Do not force entire maps or zones active when a real player arrives. Force activity within 300 yards, preserve friend/guild and player-group behaviour, and keep the existing SmartScale thresholds. Background movement may still be approximated by the module.
- The progression cap is 70. Both factions use eight explicit brackets through level 70, preserving the previous effective clamped percentages (14, 13, 13, 12, 12, 12, 12, 12). Random teleports allow maps 0, 1 and 530 only, with Dalaran banker weight zero. These are random-teleport filters, not a general movement or map-access prohibition.
- Leave player-level synchronisation, concentration in player zones and dynamic bracket distribution disabled. Leave quest-giver teleports disabled pending a focused test: the current quest-giver index filters quest eligibility/faction/maps but does not enforce every configured zone bracket. Preserve RPG, travel and guild bank settings.
- When the realm progresses, update the cap, both faction bracket tables and permitted teleport destinations deliberately. No bot-account deletion/reset, image rebuild, SQL migration, or storage changes are needed for this tuning.

### Qualification and rollback

Before merging, capture a read-only baseline during an empty realm and after a human login. Repeat after Flux has deployed the reviewed commit and after the population stabilizes; include the daily peak. Each query uses persisted character locations, which can lag live movement. Account type 1 identifies random-bot accounts (including any character a human happens to control on such an account).

```sh
date -Is
kubectl -n wotlk exec wotlk-mariadb-0 -c mysql -- \
  sh -ec 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --no-defaults --protocol=socket --socket=/tmp/verify.sock -uroot --batch --raw -e "$1"' sh \
  'SELECT c.map, c.zone, COUNT(*) AS online_bots
     FROM acore_characters.characters c
     JOIN acore_playerbots.playerbots_account_type p
       ON p.account_id=c.account AND p.account_type=1
     WHERE c.online=1 GROUP BY c.map,c.zone ORDER BY online_bots DESC;
   SELECT c.level, COUNT(*) AS online_bots
     FROM acore_characters.characters c
     JOIN acore_playerbots.playerbots_account_type p
       ON p.account_id=c.account AND p.account_type=1
     WHERE c.online=1 GROUP BY c.level ORDER BY c.level;'
kubectl top pod -n wotlk
kubectl -n wotlk exec deployment/wotlk-worldserver -c worldserver -- \
  tail -n 80 /azerothcore/env/dist/logs/WorldUpdate.log
```

After owner approval and merge, Flux's `apps-wotlk` Kustomization renders a new hashed ConfigMap and rolls the worldserver to reload configuration. Verify the observed Git revision, rollout health and the rendered non-secret population keys (do not dump the entire generated file):

```sh
flux get kustomization apps-wotlk -n flux-system
kubectl -n wotlk rollout status deployment/wotlk-worldserver --timeout=20m
kubectl -n wotlk exec deployment/wotlk-worldserver -c worldserver -- \
  grep -E '^Playerbots\.(MinRandomBots|MaxRandomBots|RandomBotCountMode|RandomBotCountMinTime|RandomBotCountMaxTime|RandomBotCountChangeMinInterval|BotActiveAlone[^ ]*|RandomBotMaps|RandomBotMaxLevel|DisabledWithoutRealPlayer|RandomBotConcentrateInPlayerZone)[[:space:]]*=' \
  /azerothcore/env/dist/etc/modules/playerbots.conf
```

Acceptance: bots are online and distributed across eligible zones before login; logging in/travelling does not cause a sudden realm-wide activity spike or a burst of random teleports; population follows the local-time target with safe lag; no random teleport destinations are in Northrend; world-update latency, restarts and CPU/memory remain acceptable against the baseline (including the 20:00 peak). Have the owner test movement, questing and grouping in-game. A saved location on map 571 alone is not proof of a new random teleport.

If latency/lag or behaviour regresses, revert the population tuning PR via a reviewed Git revert and allow Flux to reconcile the previous ConfigMap; verify the rollout and repeat the same observations. A configuration revert does not rewind bot actions or levels already persisted. Do not manually edit generated ConfigMaps, force-reset bot accounts, or restore the database for routine tuning.

## Licensing and upstreams

This repo is MIT licensed (see `LICENSE`) and is free to use. Upstream components have their own licenses and must be respected:

- AzerothCore: https://github.com/azerothcore/azerothcore-wotlk
- Playerbots: https://github.com/mod-playerbots/mod-playerbots

When using prebuilt images or module content, ensure you comply with all upstream licenses and terms.
