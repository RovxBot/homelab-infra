# Koito and Last.fm history

The Last.fm polling bridge is retired. Send new plays directly to Koito
from compatible players; existing Koito history is unchanged.

Koito is available at `https://koito.cooked.beer`, using its local `rovbot`
account. Native Entra OAuth/OIDC and trusted authentication headers are not
supported by Koito v0.3.2. Cloudflare Access with Entra is a possible future
website gate; it does not sign in to Koito's administration account. The
chosen initial setup uses Koito's own login and `KOITO_LOGIN_GATE=true`.

## Deployment and persistence

- Flux: `apps-koito`, source `apps/koito`, depends on `infrastructure`.
- Koito: pinned v0.3.2 image, one replica, Recreate updates, UID/GID 1000.
  The memory limit is 2 GiB, with `GOMEMLIMIT=768MiB` and
  `VIPS_CONCURRENCY=2` to leave headroom for native image processing.
- `koito-data`: 20 GiB Longhorn volume mounted at `/etc/koito`; includes the
  SQLite database, import files, uploaded artwork and image cache.
- `koito-lastfm-bridge-data`: retained solely for rollback. Koito does not mount it.

Both claims remain in GitOps. Verify their backup coverage after provisioning, using the existing
[volume backup runbook](longhorn-volume-backups.md). Before a version upgrade
or large import, take and verify a backup of `koito-data`; single-instance
SQLite does not support scaling this deployment to multiple writers.

## Initial rollout

Merge the reviewed GitOps change, then check:

```bash
kubectl -n flux-system get kustomization apps-koito
kubectl -n koito rollout status deployment/koito --timeout=10m
kubectl -n koito get pvc
```

The tunnel route is declared in `infra/cloudflared/config.yaml`. If DNS does
not already cover this hostname, create a **proxied CNAME** for
`koito.cooked.beer` pointing to
`19dd24d6-5e63-4ba3-a23c-fbebc7312e3f.cfargotunnel.com`. Do not add a NodePort
or a WAN port-forward. Confirm the HTTPS URL loads and that statistics require
login. Gatus and Homepage check `/apis/web/v1/health` internally.

The initial password is random and SOPS-encrypted. Retrieve it privately from
the Secret, store it in the password manager, and sign in as `rovbot`:

```bash
kubectl -n koito get secret koito \
  -o jsonpath='{.data.KOITO_DEFAULT_PASSWORD}' | base64 --decode
```

Koito's Settings > Account lets you change the password. The environment
variable only initializes an empty database; changing it later does not reset
the account password. `KOITO_LOG_LEVEL=warn` intentionally suppresses an
upstream INFO log that prints the bootstrap password on first startup. Do
not enable INFO/DEBUG during the initial creation of the account.

## Record new plays directly in Koito

For a player that supports a custom ListenBrainz server, create a separate
token in Koito Settings > API Keys. Use
`https://koito.cooked.beer/apis/listenbrainz/1` and the Koito token.
Verify one play appears exactly once in Koito before switching other players.
Keep existing Last.fm clients if still wanted; their submissions no longer
flow into Koito automatically.

## Import all history

The historical exporter requires an API key owned by a Last.fm Pro account.
For a backfill, the exporter reads every page of
`user.getRecentTracks`, fixes the end timestamp, excludes now-playing entries,
retries temporary failures, and verifies the completed count against Last.fm.
Only a complete export is published. It never writes scrobbles to Last.fm.

```bash
export LASTFM_API_KEY="$(kubectl -n koito get secret koito \
  -o jsonpath='{.data.LASTFM_API_KEY}' | base64 --decode)"
python3 scripts/koito-export-lastfm.py \
  --user rovbot --output /tmp/rovbot-recenttracks.json
unset LASTFM_API_KEY
```

Keep the export outside Git; it is personal listening history. Split it into
500-scrobble native import files before copying it to the cluster:

```bash
python3 scripts/koito-prepare-lastfm-import.py \
  /tmp/rovbot-recenttracks.json /tmp/koito-import-batches
```

The helper validates every record, preserves the source order and fields,
and produces a manifest with record counts and SHA-256 hashes. Each completed
batch moves to `import_complete/`, so a restart only replays the unfinished
batch. A single large file must replay from its beginning after a restart.

Select the current Koito Pod, copy to a staging directory outside `import/`,
then move only the batch files into place and restart:

```bash
KOITO_POD="$(kubectl -n koito get pod -l app=koito \
  -o jsonpath='{.items[0].metadata.name}')"
kubectl -n koito cp /tmp/koito-import-batches \
  "$KOITO_POD:/etc/koito/import-staging"
kubectl -n koito exec "$KOITO_POD" -- sh -ec \
  'for file in /etc/koito/import-staging/*recenttracks*.json; do mv "$file" /etc/koito/import/; done'
kubectl -n koito rollout restart deployment/koito
kubectl -n koito rollout status deployment/koito --timeout=10m
```

