#!/usr/bin/env bash
# Run from Arch after the reviewed merge and operator approval. See the VLAN60 runbook.
set -Eeuo pipefail
umask 077
revision="${1:?usage: restore-flux.sh MERGE_SHA plan|flux|cronjobs|verify [namespace/cronjob ...]}"
mode="${2:?supply plan, flux, cronjobs or verify}"
shift 2
[[ "$revision" =~ ^[a-f0-9]{40}$ ]]
expected="main@sha1:$revision"
inventory="${VLAN60_INVENTORY:-$(<"$HOME/.talos-upgrade-path")}"
hold=kustomize.toolkit.fluxcd.io/reconcile
request=reconcile.fluxcd.io/requestedAt
field_manager=flux-client-side-apply
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
trap 'echo "VLAN60 restoration stopped at line $LINENO. Review live state before retrying." >&2' ERR

die() { echo "FAIL: $*" >&2; exit 1; }
k() { kubectl --context entra@homelab --request-timeout=30s "$@"; }
for file in flux-kustomizations flux-helmreleases workloads; do
    jq -e '.items | type == "array" and length > 0' "$inventory/$file.json" >/dev/null
done
jq -s '[.[].items[] | select(.kind == "Kustomization" or .kind == "HelmRelease" or
     .kind == "CronJob" or .kind == "Deployment" or .kind == "StatefulSet" or
     .kind == "DaemonSet")]' "$inventory/"{flux-kustomizations,flux-helmreleases,workloads}.json > "$work/saved"

# Restore only existing names and UIDs. The health checks use live replica counts.
fetch() {
    k get kustomizations,helmreleases,cronjobs,deployments,statefulsets,daemonsets -A -o json |
        jq '[.items[] | {kind, metadata, spec: (.spec | {suspend, replicas, dependsOn}),
                        status: (.status | {lastAppliedRevision, conditions, observedGeneration,
                                           readyReplicas, updatedReplicas, currentRevision, updateRevision,
                                           numberReady, desiredNumberScheduled, updatedNumberScheduled})}]'         > "$work/live"
}

