# Source from the reviewed checkout in a private Bash session. No implicit operations.
set +x
set -euo pipefail
umask 077
k() { kubectl --context="${CTX:?}" "$@" 2>>"${D:?}/errors"; }
lh() { k -n longhorn-system get "$1.longhorn.io" "${@:2}" -o json; }

binding() {
    k -n wotlk get pvc "$1" -o json >"$D/$2.claim"
    local pv
    pv=$(jq -er 'select(.status.phase=="Bound") | .spec.volumeName | select(length>0)' "$D/$2.claim")
    k get pv "$pv" -o json >"$D/$2.pv"
    jq -er --slurpfile c "$D/$2.claim" '
      select(.status.phase=="Bound" and .spec.persistentVolumeReclaimPolicy=="Retain"
        and .spec.claimRef.uid==$c[0].metadata.uid and .spec.claimRef.namespace=="wotlk"
        and .spec.claimRef.name==$c[0].metadata.name and .spec.csi.driver=="driver.longhorn.io")
      | .spec.csi.volumeHandle | select(length>0)' "$D/$2.pv"
}

preflight() {
    [[ $(binding wotlk-mariadb-data old) == pvc-dbd384d3-426c-462c-bcba-4f6065a9ff9e ]]
    preflight_current
}

preflight_current() {
    [[ $(binding wotlk-mysql-data source) == pvc-95171bd8-4907-4f53-8442-ea0ac206addc ]]
    lh backups "$BACKUP" >"$D/backup.json"
    lh snapshots "$SNAPSHOT" >"$D/snapshot.json"
    lh backuptargets default >"$D/target"
    jq -e '.status.available==true' "$D/target" >/dev/null
    lh nodes >"$D/disks"
    lh settings >"$D/settings"
    k -n wotlk get pod,svc,endpointslice,cronjob -o json >"$D/workloads"
    k -n longhorn-system get cronjob -o json >"$D/jobs"
    for resource in volumes engines replicas; do lh "$resource" >"$D/$resource"; done
}

stage() {
    case "$1" in policy|probe|sc|pvc|verifier) ;; *) return 1;; esac
    [[ ! -e $D/$1.created ]]
    case "$2" in
        review) k create --dry-run=server -f "$D/$1.json" -o json >"$D/$1.admitted" ;;
        create)
            [[ ${EXECUTE_RUN:-} == "$RUN" && -s $D/$1.admitted ]]
            k create -f "$D/$1.json" -o json >"$D/$1.created" ;;
        *) return 1 ;;
    esac
}

record_storage() {
    HANDLE=$(binding "$RUN" scratch)
    [[ $HANDLE == pvc-"$(jq -er .metadata.uid "$D/pvc.created")" ]]
    [[ $HANDLE != pvc-dbd384d3-426c-462c-bcba-4f6065a9ff9e && $HANDLE != pvc-95171bd8-4907-4f53-8442-ea0ac206addc ]]
    [[ ! -e $D/pv.created && ! -e $D/volume.created ]]
    jq -e --arg r "$RUN" --arg h "$HANDLE" '.spec.storageClassName==$r and .metadata.name==$h' "$D/scratch.pv" >/dev/null
    lh volumes "$HANDLE" >"$D/scratch.volume"
    jq -e --slurpfile sc "$D/sc.created" '
      .spec.fromBackup==$sc[0].parameters.fromBackup and (.spec.size|tonumber)==21474836480
      and .spec.numberOfReplicas==3 and .spec.backupTargetName=="default"' "$D/scratch.volume" >/dev/null
    cp "$D/scratch.pv" "$D/pv.created"
    cp "$D/scratch.volume" "$D/volume.created"
}

remove_one() {
    local path name
    name=$RUN
    case "$1" in
        probe) [[ ${REMOVE_PROBE:-} == "$RUN" ]]; name=$RUN-probe ;;
        *) [[ ${CLEANUP_RUN:-} == "$RUN" ]] ;;
    esac
    case "$1" in
        probe|verifier) path=/api/v1/namespaces/wotlk/pods ;;
        pvc) path=/api/v1/namespaces/wotlk/persistentvolumeclaims ;;
        pv) path=/api/v1/persistentvolumes; name=$HANDLE ;;
        volume) path=/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes; name=$HANDLE ;;
        sc) path=/apis/storage.k8s.io/v1/storageclasses ;;
        policy) path=/apis/cilium.io/v2/namespaces/wotlk/ciliumnetworkpolicies ;;
        *) return 1 ;;
    esac
    k get --raw "$path/$name" >"$D/current"
    jq -e --arg r "$RUN" --arg key "$1" --slurpfile saved "$D/$1.created" \
      --slurpfile claim "$D/pvc.json" '
      select(.metadata.uid==$saved[0].metadata.uid and (.metadata.uid|length)>0
        and .metadata.name==$saved[0].metadata.name and (.metadata.deletionTimestamp|not)
        and (.metadata.resourceVersion|length)>0 and $claim[0].metadata.name==$r)
      | select(if $key=="pv" then .status.phase=="Released" and .spec==$saved[0].spec
          elif $key=="volume" then .status.state=="detached" and .spec.fromBackup==$saved[0].spec.fromBackup
          else .metadata.labels["homelab.cooked.beer/b2-run"]==$r end)
      | {apiVersion:"v1",kind:"DeleteOptions",preconditions:(.metadata|{uid,resourceVersion})}' \
      "$D/current" >"$D/options"
    k delete --raw "$path/$name" -f "$D/options" >"$D/$1.response"
}
