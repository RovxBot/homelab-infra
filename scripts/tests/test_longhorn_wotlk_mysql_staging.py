"""Guard the additive storage phase of the WotLK MySQL migration."""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
APP = "apps/wotlk"
STAGING = f"{APP}/mysql-staging"
STAGING_FLUX = "apps/wotlk-mysql-staging-kustomization.yaml"
PRUNE = "kustomize.toolkit.fluxcd.io/prune"
SSA = "kustomize.toolkit.fluxcd.io/ssa"


def documents(path):
    return list(yaml.safe_load_all((ROOT / path).read_text()))


class WotLKMySQLStagingTests(unittest.TestCase):
    def test_fresh_claim_uses_a_dedicated_retained_storage_class(self):
        storage_class, claim = documents(f"{STAGING}/storage.yaml")
        self.assertEqual(claim["kind"], "PersistentVolumeClaim")
        self.assertEqual(claim["metadata"]["name"], "wotlk-mysql-data")
        self.assertEqual(claim["metadata"]["annotations"][PRUNE], "disabled")
        self.assertEqual(claim["spec"], {
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": "20Gi"}},
            "storageClassName": storage_class["metadata"]["name"],
            "volumeMode": "Filesystem",
        })
        self.assertEqual(storage_class["kind"], "StorageClass")
        self.assertEqual(storage_class["provisioner"], "driver.longhorn.io")
        self.assertEqual(storage_class["reclaimPolicy"], "Retain")
        self.assertEqual(storage_class["volumeBindingMode"], "Immediate")
        parameters = storage_class["parameters"]
        for key, value in {
            "backupTargetName": "default", "dataEngine": "v1", "fsType": "ext4",
            "numberOfReplicas": "3", "replicaSoftAntiAffinity": "disabled",
        }.items():
            self.assertEqual(parameters[key], value, key)
        self.assertFalse(parameters.get("fromBackup"))

    def test_source_claim_stays_mounted_and_keeps_its_existing_binding(self):
        source, = documents(f"{APP}/mariadb-pvc.yaml")
        self.assertEqual(source["metadata"]["annotations"][PRUNE], "disabled")
        self.assertEqual(source["spec"], {
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": "80Gi"}},
            "storageClassName": "longhorn",
        })
        mysql, = documents(f"{APP}/mariadb-statefulset.yaml")
        volumes = mysql["spec"]["template"]["spec"]["volumes"]
        self.assertEqual([v["persistentVolumeClaim"]["claimName"]
                          for v in volumes if "persistentVolumeClaim" in v],
                         ["wotlk-mariadb-data"])
        self.assertEqual(source["metadata"]["name"], "wotlk-mariadb-data")

    def test_source_pv_manifest_only_manages_retention(self):
        pv, = documents(f"{STAGING}/source-pv-retention.yaml")
        self.assertEqual(pv["kind"], "PersistentVolume")
        self.assertEqual(pv["metadata"]["name"], "pvc-dbd384d3-426c-462c-bcba-4f6065a9ff9e")
        self.assertEqual(pv["metadata"]["annotations"], {PRUNE: "disabled", SSA: "Merge"})
        self.assertEqual(pv["spec"], {"persistentVolumeReclaimPolicy": "Retain"})

    def test_staging_waits_for_source_claim_protection_and_disk_tags(self):
        root, = documents("clusters/home/kustomization.yaml")
        self.assertIn(STAGING_FLUX, root["resources"])
        staging, = documents(f"clusters/home/{STAGING_FLUX}")
        self.assertEqual(staging["spec"]["path"], f"./{STAGING}")
        self.assertCountEqual(staging["spec"]["dependsOn"], [
            {"name": "apps-wotlk"}, {"name": "longhorn-node-disks"},
        ])
        self.assertTrue(staging["spec"]["wait"])
        resources, = documents(f"{STAGING}/kustomization.yaml")
        self.assertEqual(resources["namespace"], "wotlk")
        self.assertCountEqual(resources["resources"], ["source-pv-retention.yaml", "storage.yaml"])

    def test_selector_uses_schedulable_disks_on_distinct_nodes(self):
        storage_class, _ = documents(f"{STAGING}/storage.yaml")
        tag = storage_class["parameters"]["diskSelector"]
        layout, = documents("infra/longhorn-node-disks/kustomization.yaml")
        eligible_nodes = set()
        for path in layout["resources"]:
            node, = documents(f"infra/longhorn-node-disks/{path}")
            name = node["metadata"]["name"]
            for disk in node["spec"]["disks"].values():
                if tag in disk.get("tags", []):
                    with self.subTest(node=name, disk=disk["path"]):
                        self.assertTrue(node["spec"].get("allowScheduling", True))
                        self.assertTrue(disk["allowScheduling"])
                        self.assertFalse(disk.get("evictionRequested", False))
                        self.assertEqual(disk["diskType"], "filesystem")
                    eligible_nodes.add(name)
        self.assertNotIn("metal5", eligible_nodes)
        self.assertGreaterEqual(len(eligible_nodes), 4)  # A spare distinct node for rebuilds.

    def test_storage_safeguards_and_backup_suspensions(self):
        settings = {doc["metadata"]["name"]: doc["value"]
                    for doc in documents("infra/longhorn/settings.yaml")}
        for name, expected in {
            "storage-minimal-available-percentage": "25",
            "storage-over-provisioning-percentage": "100",
            "concurrent-replica-rebuild-per-node-limit": "1",
            "allow-volume-creation-with-degraded-availability": "false",
        }.items():
            self.assertEqual(settings[name], expected)
        for path in ("weekly-system-backup.yaml", "weekly-backup-retention.yaml"):
            cronjob, = [doc for doc in documents(f"infra/longhorn/{path}")
                        if doc["kind"] == "CronJob"]
            self.assertIs(cronjob["spec"]["suspend"], True)