plan() {
    jq -er '
      def id: [.kind,.metadata.namespace,.metadata.name] | join("/");
      def owner: .metadata.labels["kustomize.toolkit.fluxcd.io/name"] // "-";
      def owner_ns: .metadata.labels["kustomize.toolkit.fluxcd.io/namespace"] // "flux-system";
      . as $all |
      [ $all[] | select(.kind == "Kustomization") ] as $ks |
      def ordered($done):
        if length == 0 then []
        else (map(select(all(.spec.dependsOn[]?;
                         ((.namespace // "flux-system") + "/" + .name) as $dep |
                         $done | index($dep)))) | sort_by(.metadata.name)) as $next |
             if ($next|length) == 0 then error("Unresolved saved Flux dependencies")
             else $next + ((. - $next) | ordered($done +
                        ($next | map(.metadata.namespace + "/" + .metadata.name))))
             end
        end;
      ($ks | ordered([])) as $ordered |
      ($ordered | map(select(.metadata.name == "flux-system"))) as $root |
      if ($root|length) != 1 then error("Missing saved Flux root") else
        ($root + ($ordered - $root) + ($all - $ks))[] |
        [ .kind, .metadata.namespace, .metadata.name, .metadata.uid,
          (if .kind == "CronJob" or .kind == "Kustomization" or .kind == "HelmRelease"
           then (.spec.suspend // false) | tostring
           elif .kind == "DaemonSet" then "-" else (.spec.replicas // 1) | tostring end),
          owner_ns, owner ] | @tsv
      end' "$work/saved" > "$work/plan"
}

check_tuple() {
    local kind=$1 ns=$2 name=$3 uid=$4
    jq -e --arg kind "$kind" --arg ns "$ns" --arg name "$name" --arg uid "$uid" '
      any(.[]; .kind == $kind and .metadata.namespace == $ns and
          .metadata.name == $name and .metadata.uid == $uid)' "$work/live" >/dev/null ||
        die "missing or replaced $kind $ns/$name. Review Git and inventory before resuming."
}

check_platform() {
    k --server=https://10.70.60.5:6443 get --raw=/readyz
    k get nodes -o json | jq -e '
      (.items | length) == 8 and all(.items[];
        .status.nodeInfo.kubeletVersion == "v1.35.12" and .status.nodeInfo.osImage == "Talos (v1.13.14)"
        and any(.status.conditions[]; .type == "Ready" and .status == "True"))' >/dev/null
    k get talosupgrades,kubernetesupgrades -o json | jq -e '
      any(.items[]; .kind == "KubernetesUpgrade" and .metadata.name == "stage3-kubernetes-135"
        and .status.phase == "Failed" and .metadata.annotations["tuppr.home-operations.com/suspend"] == "true")
      and all(.items[]; .status.phase == "Completed" or
        .metadata.annotations["tuppr.home-operations.com/suspend"] == "true")' >/dev/null
    k -n system-upgrade get jobs -o json | jq -e '
      all(.items[]; any(.status.conditions[]?;
        (.type == "Complete" or .type == "Failed") and .status == "True"))' >/dev/null
}

check_source() {
    [[ "$(k -n flux-system get gitrepository flux-system \
        -o jsonpath='{.status.artifact.revision}')" == "$expected" ]] ||
        die "Flux source must be $expected. Freeze unrelated merges during restoration."
}

patch_suspension() {
    local kind=$1 ns=$2 name=$3 value=$4
    k -n "$ns" patch "$kind" "$name" --field-manager="$field_manager" --type=merge \
        -p "{\"spec\":{\"suspend\":$value}}" >/dev/null
}

protect() {
    local kind=$1 ns=$2 name=$3
    local current
    current="$(k -n "$ns" get "$kind" "$name" -o json |
        jq -r --arg hold "$hold" '.metadata.annotations[$hold] // ""')"
    [[ -z "$current" || "$current" == disabled ]] || die "unexpected $hold on $kind $ns/$name"
    k -n "$ns" annotate "$kind" "$name" "$hold=disabled" --overwrite \
        --field-manager="$field_manager" >/dev/null
}

await_flux() {
    local kind=$1 ns=$2 name=$3
    local marker deadline object
    marker="$(date -u +%FT%T.%NZ)"
    k -n "$ns" annotate "$kind" "$name" "$request=$marker" --overwrite \
        --field-manager="$field_manager" >/dev/null
    deadline=$((SECONDS + 600))
    while ((SECONDS < deadline)); do
        object="$(k -n "$ns" get "$kind" "$name" -o json)"
        if jq -e --arg kind "$kind" --arg marker "$marker" --arg revision "$expected" '
          .spec.suspend != true and
          .status.lastHandledReconcileAt == $marker and
          .status.observedGeneration == .metadata.generation and
          ($kind != "Kustomization" or .status.lastAppliedRevision == $revision) and
          any(.status.conditions[]?; .type == "Ready" and .status == "True")' <<< "$object" >/dev/null; then
            echo "Ready: $kind $ns/$name"
            return
        fi
        # Each API request is also bounded. Fail early if the exact source moves.
        check_source
        sleep 4
    done
    jq -c '.status.conditions' <<< "$object" >&2
    die "reconciliation timed out for $kind $ns/$name"
}

resume_helm_owned_by() {
    local owner_ns=$1 owner=$2
    while IFS=$'\t' read -r kind ns name uid saved parent_ns parent; do
        if [[ "$kind/$saved/$parent_ns/$parent" == "HelmRelease/false/$owner_ns/$owner" ]]; then
            patch_suspension "$kind" "$ns" "$name" false
        fi
    done < "$work/plan"
}

verify() {
    local stage=$1
    check_platform
    check_source
    fetch
    while IFS=$'\t' read -r kind ns name uid saved parent_ns parent; do
        local object
        object="$(jq -c --arg kind "$kind" --arg uid "$uid" '
            first(.[] | select(.kind == $kind and .metadata.uid == $uid)) // empty' "$work/live")"
        if [[ -z "$object" ]]; then
            case "$kind" in
                Deployment|StatefulSet|DaemonSet) echo "Absent since inventory: $kind $ns/$name"; continue ;;
                *) die "missing $kind $ns/$name" ;;
            esac
        fi
        case "$kind" in
            Kustomization|HelmRelease)
                jq -e --argjson suspended "$saved" --arg rev "$expected" '
                  (.spec.suspend // false) == $suspended and ($suspended or
                    (.status.observedGeneration == .metadata.generation and
                     (.kind != "Kustomization" or .status.lastAppliedRevision == $rev) and
                     any(.status.conditions[]?; .type == "Ready" and .status == "True")))'                     <<< "$object" >/dev/null || die "$kind $ns/$name suspension or readiness differs" ;;
            CronJob)
                [[ "$stage" != flux ]] || saved=true
                if [[ "$stage/$saved" == cronjobs/false ]]; then
                    continue
                fi
                jq -e --argjson suspended "$saved" '(.spec.suspend // false) == $suspended' \
                    <<< "$object" >/dev/null || die "CronJob $ns/$name suspension differs" ;;
            Deployment|StatefulSet)
                if [[ "$saved" == 0 ]]; then
                    jq -e '.spec.replicas == 0' <<< "$object" >/dev/null ||
                        die "$kind $ns/$name was originally scaled to zero"
                else
                    jq -e '(.spec.replicas // 0) > 0' <<< "$object" >/dev/null ||
                        die "$kind $ns/$name is unexpectedly scaled to zero"
                    k -n "$ns" rollout status "${kind,,}/$name" --timeout=5m
                fi ;;
            DaemonSet)
                k -n "$ns" rollout status "${kind,,}/$name" --timeout=5m ;;
        esac
    done < "$work/plan"
    k -n flux-system get kustomization tuppr -o json | jq -e '.spec.suspend == true' >/dev/null
    k -n system-upgrade get helmrelease tuppr -o json | jq -e '.spec.suspend == true' >/dev/null
    if [[ "$stage" == final ]]; then
        for name in internal-ingress-foundation internal-ingress-certificates internal-ingress; do
            k -n flux-system get kustomization "$name" -o json |
                jq -e --arg rev "$expected" '
                  .spec.suspend != true and .status.lastAppliedRevision == $rev and
                  .status.observedGeneration == .metadata.generation and
                  any(.status.conditions[]?; .type == "Ready" and .status == "True")
                  ' >/dev/null || die "Jellyfin ingress gate pending: $name"
        done
    fi
}

