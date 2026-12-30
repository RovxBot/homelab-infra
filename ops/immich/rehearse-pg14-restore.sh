#!/usr/bin/env bash
(
set -euo pipefail
umask 077

dump=${1:?Pass the path to the pre-repair Immich dump}
dump_sha=b3a1e2bb6eefd689f5afbc91e1cab19449cade4b7314646ea299ee98d451fda4
source_sha=aaa12398567e679a7ab216e54df5d56171f69d2fb6a03842ee4e7fe92be7ec67
repaired_sha=dcf04446c95bd963b3d6492d003de3cf83dd1e5533fc3a965c1c536ed0f2bafa
approved_repair=a746050dac97013e35a7fd576c513bb29e279c67:ops/immich/repair-migration-history.sql
image=ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0@sha256:bcf63357191b76a916ae5eb93464d65c07511da41e3bf7a8416db519b40b1c23
k=(kubectl --context entra@homelab)
pod=pg14-restore

printf '%s  %s\n' "$dump_sha" "$dump" | sha256sum --check --strict
git cat-file -e "$approved_repair"
node=$("${k[@]}" -n immich get pods -o json | jq -er --arg image "$image" '
  [.items[]
    | select(.metadata.deletionTimestamp == null)
    | select(any(.spec.containers[]; .name == "postgres" and .image == $image))
    | select(any(.status.containerStatuses[]?; .name == "postgres" and .ready))
    | .spec.nodeName]
  | unique | if length == 1 then .[0] else error("Expected one node with the Ready pinned Immich PostgreSQL image") end
')

ns=''
cleanup() {
  local status=$?
  if [[ "$ns" == immich-pg14-restore-* ]]; then
    if "${k[@]}" -n "$ns" delete pod "$pod" --ignore-not-found --wait=true --timeout=120s &&
       "${k[@]}" delete namespace "$ns" --ignore-not-found --wait=true --timeout=120s; then
      printf 'Removed restore pod and namespace %s\n' "$ns"
    else
      printf 'Cleanup incomplete for %s. Delete the restore pod before deleting its namespace.\n' "$ns" >&2
      status=1
    fi
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

ns=$("${k[@]}" create -f - -o jsonpath='{.metadata.name}' <<'YAML'
apiVersion: v1
kind: Namespace
metadata:
  generateName: immich-pg14-restore-
  labels:
    homelab.cooked.beer/owner: sam
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/audit-version: latest
    pod-security.kubernetes.io/warn: restricted
    pod-security.kubernetes.io/warn-version: latest
YAML
)
[[ "$ns" == immich-pg14-restore-* ]]
printf 'Isolated restore namespace %s on node %s\n' "$ns" "$node"

"${k[@]}" -n "$ns" create -f - <<'YAML'
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata:
  name: deny-all
spec:
  endpointSelector: {}
  ingressDeny:
    - fromEntities: [all]
  egressDeny:
    - toEntities: [all]
YAML

"${k[@]}" -n "$ns" create -f - <<YAML
apiVersion: v1
kind: Pod
metadata:
  name: $pod
  labels:
    homelab.cooked.beer/owner: sam
spec:
  restartPolicy: Never
  activeDeadlineSeconds: 900
  automountServiceAccountToken: false
  enableServiceLinks: false
  affinity:
    nodeAffinity:
      requiredDuringSchedulingIgnoredDuringExecution:
        nodeSelectorTerms:
          - matchFields:
              - key: metadata.name
                operator: In
                values: ["$node"]
  securityContext:
    runAsNonRoot: true
    runAsUser: 999
    runAsGroup: 999
    fsGroup: 999
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: postgres
      image: $image
      imagePullPolicy: Never
      workingDir: /tmp
      securityContext:
        readOnlyRootFilesystem: true
        allowPrivilegeEscalation: false
        capabilities:
          drop: [ALL]
      env:
        - {name: PATH, value: "/usr/lib/postgresql/14/bin:/usr/local/bin:/usr/bin:/bin"}
        - {name: PGDATA, value: /tmp/pgdata}
        - {name: PGHOST, value: /tmp}
        - {name: PGUSER, value: postgres}
      command: ["/bin/bash", "-ec"]
      args:
        - |
          set -euo pipefail
          initdb --username=postgres --auth-local=trust --auth-host=reject \\
            --encoding=UTF8 --locale=C.UTF-8 --data-checksums
          exec postgres -c listen_addresses='' -c unix_socket_directories=/tmp \\
            -c unix_socket_permissions=0700 -c shared_preload_libraries=vchord.so,vectors.so \\
            -c max_parallel_maintenance_workers=0 -c log_min_error_statement=panic
      readinessProbe:
        exec:
          command: [pg_isready, -h, /tmp, -U, postgres, -d, postgres]
        periodSeconds: 2
      resources:
        requests: {cpu: 100m, memory: 256Mi, ephemeral-storage: 1Gi}
        limits: {cpu: "1", memory: 1Gi, ephemeral-storage: 2Gi}
      volumeMounts:
        - {name: scratch, mountPath: /tmp}
  volumes:
    - name: scratch
      emptyDir:
        sizeLimit: 1Gi
YAML

"${k[@]}" -n "$ns" wait --for=condition=Ready "pod/$pod" --timeout=120s
"${k[@]}" -n "$ns" wait --for=jsonpath='{.status.state}'=ready "ciliumendpoint/$pod" --timeout=90s
"${k[@]}" -n "$ns" get services -o json | jq -e '.items | length == 0' >/dev/null

db_exec() { "${k[@]}" -n "$ns" exec -i "$pod" -c postgres -- "$@"; }
db_psql() { db_exec psql -X -w -v ON_ERROR_STOP=1 -d immich "$@"; }
db_exec createdb --template=template0 immich
db_exec pg_restore --exit-on-error --single-transaction --dbname=immich < "$dump"
printf 'Logical restore completed\n'

fingerprint() {
  db_psql -qAt -c '
    SELECT count(*) || chr(124) ||
      encode(sha256(convert_to(jsonb_agg(jsonb_build_array(name, "timestamp")
        ORDER BY name COLLATE "C")::text, $$UTF8$$)), $$hex$$)
    FROM public.kysely_migrations;'
}

snapshot() {
  db_psql -qAt <<'SQL'
SELECT 'postgres', current_setting('server_version_num'), current_setting('data_checksums'),
       length(current_setting('listen_addresses'));
SELECT 'extension', extname, extversion FROM pg_extension
WHERE extname IN ('vchord', 'vector', 'vectors') ORDER BY extname;
SELECT 'index', i.relname, t.relname, am.amname, x.indisready, x.indisvalid, pg_get_indexdef(i.oid)
FROM pg_index x
JOIN pg_class i ON i.oid = x.indexrelid
JOIN pg_class t ON t.oid = x.indrelid
JOIN pg_am am ON am.oid = i.relam
WHERE i.relnamespace = 'public'::regnamespace AND i.relname IN ('clip_index', 'face_index')
ORDER BY i.relname;
SELECT 'asset', count(*) FROM public.asset
UNION ALL SELECT 'album', count(*) FROM public.album
UNION ALL SELECT 'person', count(*) FROM public.person
UNION ALL SELECT 'notification', count(*) FROM public.notification
UNION ALL SELECT 'smart_search', count(*) FROM public.smart_search
UNION ALL SELECT 'face_search', count(*) FROM public.face_search
ORDER BY 1;
SQL
}

require_line() { grep -Fx -- "$1" <<< "$2" >/dev/null; }
before=$(snapshot)
printf '%s\n' "$before"
require_line 'postgres|140019|on|0' "$before"
require_line 'extension|vchord|0.4.3' "$before"
require_line 'extension|vector|0.8.1' "$before"
require_line 'extension|vectors|0.2.0' "$before"
grep -q '^index|clip_index|smart_search|vchordrq|t|t|' <<< "$before"
grep -q '^index|face_index|face_search|vchordrq|t|t|' <<< "$before"
[[ $(fingerprint) == "104|$source_sha" ]]
printf 'Original history %s\n' "$source_sha"

preview=$(git show "$approved_repair" | db_psql -v history_sha256="$source_sha" 2>&1) || {
  printf '%s\n' "$preview" >&2
  exit 1
}
require_line 'ROLLBACK' "$preview"
grep -Fq "Repaired history SHA-256: $repaired_sha" <<< "$preview"
[[ $(fingerprint) == "104|$source_sha" ]]
printf 'Repair preview rolled back\n'

git show "$approved_repair" | db_psql -v history_sha256="$source_sha" -v commit_repair=true
[[ $(fingerprint) == "104|$repaired_sha" ]]
[[ $(snapshot) == "$before" ]]
printf 'Repaired history %s\nRepresentative counts and vector indexes match the restore baseline\n' "$repaired_sha"
)