Health readiness indicates the server is available, not that the background
import is complete. Check that every batch listed in the manifest moves into
`/etc/koito/import_complete/`, then compare Koito's uncached all-time listen
count and earliest listen against Last.fm. Counts may differ
where Last.fm supplied malformed data or duplicate track/timestamp entries.
Check recent warning/error logs if the file stays in `import/`.

Koito v0.3.2 caches its statistics responses for 30 minutes. During verification,
use a unique query parameter such as `check=<unix-time>` on the authenticated
`/apis/web/v1/stats?period=all_time` request to avoid reading an earlier count.
Compare actual exported timestamps as well as totals; a healthy Pod does not
prove that the full history has been imported.

For a full reconciliation, download a fresh Last.fm export and use Koito's
Settings export (or authenticated `/apis/web/v1/export`):

```bash
python3 scripts/koito-audit-lastfm.py \
  /tmp/rovbot-recenttracks.json /tmp/koito_export.json \
  --report /tmp/koito-history-audit.json
```

The audit matches timestamps plus recording IDs or title/artist aliases, with
one-to-one matching when several plays share a timestamp. It separately reports
missing source records, additional Koito activity, and same-timestamp entries
that Koito collapses because they share a recording ID. The report contains
personal listening metadata, so keep it outside Git. The command exits nonzero
when source records remain missing.

Koito v0.3.2's JSON export can omit tracks when multiple listens share the
timestamp at a 1,000-record page boundary. If the export count is below the
uncached statistics count, check each reported missing timestamp through the
authenticated `/apis/web/v1/listens?from=<unix>&to=<unix>&limit=500&check=<unique>`
endpoint before importing it again. Preserve the complete API responses as:

```json
[{"unix": 1705452820, "data": {"items": [], "total_record_count": 0,
  "has_next_page": false, "current_page": 1}}]
```

The `data` object must be the actual response, including every returned item.
Pass this private file as `--listen-checks /tmp/koito-listen-checks.json` to the
audit command. It replaces the checked timestamps with direct API evidence,
rejects incomplete pages, and reports verified export omissions separately.
The audit also recognizes featured artist credits split into their separate
contributors by Koito, requiring every named contributor to be present.

### Recover an interrupted large import

The original 47,003-scrobble import exceeded a 1 GiB container memory limit and
restarted repeatedly. Inspect `lastState.terminated.reason` and restart counts
when progress stops. Increasing the memory limit alone does not create an
import checkpoint.

Take a verified Koito JSON export first. Preserve the original Last.fm file
outside `import/` (for example under `/etc/koito/import_archive/`) before
replacing it with batches. Keep the existing database and artwork cache.

For a bulk recovery, temporarily pause network enrichment through GitOps:
set `KOITO_DISABLE_MUSICBRAINZ`, `KOITO_DISABLE_DEEZER` and
`KOITO_DISABLE_COVER_ART_ARCHIVE` to `true`, and temporarily replace the
`KOITO_LASTFM_API_KEY` environment reference with `value: ""`. This leaves
the encrypted Last.fm credentials intact. Existing
artwork stays on the volume. After **every batch** completes, restore all three
disable flags to `false` and restore `KOITO_LASTFM_API_KEY` from the Secret.
The rollout starts metadata and missing-artwork backfills with the normal
sources available again.

Temporarily disabling MusicBrainz skips automatic aliases for newly imported
artists; existing aliases and supplied MusicBrainz IDs are retained. Last.fm
does not supply track duration, so hours listened may initially be incomplete;
Koito's MusicBrainz backfill and future listens can fill durations where available.

For a missed interval and an eligible Last.fm API key, re-run the exporter with
`--after-unix <timestamp-before-the-gap>` and a new `recenttracks` filename
to import a missed interval. Include a small overlap and verify the resulting
counts and timestamps.

## Artwork

Deezer, Cover Art Archive and MusicBrainz are enabled. The Last.fm API key
adds Last.fm artwork as another source. `KOITO_FETCH_IMAGES_DURING_IMPORT=true`
downloads artwork during imports, and Koito also attempts to fill missing
artist and album images at startup. The image cache, including source-size
WebP artwork and generated display sizes, persists under
`/etc/koito/image_cache` on the data PVC.

Availability depends on provider coverage. Last.fm frequently returns a
placeholder for artist photos; Deezer supplies many of these instead. Use
Koito's image upload feature for missing or incorrect artist/album images.
Check several artists and albums after import, and confirm their artwork
still loads after a restart. Monitor volume usage and expand the Longhorn PVC
if the cache approaches its capacity.

## Rollback

Do not delete either PVC as part of the bridge removal. Restoring the bridge
would also require a Last.fm API key with recent-track read access.
To withdraw web access, remove the
Koito tunnel route and its DNS record, and remove the Homepage/Gatus entries.
Keep the application manifests and PVCs while investigating so Flux pruning
does not delete the data claims. Restore the verified data backup before
downgrading across a database or image-cache migration.

## References

- [Koito configuration](https://koito.io/reference/configuration/)
- [Koito history import format](https://koito.io/guides/importing/)
- [Last.fm user.getRecentTracks](https://www.last.fm/api/show/user.getRecentTracks)
