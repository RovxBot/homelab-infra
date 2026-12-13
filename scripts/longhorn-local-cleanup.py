#!/usr/bin/env python3
"""Plan local V1 Snapshot CR retirement. Never create snapshots or mutate backups."""
import argparse
import datetime as dt
import importlib.util
import json
from pathlib import Path
import re
import time
import uuid


def load(filename):
    spec = importlib.util.spec_from_file_location("helper", Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backup = load("longhorn-retire-backup-history.py")
local = load("longhorn-prune-snapshots.py")
guards = backup.load_guards()
LOCK = "/apis/coordination.k8s.io/v1/namespaces/longhorn-system/leases/longhorn-local-cleanup"
SETTINGS = {
    "replica-soft-anti-affinity": "false",
    "allow-volume-creation-with-degraded-availability": "false",
    "storage-minimal-available-percentage": "25",
    "storage-over-provisioning-percentage": "100",
    "concurrent-replica-rebuild-per-node-limit": "1",
    "auto-cleanup-snapshot-after-on-demand-backup-completed": "false",
    "remove-snapshots-during-filesystem-trim": "false",
    "disable-snapshot-purge": "false",
}


def require(ok, message):
    if not ok:
        raise local.UnsafeCleanup(message)


def name(obj):
    return obj["metadata"]["name"]


def instant(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def utc_timestamp(value):
    stamp = re.fullmatch(
        r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,9}))?(?:Z|\+00:00)",
        value if isinstance(value, str) else "",
    )
    require(stamp, "expected a UTC capture or backup timestamp")
    seconds, fraction = stamp.groups()
    try:
        second = dt.datetime.fromisoformat(seconds).replace(tzinfo=dt.timezone.utc)
    except ValueError:
        raise local.UnsafeCleanup("invalid capture or backup timestamp") from None
    # Keep all nine fractional digits for exact comparisons with Go timestamps.
    return second, (fraction or "").ljust(9, "0")


def capture_evidence(obj, captured):
    status = obj["status"]
    require(obj.get("spec", {}).get("snapshotName") == name(obj) == status.get("snapshotName"),
            "backup source identity mismatch")
    # For the completed v1.13 Backup, snapshotCreatedAt comes from the backup store.
    initialized = utc_timestamp(status.get("snapshotCreatedAt"))
    completed = utc_timestamp(status.get("backupCreatedAt"))
    require(captured <= initialized <= completed, "invalid capture, backup initialization or completion order")
    return captured, initialized, completed


def report(event, **fields):
    print(json.dumps(dict(event=event, **fields)), flush=True)


def archive(client):
    require(all(s.get("status", {}).get("state") == "Completed"
                and not s["metadata"].get("deletionTimestamp") for s in client.get("systemrestores")["items"]),
            "system restore incomplete")
    systems = client.get("systembackups")["items"]
    require(systems, "no system archive")
    latest = max(systems, key=lambda s: s["metadata"]["creationTimestamp"])
    require(all(s["status"]["state"] == "Ready" and not s["metadata"].get("deletionTimestamp")
                for s in systems), "archive incomplete or being removed")
    require(latest["metadata"].get("labels", {}).get(backup.WEEKLY_CAPTURE_LABEL) == "true"
            and latest["spec"]["volumeBackupPolicy"] == "always"
            and latest["status"]["version"] == "v1.13.0", "expected weekly V1.13 archive")
    return latest["metadata"]["uid"], utc_timestamp(latest["metadata"]["creationTimestamp"])


def idle(engine):
    status = engine["status"]
    require(not engine["spec"].get("requestedBackupRestore") and not status.get("snapshotsError")
            and not status.get("isExpanding") and not status.get("unmapMarkSnapChainRemovedEnabled"), "unsafe engine state")
    for key, flag in (("restoreStatus", "isRestoring"), ("rebuildStatus", "isRebuilding"),
                      ("purgeStatus", "isPurging"), ("backupStatus", None), ("cloneStatus", None)):
        for task in (status.get(key) or {}).values():
            require(not task.get("error") and not task.get(flag)
                    and task.get("state", "").lower() in ("", "complete", "completed"),
                    f"active or failed {key}")


