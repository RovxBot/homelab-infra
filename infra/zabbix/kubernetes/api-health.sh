#!/bin/sh
# ExternalScripts filenames are the existing item keys; accept no arguments.
# Keep the JWT in memory only. Never enable shell tracing here.
set +x
export LC_ALL=C
exec 2>/dev/null
fail() { printf '%s\n' 'Kubernetes API transport or credential file unavailable'; exit 1; }
[ "$#" -eq 0 ] || fail
case "${0##*/}" in
    kube.get.livez) endpoint=livez ;;
    kube.get.readyz) endpoint=readyz ;;
    kube.metrics.snapshot) endpoint=metrics ;;
    *) fail ;;
esac
token=$(cat /var/run/zabbix-api/token) || fail
# Reject empty/multiline/config injection before feeding Wget's config parser.
case "$token" in ''|*[!A-Za-z0-9_.-]*) fail ;; esac
umask 077
request_dir=$(mktemp -d /var/run/zabbix-api-request/request.XXXXXXXXXX) || fail
trap 'rm -rf "$request_dir"' EXIT
trap 'exit 1' HUP INT TERM
config="$request_dir/wget.conf"
printf 'header = Authorization: Bearer %s\n' "$token" >"$config" || fail
unset token
# Wget is already present in the pinned server image. A new process opens the
# projected symlink each poll; neither an open fd nor a copied token is cached.
# --config replaces wgetrc; fixed CLI options override config and environment.
wget_once() {
    /usr/bin/wget --no-netrc --no-proxy --no-hsts \
        --no-cookies --no-cache --tries=1 --timeout=3 --max-redirect=0 "$@"
}
if [ "$endpoint" = metrics ]; then
    inventory_config="$request_dir/wget-inventory.conf"
    : >"$inventory_config" || fail
    fetch_metrics() (
        ulimit -f 512 || exit 1
        wget_once --config="$config" --ca-certificate=/var/run/zabbix-api/ca.crt \
            --output-document="$request_dir/$1" \
            "https://kubernetes.default.svc/apis/metrics.k8s.io/v1beta1/$1"
    )
    fetch_inventory() (
        # The pinned server's /bin/sh uses 512-byte blocks. Cap retained inventory at 1 MiB.
        ulimit -f 2048 || exit 1
        # Only selected inventory is passed to Zabbix. The marker preserves
        # Wget's status across the POSIX pipeline. Never send the API token here.
        {
            wget_once --config="$inventory_config" \
                --ca-certificate=/var/lib/zabbix/ssl/ssl_ca/metrics.crt \
                --output-document=- \
                'https://zabbix-kube-state-metrics.zabbix.svc:8080/metrics?resources=nodes,namespaces,pods,replicasets,jobs' \
                && printf '\n--inventory-complete--\n'
        } | awk '
            /^kube_(node_(info|created|status_allocatable)|namespace_created|pod_(info|created|status_phase|owner|((init_)?container_(status_running|state_started)))|replicaset_owner|job_owner)[{]/ { print }
            /^--inventory-complete--$/ { complete=1 }
            END { if (!complete) exit 1 }
        ' >"$request_dir/inventory"
    )
    fetch_metrics nodes & node_pid=$!
    fetch_metrics pods & pod_pid=$!
    fetch_inventory & inventory_pid=$!
    wait "$node_pid" || printf 'null' >"$request_dir/nodes"
    wait "$pod_pid" || printf 'null' >"$request_dir/pods"
    wait "$inventory_pid" || fail
    printf '%s\n' '--nodes--'
    cat "$request_dir/nodes"
    printf '\n%s\n' '--pods--'
    cat "$request_dir/pods"
    printf '\n%s\n' '--inventory--'
    cat "$request_dir/inventory"
    exit
fi
{
    wget_once --config="$config" \
        --ca-certificate=/var/run/zabbix-api/ca.crt --server-response \
        --output-document=/dev/null "https://kubernetes.default.svc/$endpoint" 2>&1
    printf 'WGET_EXIT=%s\n' "$?"
} | awk '
    /^  HTTP\/[0-9.]+ [0-9][0-9][0-9] / { code=$2 }
    /^WGET_EXIT=/ { split($0, result, "="); rc=result[2] }
    END {
        # Wget uses 6 for auth failure, 8 for HTTP errors/redirect limit.
        # Transport/TLS/read failures must not turn an earlier 200 into health.
        if (code ~ /^[0-9][0-9][0-9]$/ && (rc==0 || rc==6 || rc==8))
            print "HTTP/1.1 " code
        else
            print "Kubernetes API transport or credential file unavailable"
    }'
