"""Simulated Kubernetes inventory and native snapshot-controller convergence."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

import yaml
from helpers.longhorn_retention import FakeClient, VOLUME

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("cleanup", ROOT / "scripts/longhorn-local-cleanup.py")
job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(job)
OLD, NEW = ["system-backup-" + digit * 16 for digit in "12"]


class Cluster(FakeClient):
    def __init__(self):
        super().__init__()
        self.lease = {"spec": {}}
        self.contents = []
        self.systemrestores = []
        self.image = "longhornio/longhorn-engine:v1.13.0"
        for obj in [self.volume, self.engine, *self.replicas]:
            obj["spec"]["image"] = obj["status"]["currentImage"] = self.image
        self.volume["metadata"]["uid"] = "vol"
        self.volume["spec"].update(size="100", backupTargetName="default",
                                   replicaSoftAntiAffinity="ignored", unmapMarkSnapChainRemoved="ignored")
        self.volume["status"].update(lastBackup=NEW, kubernetesStatus={
            "namespace": "new-app", "pvcName": "new-data", "pvName": "pv", "pvStatus": "Bound"})
        self.pvc = dict(metadata=dict(name="new-data", namespace="new-app", uid="claim"),
                        spec=dict(volumeName="pv"), status=dict(phase="Bound"))
        self.pv = dict(metadata=dict(name="pv", uid="disk"), status=dict(phase="Bound"),
                       spec=dict(claimRef=deepcopy(self.pvc["metadata"]),
                                 csi=dict(driver="driver.longhorn.io", volumeHandle=VOLUME)))
        self.remote = dict(metadata={}, spec=dict(suspend=True), status={})
        self.system["metadata"]["labels"] = {job.backup.WEEKLY_CAPTURE_LABEL: "true"}
        self.system["metadata"]["creationTimestamp"] = (
            job.instant(self.system["metadata"]["creationTimestamp"]) - job.dt.timedelta(minutes=15)).isoformat()
        self.system["status"]["version"] = "v1.13.0"
        self.nodes = []
        ready = [{"type": "Ready", "status": "True"}]
        for r in self.replicas:
            r["spec"]["diskID"] = "disk"
            disk = dict(storageMaximum=1000, storageAvailable=360, conditions=ready, diskUUID="disk")
            self.nodes.append({"metadata": {"name": r["spec"]["nodeID"]},
                               "status": {"conditions": ready, "diskStatus": {"data": disk}}})
        self.backup_volume["status"]["lastBackupName"] = NEW
        self.snapshots = []
        self.tree = self.engine["status"]["snapshots"] = {"volume-head": {"parent": NEW}}
        for b, point in zip(self.backups, (OLD, NEW)):
            b["spec"] = {"snapshotName": point}
            b["metadata"]["name"] = b["status"]["snapshotName"] = point
            b["status"]["url"] = job.backup.DESTINATION + "?backup=" + point + "&volume=" + VOLUME
            initialized = job.instant(b["status"]["snapshotCreatedAt"])
            created = (initialized - job.dt.timedelta(minutes=5)).isoformat()
            b["status"]["backupCreatedAt"] = (initialized + job.dt.timedelta(minutes=2)).isoformat()
            self.tree[point] = dict(name=point, created=created.replace("+00:00", "Z"), usercreated=True, removed=False)
            self.snapshots.append({
                "metadata": dict(name=point, uid=point, resourceVersion="9",
                                 labels={"longhornvolume": VOLUME}, ownerReferences=[{"uid": "vol"}]),
                "spec": dict(volume=VOLUME, createSnapshot=True),
                "status": dict(readyToUse=True, userCreated=True, creationTime=created)})

    def get(self, resource, name=None, missing_ok=False):
        if resource == "settings" and name in job.SETTINGS:
            return {"value": job.SETTINGS[name]}
        if resource in ("nodes", "snapshots", "systemrestores"):
            return {"items": list(getattr(self, resource))}
        return super().get(resource, name, missing_ok)

    def csi_snapshot_contents(self):
        return self.contents

    def request(self, path, body=None, missing_ok=False, *, method=None):
        if path.startswith(job.backup.BATCH + "cronjobs/"):
            return self.remote if path.endswith("retention") else dict(metadata={}, spec=dict(suspend=True))
        if path == "/api/v1/persistentvolumes/pv":
            return self.pv
        if path.startswith("/api/v1/namespaces/") and path.endswith("/persistentvolumeclaims/new-data"):
            return self.pvc
        if path == job.LOCK:
            if method == "PUT":
                self.lease = deepcopy(body)
            return deepcopy(self.lease)
        if path.startswith(job.backup.BASE + "snapshots/"):
            point = path.split("/")[-1]
            if method == "DELETE":
                self.deleted.append(body["preconditions"])
                self.snapshots.pop(0)
                del self.tree[point]
            return None
        return super().request(path, body, missing_ok)


@patch.object(job, "report")
class CleanupTests(unittest.TestCase):
    @patch.object(job.time, "sleep")
    def test_unlabelled_future_claim_dry_run_apply_and_resume(self, sleep, report):
        c = Cluster()
        original = deepcopy(c.backups)
        job.run(c)
        self.assertFalse(c.deleted)
        job.run(c, True)
        job.run(c, True)
        self.assertEqual(c.deleted, [{"uid": OLD, "resourceVersion": "9"}])
        self.assertEqual(c.backups, original)
        self.assertEqual(set(c.tree), {NEW, "volume-head"})
        self.assertFalse(c.lease["spec"]["holderIdentity"])

    def test_failed_or_missing_evidence_never_deletes(self, report):
        for change in (
            lambda c: c.backups.pop(),
            lambda c: c.remote["spec"].update(suspend=False),
            lambda c: c.remote["status"].update(active=[{"uid": "retaining"}]),
            lambda c: setattr(c, "pv", None),
            lambda c: setattr(c, "pvc", None),
            lambda c: c.pv["metadata"].update(deletionTimestamp="now"),
            lambda c: c.pvc["metadata"].update(uid="recreated"),
            lambda c: c.pvc["status"].update(phase="Pending"),
            lambda c: c.pvc["spec"].update(volumeName="another"),
            lambda c: c.pv["status"].update(phase="Released"),
            lambda c: c.pv["spec"]["claimRef"].update(uid="other"),
            lambda c: c.pv["spec"]["csi"].update(driver="other"),
            lambda c: c.pv["spec"]["csi"].update(volumeHandle="other"),
            lambda c: c.backups[-1]["status"].update(snapshotCreatedAt="2020-01-01T00:00:00Z"),
            lambda c: c.backups[-1]["status"].update(state="Error"),
            lambda c: c.backups[-1]["status"].update(url="s3://other/"),
            lambda c: c.backups[0]["status"].update(state="InProgress"),
            lambda c: c.system["status"].update(state="Uploading"),
            lambda c: c.systemrestores.append({"status": {"state": "InProgress"}}),
            lambda c: c.volume["status"]["kubernetesStatus"].update(namespace="wotlk"),
            lambda c: c.volume["spec"].update(replicaSoftAntiAffinity="enabled"),
            lambda c: c.volume["spec"].update(migrationNodeID="other"),
            lambda c: c.volume["status"].update(restoreRequired=True),
            lambda c: c.replicas[2]["spec"].update(nodeID="node1"),
            lambda c: c.engine["status"]["replicaModeMap"].update(r0="WO"),
            lambda c: c.engine["status"].update(rebuildStatus={"r0": {"isRebuilding": True}}),
            lambda c: c.nodes[1]["status"]["diskStatus"]["data"].update(storageAvailable=359),
            lambda c: c.tree[OLD].update(removed=True),
            lambda c: c.tree[OLD].update(name=NEW),
            lambda c: c.tree.update(extra={}),
            lambda c: c.contents.append({"status": {"snapshotHandle": f"snap://{VOLUME}/{OLD}"}}),
            lambda c: c.contents.append({"spec": {"driver": "driver.longhorn.io",
                                                  "source": {"volumeHandle": VOLUME}}}),
            lambda c: c.lease["spec"].update(holderIdentity="other"),
        ):
            c = Cluster()
            change(c)
            with self.subTest(line=change.__code__.co_firstlineno):
                with self.assertRaises((job.local.UnsafeCleanup, job.backup.UnsafeRetention)):
                    job.run(c, True)
                self.assertFalse(c.deleted)

    @patch.object(job.time, "sleep")
    def test_two_cycles_keep_evidence_until_local_convergence(self, sleep, report):
        c = Cluster()
        job.run(c, True)
        self.assertEqual([job.name(b) for b in c.backups], [OLD, NEW])
        # Simulate independent remote retention after verified local convergence.
        c.backups.pop(0)
        job.run(c, True)
        third = "system-backup-" + "3" * 16
        previous = job.instant(c.backups[0]["status"]["snapshotCreatedAt"])
        week_ago = (previous - job.dt.timedelta(days=7)).isoformat()
        c.backups[0]["status"].update(snapshotCreatedAt=week_ago, backupCreatedAt=week_ago)
        c.snapshots[0]["status"]["creationTime"] = c.tree[NEW]["created"] = week_ago
        c.system["metadata"]["uid"] = "next-week"
        b, snap = deepcopy(c.backups[0]), deepcopy(c.snapshots[0])
        b["metadata"].update(name=third, uid="backup-three")
        b["spec"]["snapshotName"] = third
        b["status"].update(snapshotName=third, snapshotCreatedAt=previous.isoformat(),
                           backupCreatedAt=previous.isoformat(), url=b["status"]["url"].replace(NEW, third))
        snap["metadata"].update(name=third, uid=third)
        snap["status"]["creationTime"] = previous.isoformat()
        c.backups.append(b)
        c.snapshots.append(snap)
        c.tree[third] = dict(name=third, created=previous.isoformat(), usercreated=True, removed=False)
        c.tree["volume-head"]["parent"] = third
        c.volume["status"]["lastBackup"] = c.backup_volume["status"]["lastBackupName"] = third
        job.run(c, True)
        self.assertEqual([d["uid"] for d in c.deleted], [OLD, NEW])
        self.assertEqual(set(c.tree), {third, "volume-head"})
        self.assertEqual([job.name(b) for b in c.backups], [NEW, third])

    def test_capture_and_backup_timestamps_are_exact_to_nanoseconds(self, report):
        c = Cluster()
        capture = job.instant(c.tree[NEW]["created"]).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")
        c.snapshots[-1]["status"]["creationTime"] = capture + ".123456780+00:00"
        c.tree[NEW]["created"] = capture + ".12345678Z"
        c.backups[-1]["status"].update(snapshotCreatedAt=capture + ".123456780Z",
                                       backupCreatedAt=capture + ".123456780Z")
        _, _, targets = job.plan(c, job.inventory(c), c.volume)
        self.assertEqual(job.name(targets[0][0]), OLD)

        for key, bad in (("engine", capture + ".123456781Z"),
                         ("snapshotCreatedAt", capture + ".123456779Z"),
                         ("backupCreatedAt", capture + ".123456779Z")):
            with self.subTest(key=key):
                invalid = deepcopy(c)
                field = invalid.tree[NEW] if key == "engine" else invalid.backups[-1]["status"]
                field["created" if key == "engine" else key] = bad
                report.reset_mock()
                with self.assertRaisesRegex(job.local.UnsafeCleanup, "incomplete coverage"):
                    job.run(invalid, True)
                reason = ("unsafe snapshot tree" if key == "engine" else
                          "invalid capture, backup initialization or completion order")
                report.assert_any_call("blocked", volume=VOLUME, reason=reason)
                self.assertFalse(invalid.deleted)

    def test_fresh_initialization_cannot_override_capture_before_archive(self, report):
        c = Cluster()
        stale = (job.instant(c.system["metadata"]["creationTimestamp"]) - job.dt.timedelta(seconds=1)).isoformat()
        c.snapshots[-1]["status"]["creationTime"] = c.tree[NEW]["created"] = stale
        with self.assertRaisesRegex(job.local.UnsafeCleanup, "stale or outside the archive"):
            job.plan(c, job.inventory(c), c.volume)
        self.assertFalse(c.deleted)

    def test_old_pair_with_invalid_or_missing_timestamps_blocks_cleanup(self, report):
        for change in (
            lambda c: c.backups[0]["status"].update(snapshotCreatedAt="2020-01-01T00:00:00Z"),
            lambda c: c.backups[0]["status"].update(backupCreatedAt=c.tree[OLD]["created"]),
            lambda c: c.backups[0]["status"].update(snapshotCreatedAt="2020-02-30T00:00:00Z"),
            lambda c: c.snapshots[0]["status"].pop("creationTime"),
        ):
            c = Cluster()
            change(c)
            with self.subTest(line=change.__code__.co_firstlineno):
                with self.assertRaises(job.local.UnsafeCleanup):
                    job.run(c, True)
                self.assertFalse(c.deleted)

    def test_exclusions_are_visible_but_recovery_and_policy_still_required(self, report):
        for protected in (True, False):
            c = Cluster()
            if protected:
                c.volume["status"]["kubernetesStatus"]["namespace"] = "wotlk"
                c.pvc["metadata"]["namespace"] = c.pv["spec"]["claimRef"]["namespace"] = "wotlk"
            else:
                c.volume["status"]["kubernetesStatus"] = {}
            report.reset_mock()
            job.run(c, True)
            report.assert_any_call("summary", planned=0, excluded=1, blocked=0)
            self.assertFalse(c.deleted)
            c.volume["spec"]["replicaSoftAntiAffinity"] = "enabled"
            with self.assertRaises(job.local.UnsafeCleanup):
                job.run(c, True)
            c.backups.pop()
            with self.assertRaises(job.backup.UnsafeRetention):
                job.run(c, True)

    def test_early_remote_retention_blocks_write_even_after_refresh(self, report):
        c = Cluster()
        identity, points, targets = job.plan(c, job.inventory(c), c.volume)
        original = job.refresh

        def overlap(client, key):
            result = original(client, key)
            client.backups.pop(0)
            return result

        with patch.object(job, "refresh", side_effect=overlap):
            with self.assertRaisesRegex(job.local.UnsafeCleanup, "provenance disappeared"):
                job.retire(c, VOLUME, identity, points, targets[0])
        self.assertFalse(c.deleted)
        self.assertTrue(c.lease["spec"]["holderIdentity"])

    def test_rebinding_after_plan_blocks_deletion(self, report):
        c = Cluster()
        identity, points, targets = job.plan(c, job.inventory(c), c.volume)
        c.pv["metadata"]["uid"] = "recreated"
        with self.assertRaisesRegex(job.local.UnsafeCleanup, "plan changed"):
            job.retire(c, VOLUME, identity, points, targets[0])
        self.assertFalse(c.deleted)

    def test_retained_backup_timestamps_are_rechecked_before_delete(self, report):
        c = Cluster()
        identity, points, targets = job.plan(c, job.inventory(c), c.volume)
        original = job.refresh

        def change_completion(client, key):
            result = original(client, key)
            latest = client.backups[-1]["status"]
            latest["backupCreatedAt"] = latest["snapshotCreatedAt"]
            return result

        with patch.object(job, "refresh", side_effect=change_completion):
            with self.assertRaisesRegex(job.local.UnsafeCleanup, "retained backup evidence changed"):
                job.retire(c, VOLUME, identity, points, targets[0])
        self.assertFalse(c.deleted)
        self.assertTrue(c.lease["spec"]["holderIdentity"])

    def test_protected_or_unpaired_history_survives(self, report):
        for change in (lambda c: c.snapshots[0]["metadata"].update(annotations={"hold": "true"}),
                       lambda c: c.tree[OLD].update(labels={"maintenance": "manual"}),
                       lambda c: c.backups.pop(0)):
            c = Cluster()
            change(c)
            job.run(c, True)
            self.assertFalse(c.deleted)

    def test_detached_requires_retained_copies_and_stopped_instances(self, report):
        c = Cluster()
        c.volume["status"]["state"] = "detached"
        for obj in c.replicas + [c.engine]:
            obj["status"]["currentState"] = "stopped"
        job.run(c)
        c.replicas[0]["spec"]["failedAt"] = "now"
        with self.assertRaises(job.backup.UnsafeRetention):
            job.run(c, True)
        self.assertFalse(c.deleted)

    @patch.object(job.time, "sleep")
    def test_lost_confirmation_latches_lock_until_review(self, sleep, report):
        c = Cluster()
        sleep.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            job.run(c, True)
        self.assertTrue(c.lease["spec"]["holderIdentity"])
        with self.assertRaises(job.local.UnsafeCleanup):
            job.lock(c, "", "another")
        self.assertEqual(len(c.deleted), 1)

    @patch.object(job.time, "sleep")
    def test_changed_backup_after_purge_prevents_success(self, sleep, report):
        c = Cluster()
        sleep.side_effect = lambda _: c.backups[-1]["metadata"].update(uid="replaced")
        with self.assertRaisesRegex(job.local.UnsafeCleanup, "identity changed"):
            job.run(c, True)
        self.assertTrue(c.lease["spec"]["holderIdentity"])
        with self.assertRaisesRegex(job.local.UnsafeCleanup, "lease requires review"):
            job.run(c, True)
        self.assertEqual(len(c.deleted), 1)

    def test_suspension_and_write_boundary(self, report):
        docs = list(yaml.safe_load_all((ROOT / "infra/longhorn/local-cleanup.yaml").read_text()))
        cron, = [d["spec"] for d in docs if d["kind"] == "CronJob"]
        self.assertIs(cron["suspend"], True)
        self.assertEqual(cron["concurrencyPolicy"], "Forbid")
        rules = [r for d in docs for r in d.get("rules", [])]
        writes = [(r["apiGroups"], r["resources"], v) for r in rules
                  for v in r["verbs"] if v not in ("get", "list")]
        self.assertEqual(writes, [(["longhorn.io"], ["snapshots"], "delete"),
                                  (["coordination.k8s.io"], ["leases"], "update")])
        binding, = [r for r in rules if "persistentvolumes" in r["resources"]]
        self.assertEqual(binding, dict(apiGroups=[""], resources=["persistentvolumeclaims", "persistentvolumes"],
                                       verbs=["get"]))
        settings, = [r for r in rules if r["resources"] == ["settings"]]
        self.assertTrue(set(job.SETTINGS) <= set(settings["resourceNames"]))