def capacity(volume, replicas, nodes):
    # No exec or host access. Allow a full extra volume plus 10% growth
    # AFTER reserving 25% of each physical disk, rounding up in bytes.
    size = int(volume["spec"]["size"])
    require(size > 0, "invalid volume size")
    margins = []
    for replica in replicas:
        spec = replica["spec"]
        node = nodes[spec["nodeID"]]
        disks = [d for d in node["status"]["diskStatus"].values()
                 if spec["diskID"] and d["diskUUID"] == spec["diskID"]]
        require(len(disks) == 1, "ambiguous disk")
        disk = disks[0]
        maximum, free = disk["storageMaximum"], disk["storageAvailable"]
        require(0 < free <= maximum and all(any(c["type"] == "Ready" and c["status"] == "True"
                for c in obj["conditions"]) for obj in (node["status"], disk)), "unready node or disk")
        margins.append(free - (maximum + 3) // 4 - (11 * size + 9) // 10)
    return min(margins)


def backup_identity(obj):
    meta = obj["metadata"]
    return meta["uid"], meta["resourceVersion"]


def quiet_window(client):
    # Until all writers share exclusion, only an isolated, suspended window is safe.
    for job in ("longhorn-weekly-system-backup", "longhorn-latest-backup-retention"):
        cron = client.request(backup.BATCH + "cronjobs/" + job)
        require(cron["spec"].get("suspend") is True and not cron.get("status", {}).get("active")
                and not cron["metadata"].get("deletionTimestamp"), f"overlap risk: {job}")


def binding(client, volume):
    claim = volume["status"].get("kubernetesStatus") or {}
    ns, pvc, pv = (claim.get(k) for k in ("namespace", "pvcName", "pvName"))
    require(all(x and re.fullmatch(r"[a-z0-9][-a-z0-9.]*", x) for x in (ns, pvc, pv))
            and claim.get("pvStatus") == "Bound" and not claim.get("lastPVCRefAt"),
            "incomplete or historical claim")
    live = client.request(f"/api/v1/namespaces/{ns}/persistentvolumeclaims/{pvc}", missing_ok=True)
    disk = client.request(f"/api/v1/persistentvolumes/{pv}", missing_ok=True)
    for obj, expected in ((live, pvc), (disk, pv)):
        require(obj and name(obj) == expected and obj["metadata"].get("uid")
                and not obj["metadata"].get("deletionTimestamp")
                and obj.get("status", {}).get("phase") == "Bound", "absent or unbound PVC/PV")
    ref = disk["spec"].get("claimRef") or {}
    csi = disk["spec"].get("csi") or {}
    uid = live["metadata"]["uid"]
    require(live["metadata"].get("namespace") == ns and live["spec"].get("volumeName") == pv
            and (ref.get("namespace"), ref.get("name"), ref.get("uid")) == (ns, pvc, uid)
            and csi.get("driver") == "driver.longhorn.io" and csi.get("volumeHandle") == name(volume)
            and volume["metadata"].get("uid"), "binding identity mismatch")
    return ns, pvc, uid, pv, disk["metadata"]["uid"]


def inventory(client):
    quiet_window(client)
    for setting, expected in SETTINGS.items():
        require(client.get("settings", setting)["value"] == expected, f"setting drift {setting}")
    before = archive(client)
    items = backup.global_state(client, guards)
    require(archive(client) == before, "archive changed")
    for item in items:
        if item["kind"] == "Volume":
            clone = item["status"].get("cloneStatus") or {}
            require(not clone.get("snapshot") and not clone.get("sourceVolume"),
                    "volume clone references a snapshot")
        require(not item["metadata"].get("deletionTimestamp"), "deletion in progress")
        if item["kind"] == "Engine":
            idle(item)
    snapshots = client.get("snapshots")["items"]
    require(not any(s["metadata"].get("deletionTimestamp") or s["status"].get("markRemoved")
                    for s in snapshots), "pending snapshot purge")
    return before, items, snapshots


def volume_policy(volume):
    spec, status = volume["spec"], volume["status"]
    require(spec["numberOfReplicas"] == 3 and spec["backupTargetName"] == "default"
            and spec["replicaSoftAntiAffinity"] in ("disabled", "ignored")
            and spec["unmapMarkSnapChainRemoved"] in ("disabled", "ignored")
            and not any(status.get(k) for k in ("isStandby", "currentMigrationNodeID", "expansionRequired"))
            and not spec.get("Standby"), "volume policy drift or transition")


def plan(client, state, volume):
    (archive_uid, started), items, snapshots = state
    key = name(volume)
    status = volume["status"]
    owner = binding(client, volume)
    require(owner[0] != "wotlk" and not owner[1].startswith("wotlk"), "protected claim")
    volume_policy(volume)
    replicas = [r for r in items if r["kind"] == "Replica" and r["spec"]["volumeName"] == key]
    engines = [e for e in items if e["kind"] == "Engine" and e["spec"]["volumeName"] == key]
    require(len(engines) == 1 and engines[0]["spec"]["active"] and len(replicas) == 3
            and all(r["spec"]["active"] and r["spec"]["healthyAt"] and not r["spec"].get("failedAt")
                    for r in replicas), "unexpected engine or replica inventory")
    engine = engines[0]
    if status["state"] == "attached":
        require(engine["status"]["replicaModeMap"] == {name(r): "RW" for r in replicas},
                "RW replica identity mismatch")
    else:
        require(all(o["status"]["currentState"] == "stopped" for o in replicas + engines),
                "detached instances still transitioning")
    nodes = {name(n): n for n in client.get("nodes")["items"]}
    margin = capacity(volume, replicas, nodes)
    archives = [v for v in client.get("backupvolumes")["items"] if v["spec"]["volumeName"] == key
                and v["spec"]["backupTargetName"] == "default"]
    require(len(archives) == 1, "ambiguous backup volume")
    latest, older = backup.retention_plan([b for b in items if b["kind"] == "Backup"],
                                          archives[0], status["lastBackup"])
    keeper = name(latest)
    points = {name(s): s for s in snapshots if s["spec"]["volume"] == key}
    tree = engine["status"]["snapshots"]
    require(keeper in points and re.fullmatch("system-backup-[0-9a-f]{16}", keeper), "unmatched weekly source")
    require(local.physical_compaction_complete(engine, points), "physical chain differs from CRs")
    # Purge can sweep unrelated removed/system layers. Never start on such a tree.
    captures = {}
    for point, obj in points.items():
        info, physical = obj["status"], tree[point]
        captured = utc_timestamp(info.get("creationTime"))
        require(info["readyToUse"] and info["userCreated"] and not info.get("error") and not info.get("markRemoved")
                and physical.get("name") == point and physical["usercreated"] and physical.get("removed") is False
                and captured == utc_timestamp(physical.get("created")), "unsafe snapshot tree")
        captures[point] = captured
    source = points[keeper]
    require(source["spec"].get("createSnapshot")
            and [ref["uid"] for ref in source["metadata"].get("ownerReferences", [])] == [volume["metadata"]["uid"]],
            "weekly source ownership mismatch")
    evidence = capture_evidence(latest, captures[keeper])
    now = dt.datetime.now(dt.timezone.utc)
    report("coverage", volume=key, snapshots=len(points), margin_bytes=margin,
           backup_age_seconds=int((now - instant(source["status"]["creationTime"])).total_seconds()))
    require(margin >= 0, "disk floor or coalescing allowance breached")
    require(max(started, utc_timestamp((now - dt.timedelta(hours=24)).isoformat()))
            <= captures[keeper] <= utc_timestamp(now.isoformat()), "weekly capture is stale or outside the archive cycle")
    require(tree["volume-head"]["parent"] == keeper, "latest source is not head parent")
    contents = client.csi_snapshot_contents()
    targets = []
    paired = {name(b) for b in older}
    unmatched = sum(bool(re.fullmatch("system-backup-[0-9a-f]{16}", p))
                    for p in points if p != keeper and p not in paired)
    if unmatched:
        report("unpaired_history", volume=key, count=unmatched)
    for old in older:
        point = name(old)
        if point not in points or not re.fullmatch("system-backup-[0-9a-f]{16}", point):
            continue
        obj = points[point]
        meta = obj["metadata"]
        # Only native SystemBackup pairs with matching ownership and timestamps.
        # Unpaired history, maintenance, manual and labelled points remain intact.
        if (old["status"].get("snapshotName") != point or old.get("spec", {}).get("snapshotName") != point
                or any(b is not old and (b.get("spec", {}).get("snapshotName") == point
                       or b["status"].get("snapshotName") == point) for b in older)
                or not obj["spec"].get("createSnapshot")
                or captures[point] >= captures[keeper]
                or meta.get("annotations") or meta.get("labels") != {"longhornvolume": key}
                or [ref["uid"] for ref in meta.get("ownerReferences", [])] != [volume["metadata"]["uid"]]
                or any(layer.get("labels") for layer in (obj["spec"], obj["status"], tree[point]))):
            continue
        capture_evidence(old, captures[point])
        backup.guard_backup_references([old], contents)
        local.guard_snapshot_references([obj], contents)
        targets.append((obj, backup_identity(old), captures[point]))
    identity = (archive_uid, volume["metadata"]["uid"], latest["metadata"]["uid"], keeper,
                evidence, source["metadata"]["uid"], owner, status["state"])
    return identity, {p: s["metadata"]["uid"] for p, s in points.items()}, targets


def lock(client, expected, holder):
    lease = client.request(LOCK)
    require((lease["spec"].get("holderIdentity") or "") == expected, "cleanup lease busy or lost")
    lease["spec"]["holderIdentity"] = holder
    client.request(LOCK, lease, method="PUT")  # resourceVersion compare-and-swap


def refresh(client, key):
    state = inventory(client)
    volume = next(v for v in state[1] if v["kind"] == "Volume" and name(v) == key)
    return plan(client, state, volume)


def retire(client, key, identity, points, target):
    target, provenance, capture = target
    archive_uid, volume_uid, keeper_uid, keeper_name, keeper_times, _, owner, initial_state = identity
    token = str(uuid.uuid4())
    lock(client, "", token)
    # An uncertain write or failed verification leaves the lock held for review.
    current, present, candidates = refresh(client, key)
    require(current == identity and present == points and candidates, "plan changed")
    candidate, evidence_id, current_capture = candidates[0]
    require(candidate["metadata"]["uid"] == target["metadata"]["uid"]
            and evidence_id == provenance and current_capture == capture, "candidate or provenance changed")
    # Recheck global writers after the disk, archive and CSI reads.
    require(archive(client)[0] == archive_uid, "weekly archive changed")
    quiet_window(client)
    evidence = client.get("backups")["items"]
    require(any(name(b) == name(target) and b["status"].get("volumeName") == key
                and backup_identity(b) == provenance for b in evidence),
            "remote provenance disappeared")
    keeper = next((b for b in evidence if name(b) == keeper_name), None)
    require(keeper and keeper["metadata"]["uid"] == keeper_uid, "retained backup replaced")
    backup.complete_backup(keeper, key)
    require(capture_evidence(keeper, keeper_times[0]) == keeper_times, "retained backup evidence changed")
    for b in evidence:
        require(b["status"]["state"] == "Completed" and not b["metadata"].get("deletionTimestamp"),
                "backup operation started")
    current_volume = next(v for v in client.get("volumes")["items"] if name(v) == key)
    require(current_volume["metadata"]["uid"] == volume_uid and binding(client, current_volume) == owner
            and current_volume["status"].get("lastBackup") == keeper_name, "binding or backup changed before deletion")
    path = backup.BASE + "snapshots/" + name(target)
    require(client.request(LOCK)["spec"].get("holderIdentity") == token, "cleanup lease lost")
    report("retiring", volume=key, target=name(target), retained=keeper_name)
    client.request(path, backup.delete_options(candidate), method="DELETE")
    expected = dict(points)
    del expected[name(target)]
    deadline = time.monotonic() + 10800
    while time.monotonic() < deadline:
        time.sleep(10)
        health = [o for resource in ("volumes", "replicas", "engines") for o in client.get(resource)["items"]]
        require(any(o["kind"] == "Volume" and o["metadata"]["uid"] == volume_uid
                    and o["status"]["lastBackup"] == keeper_name for o in health),
                "source volume or backup changed during purge")
        if not local.snapshot_health_stable(health, key, initial_state == "detached"):
            continue
        engines = [e for e in health if e["kind"] == "Engine" and e["spec"]["volumeName"] == key]
        require(len(engines) == 1, "engine changed during purge")
        purge = engines[0]["status"].get("purgeStatus") or {}
        require(not any(p.get("error") for p in purge.values()), "purge failed")
        if initial_state == "detached" and engines[0]["status"]["currentState"] != "stopped":
            continue
        if local.physical_compaction_complete(engines[0], expected) and client.request(path, missing_ok=True) is None:
            result = refresh(client, key)
            require(result[:2] == (identity, expected), "post-purge identity changed")
            lock(client, token, "")
            report("verified", volume=key, remaining=len(expected))
            return result
    raise local.UnsafeCleanup("purge timed out")


def monitor(client):
    """Emit coverage even when a failed capture blocks the whole cleanup."""
    now = dt.datetime.now(dt.timezone.utc)
    backups = {name(b): b.get("status", {}) for b in client.get("backups")["items"]}
    snapshots = client.get("snapshots")["items"]
    for v in client.get("volumes")["items"]:
        spec, status = v["spec"], v.get("status", {})
        last = backups.get(status.get("lastBackup"), {})
        created = last.get("snapshotCreatedAt")
        age = int((now - instant(created)).total_seconds()) if created else None
        report("volume", volume=name(v), state=status.get("state"), health=status.get("robustness"),
               replicas=spec.get("numberOfReplicas"), target=spec.get("backupTargetName"),
               affinity=spec.get("replicaSoftAntiAffinity"), backup=last.get("state"),
               backup_age_seconds=age, snapshots=sum(s["spec"]["volume"] == name(v) for s in snapshots))
    for node in client.get("nodes")["items"]:
        for disk in (node.get("status", {}).get("diskStatus") or {}).values():
            report("disk", node=name(node), disk=disk.get("diskUUID"),
                   free_bytes=disk.get("storageAvailable"), total_bytes=disk.get("storageMaximum"))


def run(client, apply=False, selected=None):
    monitor(client)
    if apply:
        require(not client.request(LOCK)["spec"].get("holderIdentity"), "cleanup lease requires review")
    state = inventory(client)
    volumes = [v for v in state[1] if v["kind"] == "Volume" and (not selected or name(v) == selected)]
    require(volumes, "no matching volumes")
    report("inventory", volumes=len(volumes), apply=apply)
    failed = excluded = planned = 0
    for volume in sorted(volumes, key=name):
        key = name(volume)
        try:
            volume_policy(volume)
            claim = volume["status"].get("kubernetesStatus") or {}
            if not any(claim.get(k) for k in ("namespace", "pvcName", "pvName", "pvStatus", "lastPVCRefAt")):
                reason = "unknown ownership"
            elif claim.get("namespace") == "wotlk" or (claim.get("pvcName") or "").startswith("wotlk"):
                binding(client, volume)
                reason = "protected WotLK"
            else:
                reason = None
            if reason:
                report("excluded", volume=key, reason=reason)
                excluded += 1
                continue
            identity, points, targets = plan(client, state, volume)
            planned += 1
        except (local.UnsafeCleanup, backup.UnsafeRetention) as error:
            report("blocked", volume=key, reason=str(error))
            failed += 1
            continue
        report("plan", volume=key, eligible=len(targets), protected=len(points)-len(targets))
        while apply and targets:
            identity, points, targets = retire(client, key, identity, points, targets[0])
    report("summary", planned=planned, excluded=excluded, blocked=failed)
    require(not failed, "incomplete coverage")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--volume", help="restrict qualification to one volume")
    args = parser.parse_args()
    client = backup.Client()
    require(not args.apply or client.in_cluster, "apply requires the dedicated Job")
    try:
        run(client, args.apply, args.volume)
    except (local.UnsafeCleanup, backup.UnsafeRetention) as error:
        report("failed", reason=str(error))
        raise SystemExit(1) from None
    report("finished", apply=args.apply)