plan
case "$mode" in
    plan)
        printf 'KIND\tNAMESPACE\tNAME\tUID\tSAVED SUSPENSION OR REPLICAS\tPARENT NAMESPACE\tPARENT\n'
        cat "$work/plan"
        ;;
    flux)
        check_platform
        fetch
        jq -e 'any(.[]; .kind == "Kustomization" and .metadata.namespace == "flux-system"
          and .metadata.name == "flux-system" and .spec.suspend == true)' "$work/live" >/dev/null ||
            die "the Flux root must still be suspended before setting restoration holds"
        # Halt on unreviewed Flux objects or schedules added since the inventory.
        jq -en --slurpfile live "$work/live" --slurpfile saved "$work/saved" '
          all($live[0][] | select(.kind == "Kustomization" or .kind == "HelmRelease" or .kind == "CronJob");
            . as $item | any($saved[0][]; .metadata.uid == $item.metadata.uid) or
            ((.kind == "Kustomization" and .metadata.namespace == "flux-system" or
              .kind == "HelmRelease" and .metadata.namespace == "system-upgrade") and .metadata.name == "tuppr") or
            (.kind == "Kustomization" and .metadata.namespace == "flux-system" and
              (.metadata.name == "internal-ingress-foundation" or
               .metadata.name == "internal-ingress-certificates" or .metadata.name == "internal-ingress")))' \
          >/dev/null || die "unexpected live Flux object or CronJob"
        while IFS=$'\t' read -r kind ns name uid saved parent_ns parent; do
            case "$kind/$saved" in
                Kustomization/*|HelmRelease/*|CronJob/*)
                    check_tuple "$kind" "$ns" "$name" "$uid" ;;
                Deployment/0|StatefulSet/0)
                    if jq -e --arg kind "$kind" --arg ns "$ns" --arg name "$name" '
                        any(.[]; .kind == $kind and .metadata.namespace == $ns and .metadata.name == $name)
                        ' "$work/live" >/dev/null; then
                        check_tuple "$kind" "$ns" "$name" "$uid"
                        jq -e --arg uid "$uid" 'any(.[]; .metadata.uid == $uid and .spec.replicas == 0)'                             "$work/live" >/dev/null || die "$kind $ns/$name was originally scaled to zero"
                        protect "$kind" "$ns" "$name"
                    fi ;;
            esac
            case "$kind/$saved" in
                HelmRelease/false)
                    [[ "$parent_ns/$parent" != "flux-system/-" ]] ||
                        die "unknown parent for $kind $ns/$name" ;;
                Kustomization/true|HelmRelease/true|CronJob/*)
                    protect "$kind" "$ns" "$name"
                    patch_suspension "$kind" "$ns" "$name" true ;;
            esac
        done < "$work/plan"
        protect helmrelease system-upgrade tuppr
        patch_suspension helmrelease system-upgrade tuppr true
        protect kustomization flux-system tuppr
        patch_suspension kustomization flux-system tuppr true
        k -n flux-system annotate gitrepository flux-system "$request=$(date -u +%FT%T.%NZ)" --overwrite \
            --field-manager="$field_manager" >/dev/null
        k -n flux-system wait gitrepository/flux-system --for="jsonpath={.status.artifact.revision}=$expected" --timeout=5m
        while IFS=$'\t' read -r kind ns name uid saved parent_ns parent; do
            [[ "$kind/$saved" == Kustomization/false ]] || continue
            check_source
            resume_helm_owned_by "$ns" "$name"
            patch_suspension "$kind" "$ns" "$name" false
            await_flux "$kind" "$ns" "$name"
        done < "$work/plan"
        while IFS=$'\t' read -r kind ns name uid saved parent_ns parent; do
            [[ "$kind/$saved" != HelmRelease/false ]] || await_flux "$kind" "$ns" "$name"
        done < "$work/plan"
        verify flux
        echo "Flux and workloads verified. CronJobs remain suspended pending schedule review."
        ;;
    cronjobs)
        (($# > 0)) || die "specify each approved namespace/cronjob after reviewing missed schedules"
        verify cronjobs
        for target in "$@"; do
            check_source
            [[ "$target" == */* ]] || die "expected namespace/cronjob, got $target"
            ns="${target%/*}"
            name="${target#*/}"
            uid="$(jq -er --arg ns "$ns" --arg name "$name" '
              .[] | select(.kind == "CronJob" and .metadata.namespace == $ns and
                .metadata.name == $name and .spec.suspend != true) | .metadata.uid' "$work/saved")" ||
                die "$target was not an active saved CronJob"
            # One conditional write removes the hold and resumes only the approved, original object.
            payload="$(jq -nc --arg uid "$uid" '[
              {op:"test",path:"/metadata/uid",value:$uid},
              {op:"test",path:"/metadata/annotations/kustomize.toolkit.fluxcd.io~1reconcile",value:"disabled"},
              {op:"test",path:"/spec/suspend",value:true},
              {op:"replace",path:"/spec/suspend",value:false},
              {op:"remove",path:"/metadata/annotations/kustomize.toolkit.fluxcd.io~1reconcile"}]')"
            k -n "$ns" patch cronjob "$name" --type=json --field-manager="$field_manager" -p "$payload"
        done
        ;;
    verify) verify final ;;
    *) die "unknown mode $mode" ;;
esac
