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
            "namespace": "new-app", "pvcName": "new-data", "pvStatus": "Bound"})
        self.system["metadata"]["labels"] = {job.backup.WEEKLY_CAPTURE_LABEL: "true"}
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
            created = b["status"]["snapshotCreatedAt"]
            self.tree[point] = dict(created=created, usercreated=True, removed=False)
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
        if path == job.LOCK:
            if method == "PUT":
                self.lease = deepcopy(body)
            return deepcopy(self.lease)
        if path == job.backup.BASE + "snapshots/" + OLD:
            if method == "DELETE":
                self.deleted.append(body["preconditions"])
                self.snapshots.pop(0)
                del self.tree[OLD]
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
        settings, = [r for r in rules if r["resources"] == ["settings"]]
        self.assertTrue(set(job.SETTINGS) <= set(settings["resourceNames"]))
