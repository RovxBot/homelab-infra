#!/bin/sh
# Native external check. Fixed API paths, no arguments or credential output.
set +x
export LC_ALL=C
exec 2>/dev/null
fail() { printf '%s\n' 'Kubernetes usage snapshot unavailable'; exit 1; }
[ "$#" -eq 0 ] || fail
umask 077
work=$(mktemp -d /var/run/zabbix-api-request/usage.XXXXXXXXXX) || fail
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM
token=$(cat /var/run/zabbix-api/token) || fail
case "$token" in ''|*[!A-Za-z0-9_.-]*) fail ;; esac
printf 'header = Authorization: Bearer %s\n' "$token" >"$work/auth" || fail
unset token
# Bound each response and total scratch space (the mounted tmpfs is 16Mi).
ulimit -f 8192 || fail
started=$(date +%s) || fail
fetch() {
    /usr/bin/wget --config="$work/auth" --no-netrc --no-proxy --no-hsts \
        --no-cookies --no-cache --tries=1 --timeout=2 --max-redirect=0 \
        --ca-certificate=/var/run/zabbix-api/ca.crt --quiet \
        --output-document="$work/$1" "https://kubernetes.default.svc/$2" || fail
}
# Reject pagination in native preprocessing, rather than silently undercount.
# Metrics API does not implement limit; inventory endpoints are capped at 500.
fetch nodes 'api/v1/nodes?limit=500'
fetch pods 'api/v1/pods?limit=500'
fetch replicasets 'apis/apps/v1/replicasets?limit=500'
fetch jobs 'apis/batch/v1/jobs?limit=500'
fetch nodeMetrics 'apis/metrics.k8s.io/v1beta1/nodes'
fetch podMetrics 'apis/metrics.k8s.io/v1beta1/pods'
finished=$(date +%s) || fail
[ "$((finished - started))" -le 20 ] || fail
# No partial result reaches Zabbix. Raw object specs are never stored in history.
printf '{"started":%s,"finished":%s' "$started" "$finished"
for part in nodes pods replicasets jobs nodeMetrics podMetrics; do
    printf ',"%s":' "$part"
    cat "$work/$part" || exit 1
done
printf '}\n'
