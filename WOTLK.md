# WotLK Server Stack

This repo contains my WotLK (AzerothCore + Playerbots) deployment and related tooling. It is designed for my homelab and may require adjustments for other environments.

## What is included

- Auth server, world server, and MariaDB statefulset
- Deterministic `db-import` init containers that apply schema/data updates before the servers start
- World/auth configuration templates
- A weekly worldserver restart CronJob
- Optional account management portal assets

Key manifests live under:

- `apps/wotlk/worldserver-deployment.yaml`
- `apps/wotlk/authserver-deployment.yaml`
- `apps/wotlk/mariadb-statefulset.yaml`
- `apps/wotlk/kustomization.yaml` (ConfigMap generator for worldserver config)
- `apps/wotlk/authserver-config.yaml`
- `apps/wotlk/restart-cronjob.yaml`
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
3. Commit + push to `main` so Flux applies the changes.

Important:
- `db-import` must be rebuilt and redeployed whenever `worldserver` or `authserver` images are rebuilt for an AzerothCore update, because it is the component that applies the database migrations before the servers start.
- Clustering is a deliberate cutover, not a replica-count change. Build a
  libsidecar-enabled image and follow `apps/wotlk/CLUSTERING.md`; clustered
  worldservers must only accept traffic from the ToCloud9 gateway.

### Progression event script compatibility

The image workflow checks the checked-out core for `PlayerMovementMgr.h`
before starting Docker compilation. If it is absent, it applies the narrowly
scoped `apps/wotlk/patches/mod-progression-system-player-teleport.patch`
to the Brewfest and Love is in the Air scripts, restoring the
`Player::TeleportTo(WorldLocation)` calls available on the older core.
Current progression SQL and event destinations remain unchanged.

If the patch no longer applies, the build-context step fails early rather than
starting an incompatible image build. When the core provides the movement
manager header, the module is built unmodified. Remove this temporary
compatibility patch once the selected core and module revisions provide the
same teleport API. A successful worldserver and db-import image build is
required before updating deployment tags.

## Scheduled worldserver restart

