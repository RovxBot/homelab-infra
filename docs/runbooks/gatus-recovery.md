# Gatus incident recovery

**Wiki destination** [Monitoring and Alerts](https://github.com/RovxBot/homelab-infra/wiki/Monitoring-and-Alerts)

**Tracking** [#2830](https://github.com/RovxBot/homelab-infra/issues/2830), [#2347](https://github.com/RovxBot/homelab-infra/issues/2347) and [#2147](https://github.com/RovxBot/homelab-infra/issues/2147) under [#2828](https://github.com/RovxBot/homelab-infra/issues/2828)

**Status** Implemented in the retirement PR. Production pruning and independent acceptance are pending.

Native Gatus checks own service detection and GitHub problem and recovery notifications.
The GitHub provider creates an issue after three consecutive failures and resolves an
eligible issue after two consecutive successes by default. Cluster health checks
`health.json` every minute and requires 20 consecutive successful samples. The alert
fields are set on the endpoint, outside `provider-override`. The shared
`gatus-github-token` Secret, SQLite store, endpoint definitions and issue labeling
workflow continue to support this lifecycle. External Upptime provides outage
detection independently of the cluster. Native Zabbix problem handling,
acknowledgement and escalation qualification is tracked in [#2134](https://github.com/RovxBot/homelab-infra/issues/2134).

## Memos and BirdNET-Go origin health

[Tracking issue #2147](https://github.com/RovxBot/homelab-infra/issues/2147).
The Gatus definitions are implemented in Git and await rollout qualification.
Memos checks the database-aware `/healthz` response for HTTP 200 and the
`Service ready.` body. BirdNET-Go checks HTTP 200 and JSON status `healthy`
on `/health` at the web origin on port 8080. The Home Assistant dashboard on
port 8090 is a separate path. These probes collect status without opening
GitHub issues. The existing external Upptime checks remain independent.

After an approved merge, verify the observability and BirdNET-Go Flux owners
applied the reviewed revision. Require three consecutive fresh successful
samples for both internal Gatus endpoints and confirm the existing Invoice
Ninja and Gitea samples continue. Confirm the scoped Gatus identity reaches
the BirdNET-Go web origin while its access to port 8090 and unrelated sources'
access to port 8080 remain denied. Use approved existing clients and policy
verdicts for the negative checks. Verify the Cloudflare user route and Home
Assistant dashboard still work. If either probe or an existing path regresses,
revert the reviewed GitOps change and verify the previous samples and access.

## Issue sync retirement

On 30 December 2026 at 09:05 UTC the issue-sync CronJob was suspended. Its last
scheduled run was 28 December at 05:50 UTC. The job read existing Gatus and Pod
Report results, added allowlisted Kubernetes and Flux context to some existing
issues and could close matching issues from retained Gatus samples. It ran no
independent availability probes and created no alerts. [#2835](https://github.com/RovxBot/homelab-infra/issues/2835)
was opened by native Gatus during the suspension.

The retired fallback added a minimum 19-minute span, sample-gap and age limits,
and a separate fresh six-category collector check before closing cluster-health
issues. Native Gatus counts consecutive samples that meet its endpoint
conditions. For an older issue that remains open after the alert state has
changed, review the original endpoint's fresh history and collector evidence.
Record any separately approved disposition on the original issue. Preserve
historical diagnostic blocks and treat missing or stale evidence as unknown.

Gatus logs confirm failures for all three active endpoints on 30 December. The
backup probe failed at 09:02 UTC and cluster health and registration failed at
09:04 UTC.

| Incident | 30 December 2026 disposition |
| --- | --- |
| [#2528](https://github.com/RovxBot/homelab-infra/issues/2528) | Registration remains deliberately offline under [#2137](https://github.com/RovxBot/homelab-infra/issues/2137). The live Deployment still desired zero replicas. Keep open pending approved reactivation and actual HTTP recovery. |
| [#2835](https://github.com/RovxBot/homelab-infra/issues/2835) | The active backup freshness check still fails. Its original alert reported HTTP 503. The CronJob schedule setting alone cannot establish backup recovery. Keep open pending a verified capture and fresh `/backupz` HTTP 200. |
| [#2619](https://github.com/RovxBot/homelab-infra/issues/2619) | The active cluster-health endpoint still fails. The issue body records an earlier diagnostic snapshot. Keep open pending fresh, sustained recovery evidence for the original endpoint. |
| [#2630](https://github.com/RovxBot/homelab-infra/issues/2630) | Historical alert for the retired policy-reporting endpoint. Preserve its record and assess controller health and assurance via their independent signals. |

## Acceptance after approved rollout

1. Verify that the infrastructure Flux Kustomization applied the reviewed revision
   and pruned the CronJob, script ConfigMap, ServiceAccount and namespaced Roles
   and RoleBindings. Verify that Jobs and Pods owned by the retired CronJob are
   gone. If a resource-level Flux hold blocks pruning, handle that exact resource
   under operator approval while keeping the old schedule suspended.
2. Confirm Gatus is Ready, its endpoint samples are fresh and its GitHub alert
   path remains functional. Confirm the independent Upptime check is receiving
   results from outside the cluster. Use ordinary failure and recovery evidence
   or an isolated fixture for alert lifecycle validation.
3. A rollback requires a reviewed GitOps revert. Keep the CronJob explicitly
   suspended in any restored manifest pending approval to execute it. Historical
   GitHub issue text and alert state are independent of the manifest rollback.

## Application availability coverage

[Issue #2147](https://github.com/RovxBot/homelab-infra/issues/2147) tracks
Homepage directory completeness and availability. After a Homepage change,
confirm Flux applied the reviewed revision and open each new link from the
authenticated dashboard. Memos, Invoice Ninja and Gitea use their existing
application URLs. Access Music Assistant through the existing Home Assistant
integration and use the [playback checks](music-assistant.md) for that path.

Gatus already probes Invoice Ninja and Gitea origins. Memos and BirdNET-Go
need application-level monitoring qualification. Zabbix Kubernetes discovery
for either deployment only establishes Kubernetes workload state. A Cloudflare
Access redirect establishes gate reachability. For each protected application,
record an origin check and the expected response from its client path before
counting it as covered. Compare public paths against the independent
[Upptime configuration](https://github.com/RovxBot/homelab-uptime/blob/main/.upptimerc.yml)
and its latest successful samples. Keep private origins inside the network.

## Offline regression validation

Run the focused native configuration and private DNS fixture tests.

```sh
python3 -m unittest discover -s scripts/tests -p 'test_gatus*.py'
```

### Historical native recovery qualification

The original Gatus v5.34.0 fixture exercises the configuration parser,
GitHub provider, watchdog and SQLite storage. The upstream watchdog resets
consecutive successes on failure. Updating an alert configuration can change
its checksum, so an existing GitHub issue may outlive the triggered state.

With Helm, Go and PyYAML installed, run from the repository root:

```sh
task_dir=$(mktemp -d)
export TASK_GATUS_DIR="$task_dir"
python3 - <<'PY'
import os
from pathlib import Path
import yaml
values = yaml.safe_load(Path('infra/observability/gatus-helmrelease.yaml').read_text())['spec']['values']
Path(os.environ['TASK_GATUS_DIR'], 'values.yaml').write_text(yaml.safe_dump(values))
PY
helm template gatus gatus --repo https://twin.github.io/helm-charts \
  --version 1.5.0 --namespace monitoring -f "$task_dir/values.yaml" > "$task_dir/rendered.yaml"
python3 - <<'PY'
import os
from pathlib import Path
import yaml
root = Path(os.environ['TASK_GATUS_DIR'])
for document in yaml.safe_load_all((root / 'rendered.yaml').read_text()):
    if document and document['kind'] == 'ConfigMap' and 'config.yaml' in document.get('data', {}):
        (root / 'config.yaml').write_text(document['data']['config.yaml'])
PY
git clone --depth 1 --branch v5.34.0 https://github.com/TwiN/gatus.git "$task_dir/gatus"
test "$(git -C "$task_dir/gatus" rev-parse HEAD)" = 1c532971cbac4bc243c6a82fd641ab58b1199993
cp scripts/tests/fixtures/gatus_recovery_test.go "$task_dir/gatus/homelab_recovery_test.go"
(cd "$task_dir/gatus" && HOMELAB_GATUS_CONFIG="$task_dir/config.yaml" \
  go test -run '^TestHomelabRecovery$' -v .)
```

The fixture verifies creation at failure three, no resolution through success
19 (including two and ten), failure resetting recovery, resolution at success
20, unchanged effective thresholds for every other endpoint, and sufficient
SQLite history across a restart.