**Implemented in Git · Scheduled runtime acceptance pending** · [Tracking issue](https://github.com/RovxBot/homelab-infra/issues/2830) · [Intended Wiki page](https://github.com/RovxBot/homelab-infra/wiki/AzerothCore-WotLK)

The CronJob starts Wednesday at 04:30 Australia/Adelaide. It announces the
05:00 worldserver restart through the internal SOAP endpoint, then warns again
at 15, 5 and 1 minute before the restart. A late start uses the time remaining
until 05:00 and skips elapsed warnings. Reconcile activation outside Wednesday
04:30–04:45 local time to avoid starting a catch-up Job. The controller skips
starts more than 15 minutes late and forbids overlapping Jobs. The helper skips
the rollout if a warning fails or the 05:00 restart window has passed.

The helper uses the existing SOAP Secret and can patch only the worldserver
Deployment through the Kubernetes API. It sets a dedicated Pod-template
annotation to the Job name so repeat requests from that Job are idempotent.
Flux preserves this annotation through the `flux-client-side-apply` field
manager. The rollout sends SIGTERM to worldserver and gives the process 120
seconds to save characters, playerbots and world state before Kubernetes can
forcibly terminate it. Authserver and MySQL run independently.

Adding the grace period changes the worldserver Pod template. Plan the first
Flux reconciliation for an approved maintenance window because it rolls
worldserver once. The outgoing Pod on that initial reconciliation still has its
original 30-second grace period. Wait for the first ordinary scheduled run to
qualify the replacement Pod's 120-second setting.

For acceptance, confirm the warnings in a connected client and compare them
with the scheduled Job logs. Capture the departing worldserver's shutdown and
database-close logs and confirm that it exits before the grace period expires.
Verify a Ready replacement, player login, character and playerbot state, and
world progress. Compare MySQL and authserver Pod UIDs and restart counts to the
baseline. Job completion records API acceptance of the restart request. If
shutdown or game recovery fails, suspend future runs with a focused GitOps
change setting `suspend: true`. An accepted rollout continues independently.

The old client extract, mmap extract, database bootstrap, realm upsert and
auction cleanup CronJobs are retired. Game startup uses the existing assets
claim and deployment `db-import` init containers. Preserve the retained client
source volume and the manual tools image for asset recovery. Realm settings
remain in the production database. See the [MySQL B2 recovery runbook](https://github.com/RovxBot/homelab-infra/blob/main/docs/runbooks/wotlk-mysql-b2-restore.md)
for isolated restore procedures, including the pinned MySQL 8.0 recovery image.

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

## Autonomous managed-guild dungeon expeditions

Status: proposed; runtime qualification pending the image and configuration
rollouts. Intended Wiki destination: AzerothCore-WotLK (autonomous expeditions).

Build with the merged catalog provider and scheduler before merging this
activation. Run the WotLK image workflow with scope `worldserver`; it also
builds the database-import image. Review and merge its image-update PR first,
then confirm the deployed worldserver and successful database-import init
container use the newly built tags. The character migration
`2026_12_26_00_playerbot_autonomy_dungeon_route.sql` must have completed,
including the schema sentinel row. In an authorized read-only MySQL session,
check the following returns exactly one row and the constraint is enforced:

```sql
SELECT operation_id, profile_version, profile_id, map_id, realm_expansion, required_encounters
FROM acore_characters.playerbot_autonomy_dungeon_route
WHERE operation_id=0 AND profile_version=0 AND profile_id=0 AND map_id=0
  AND realm_expansion=0 AND required_encounters=0;
SELECT enforced FROM information_schema.table_constraints
WHERE table_schema='acore_characters' AND table_name='playerbot_autonomy_dungeon_route'
  AND constraint_name='chk_autonomy_dungeon_route';
```

Keep the existing database and storage settings unchanged. Do not deploy
this activation with old binaries.

The deployment now renders the existing Dungeon Clear ConfigMap entry to
the module's actual `mod_dungeon_clear.conf` filename before seeding defaults.
Catalog mode is enabled for verified bot-owned managed guilds only. Both
modules are capped at TBC (normal five-player dungeons), and normal access
and encounter evidence still apply. Each five-bot party portals to a shared
eligible innkeeper, waits for all arrivals, then travels together to the
normal entrance. One real operation at a time is intentional. Unsupported
split-wing maps and maps without sufficient evidence remain excluded.

- Assembly and travel: 600 seconds.
- Dungeon run: 3,600 seconds; no-progress limit: 600 seconds.
- After confirmed cleanup: general cooldown 300 seconds; per-map cooldown
  900 seconds. A timeout requests a safe stop and exit, not an unsafe
  teleport or release of unmatched ownership.
- Recruitment, the 20-member per-guild limit and unrelated module settings
  remain unchanged.

### Eight-guild recovery and expansion

Status: proposed; merge and build the guild ownership/recovery fix before
activating this configuration. The target is eight autonomous guilds total,
four per faction, excluding player-run guilds. Existing guilds are retained.
The opt-in `GuildDirector.ResumeTransientQuarantine=1` restores only previously
managed guilds with the legacy ambiguous `human_controlled_member` quarantine,
after full current ownership, enrollment and durable journal checks. The new
code treats temporary dedicated bot login/AI registration as unavailable,
not permanently human-controlled. Actual human control remains excluded.

Confirm readback of the four existing guilds as MANAGED before expecting
additional founding. A previously quarantined guild with insufficient proof
stays quarantined; investigate the reason, do not force a phase update. No
existing guild, character, or enrollment should be deleted or modified.
Eight 20-member guilds need 160 roster entries; the existing 512 limit
suffices. Refresh 12 per second (two passes per full guild, nominal 16 seconds
for eight) to maintain the existing 30-second freshness policy. Validate
actual refresh cadence under load; this is a budget estimate, not live proof.

Monitor `autonomy guild_resume` acknowledgements and verify durable records
with a read-only query:

```sql
SELECT faction, phase, COUNT(*) AS guilds
FROM acore_characters.playerbot_autonomy_guild
GROUP BY faction, phase ORDER BY faction, phase;
SELECT slot, guild_id, phase, reason
FROM acore_characters.playerbot_autonomy_guild
ORDER BY slot;
```

Expected eventual result: four MANAGED Alliance and four MANAGED Horde guilds.
Once the legacy recoveries are confirmed, turn off ResumeTransientQuarantine
in a reviewed config change. Lowering the target does not delete existing
guilds; use the existing operations kill switch to stop admissions if needed.

### Qualification and monitoring

After the reviewed activation merges and Flux reconciles, verify the
worldserver rollout and effective settings. Do not print secrets.

```sh
flux get kustomization apps-wotlk -n flux-system
kubectl -n wotlk rollout status deployment/wotlk-worldserver --timeout=20m
kubectl -n wotlk exec deployment/wotlk-worldserver -c worldserver -- \
  grep -E '^DungeonClear\.Autonomy\.(Enable|MaxExpansion)[[:space:]]*=' \
  /azerothcore/env/dist/etc/modules/mod_dungeon_clear.conf
kubectl -n wotlk exec deployment/wotlk-worldserver -c worldserver -- \
  grep -E '^PlayerbotAutonomy\.Operations\.(Enable|DryRun|AssembleGroups|TrustedDungeon|AutoEntry|AutoExit|InnRendezvous|CatalogDungeons|RealmMaxExpansion|AssemblySeconds|ProgressSeconds|RunSeconds|MapCooldownSeconds)[[:space:]]*=' \
  /azerothcore/env/dist/etc/modules/mod_playerbot_autonomy.conf
kubectl -n wotlk logs deployment/wotlk-worldserver -c worldserver --since=1h | \
  grep -E 'autonomy_dungeon_catalog|autonomy_expedition'
```

The module logger now emits INFO to a dedicated console appender while the
root and other logger thresholds remain unchanged. The Dungeon Clear
configuration retains its dungeon-specific log settings. Compare catalog,
map, guild, exact encounter mask, entry, exit, success and timeout outcomes
against the Dungeon Clear encounter logs. Observe real runs, rather than
assuming a catalog row guarantees completion. Also monitor world-update
latency, CPU, memory, and protected cleanup.

If admission or routing regresses, set
`PlayerbotAutonomy.Operations.KillSwitch = 1` through a reviewed configuration
PR. Keep AutoExit and the matching provider enabled until all operations
have reconciled. Confirm terminal cleanup and lease release before disabling
catalog mode or downgrading the binaries; keep the additive route table.
A restart with an unreconciled group may require protected manual review.

## Managed guild practice duels

Merge this activation only after the rebuilt worldserver image includes
both the native bot-duel capability and the managed guild duel director.
Do not deploy the new configuration against an older image. No additional
SQL migrations are required. Existing dungeon and guild configuration is
unchanged by this activation.

Practice allows up to eight concurrent pairs, at most four per faction,
and eight individually reserved holding positions per faction (including
active and returning attendees). Two attendees per guild leave room for
expeditions. Eligible guild bots travel to their capital gate, wait for a
same-faction partner, travel to a reserved ring, duel for at most 180
seconds, return to their holding positions and recover. Travel, waiting
and recovery have bounded deadlines; a ten-minute member cooldown
follows completion. Gate terrain and reachability must be validated in
game. No forced summon or reward is added.

After the matching image and configuration reconcile, check the effective
module settings and cumulative activity summaries:

```sh
kubectl -n wotlk rollout status deployment/wotlk-worldserver --timeout=20m
kubectl -n wotlk exec deployment/wotlk-worldserver -c worldserver -- \
  grep '^PlayerbotAutonomy.Duels\.' /azerothcore/env/dist/etc/modules/mod_playerbot_autonomy.conf
kubectl -n wotlk logs deployment/wotlk-worldserver -c worldserver --since=1h | \
  grep -E 'autonomy_duel|profession_economy|autonomy_dungeon_scheduler|autonomy_dungeon_roster|autonomy_expedition'
```

Confirm arrivals, separated rings, native duel completion, timeout,
return and healing. Check invalid_points and travel_timeouts rather than
assuming a reservation means visible activity. Human-owned guilds remain
excluded. Dungeon scheduler and per-guild roster logs expose role gaps,
rejections, eligible plans and proposals. Profession summaries appear in
the module console and a dedicated Profession.log without raising the
general Playerbots log level. In addition to economic activity, monitor
trainer_searches, trainer_no_destination, remote_rank_trips, rank_upgrades
and trainer_timeouts. Verify actual profession progression to the allowed
cap rather than treating an attempted training trip as success.
If duels regress, set only `PlayerbotAutonomy.Duels.Enable = 0` in a
reviewed configuration change; keep existing dungeon recovery enabled.

## Licensing and upstreams

This repo is MIT licensed (see `LICENSE`) and is free to use. Upstream components have their own licenses and must be respected:

- AzerothCore: https://github.com/azerothcore/azerothcore-wotlk
- Playerbots: https://github.com/mod-playerbots/mod-playerbots

When using prebuilt images or module content, ensure you comply with all upstream licenses and terms.
