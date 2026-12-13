"""Guard the additive storage and isolated workload for WotLK MySQL staging."""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
APP = "apps/wotlk"
STAGING = f"{APP}/mysql-staging"
STAGING_FLUX = "apps/wotlk-mysql-staging-kustomization.yaml"
STAGING_SELECTOR = {"homelab.cooked.beer/wotlk-mysql-staging": "restore"}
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

    def test_source_claim_stays_in_production_for_rollback(self):
        source, = documents(f"{APP}/mariadb-pvc.yaml")
        self.assertEqual(source["metadata"]["annotations"][PRUNE], "disabled")
        self.assertEqual(source["spec"], {
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": "80Gi"}},
            "storageClassName": "longhorn",
        })
        self.assertEqual(source["metadata"]["name"], "wotlk-mariadb-data")
        layout, = documents(f"{APP}/kustomization.yaml")
        self.assertIn("mariadb-pvc.yaml", layout["resources"])

    def test_production_mounts_only_the_restored_mysql_directory(self):
        mysql, = documents(f"{APP}/mariadb-statefulset.yaml")
        pod = mysql["spec"]["template"]["spec"]
        self.assertEqual([v for v in pod["volumes"] if "persistentVolumeClaim" in v], [
            {"name": "data", "persistentVolumeClaim": {"claimName": "wotlk-mysql-data"}},
        ])
        container, = pod["containers"]
        self.assertIn({"name": "data", "mountPath": "/var/lib/mysql", "subPath": "mysql"},
                      container["volumeMounts"])
        self.assertFalse(container.get("args"))
        self.assertFalse(container.get("command"))
        self.assertEqual(mysql["spec"]["replicas"], 1)
        self.assertEqual(mysql["spec"]["serviceName"], "wotlk-mariadb")
        self.assertEqual(mysql["spec"]["selector"]["matchLabels"], {"app": "wotlk-mariadb"})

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
            {"name": "apps-wotlk"}, {"name": "cilium"}, {"name": "longhorn-node-disks"},
        ])
        self.assertTrue(staging["spec"]["wait"])
        resources, = documents(f"{STAGING}/kustomization.yaml")
        self.assertEqual(resources["namespace"], "wotlk")
        self.assertCountEqual(resources["resources"], [
            "source-pv-retention.yaml", "storage.yaml", "mysql.yaml", "networkpolicy.yaml",
        ])

    def test_restore_deployment_is_scaled_down_and_retains_only_the_replacement_claim(self):
        workload, = documents(f"{STAGING}/mysql.yaml")
        self.assertEqual(workload["kind"], "Deployment")
        spec = workload["spec"]
        self.assertEqual(spec["replicas"], 0)
        self.assertEqual(spec["strategy"], {"type": "Recreate"})
        pod = spec["template"]["spec"]
        self.assertEqual(pod["volumes"], [
            {"name": "config", "configMap": {"name": "wotlk-mariadb-config"}},
            {"name": "data", "persistentVolumeClaim": {"claimName": "wotlk-mysql-data"}},
        ])
        mysql, = pod["containers"]
        self.assertEqual(mysql["volumeMounts"], [
            {"name": "config", "mountPath": "/etc/mysql/conf.d", "readOnly": True},
            {"name": "data", "mountPath": "/var/lib/mysql", "subPath": "mysql"},
        ])

    def test_staging_labels_do_not_match_production_services(self):
        workload, = documents(f"{STAGING}/mysql.yaml")
        spec = workload["spec"]
        labels = spec["template"]["metadata"]["labels"]
        self.assertEqual(spec["selector"]["matchLabels"], STAGING_SELECTOR)
        self.assertLessEqual(STAGING_SELECTOR.items(), labels.items())
        for app in (APP, "apps/grimguzzler-registration"):
            layout, = documents(f"{app}/kustomization.yaml")
            for resource in layout["resources"]:
                for service in documents(f"{app}/{resource}"):
                    if service["kind"] != "Service":
                        continue
                    selector = service["spec"].get("selector")
                    if selector:
                        self.assertFalse(selector.items() <= labels.items(), service["metadata"]["name"])

    def test_staging_deny_policy_matches_only_the_staging_selector(self):
        policy, = documents(f"{STAGING}/networkpolicy.yaml")
        self.assertEqual((policy["apiVersion"], policy["kind"]), ("cilium.io/v2", "CiliumNetworkPolicy"))
        self.assertEqual(policy["spec"], {
            "endpointSelector": {"matchLabels": STAGING_SELECTOR},
            "ingressDeny": [{"fromEntities": ["all"]}],
            "egressDeny": [{"toEntities": ["all"]}],
        })
        source, = documents(f"{APP}/mariadb-statefulset.yaml")
        self.assertFalse(STAGING_SELECTOR.items() <= source["spec"]["template"]["metadata"]["labels"].items())

    def test_staging_reuses_pinned_mysql_with_socket_only_startup(self):
        source, = documents(f"{APP}/mariadb-statefulset.yaml")
        workload, = documents(f"{STAGING}/mysql.yaml")
        pod = workload["spec"]["template"]["spec"]
        mysql, = pod["containers"]
        production, = source["spec"]["template"]["spec"]["containers"]
        self.assertRegex(mysql["image"], r"^mysql:8\.0@sha256:[0-9a-f]{64}$")
        for key in ("image", "env", "resources", "readinessProbe", "livenessProbe"):
            self.assertEqual(mysql[key], production[key], key)
        config, = documents(f"{APP}/mariadb-config-configmap.yaml")
        self.assertRegex(config["data"]["zz-binlog-retention.cnf"], r"(?m)^innodb_buffer_pool_size = 3G$")
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertFalse(pod.get("hostNetwork"))
        self.assertFalse(mysql.get("ports"))
        self.assertEqual(mysql["args"], ["--skip-networking", "--mysqlx=0"])
        startup = mysql["startupProbe"]["exec"]["command"]
        socket_query = production["readinessProbe"]["exec"]["command"]
        self.assertEqual(startup[:2], socket_query[:2])
        self.assertIn('test "$(cat /proc/1/comm)" = mysqld', startup[2])
        self.assertIn(socket_query[2], startup[2])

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


class DisposableRestoreTests(unittest.TestCase):
    def test_private_restore(self):
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.pop, 0)
        from wotlk_b2_restore import NEW, render

        run = "wotlk-b2-2498-20261213t000000z-abcdef000000"
        url = f"s3://cooked-k8s@us-east-005/longhorn?volume={NEW}&backup=b"
        backup = dict(metadata=dict(name="b", uid="bid", namespace="longhorn-system",
                                    labels={"backup-volume": NEW, "backup-target": "default"}),
                      status=dict(state="Completed", progress=100, volumeName=NEW, volumeSize=str(20 << 30),
                                  snapshotName="s", snapshotCreatedAt="now", url=url))
        snap = dict(metadata=dict(name="s", uid="sid", namespace="longhorn-system"),
                    spec=dict(volume=NEW), status=dict(readyToUse=True, creationTime="now"))
        objects = render(run, backup, snap, "bid", "sid")
        labels = objects["policy"]["spec"]["endpointSelector"]["matchLabels"]
        for obj in objects.values():
            self.assertEqual(obj["metadata"]["labels"], labels)
            self.assertNotIn("annotations", obj["metadata"])
        self.assertEqual(objects["sc"]["parameters"]["fromBackup"], url)
        self.assertEqual(objects["pvc"]["spec"]["storageClassName"], run)
        self.assertNotIn("volumes", objects["probe"]["spec"])
        verifier = objects["verifier"]["spec"]
        self.assertEqual(verifier["volumes"][1]["persistentVolumeClaim"]["claimName"], run)
        mysql, = verifier["containers"]
        self.assertEqual(len(mysql["env"]), 3)
        self.assertNotIn("startupProbe", mysql)
        self.assertIn("--skip-networking", mysql["args"][0])
        for wrong in ("wotlk-mysql-data", "../bad"):
            with self.assertRaises(ValueError):
                render(wrong, backup, snap, "bid", "sid")
        with self.assertRaises(ValueError):
            render(run, backup, snap, "bid", "changed")
        snap["status"]["readyToUse"] = False
        with self.assertRaises(ValueError):
            render(run, backup, snap, "bid", "sid")

    def test_removal_preconditions(self):
        import json
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            obj = {"metadata": {"name": "run", "uid": "expected", "resourceVersion": "7",
                                "labels": {"homelab.cooked.beer/b2-run": "run"}}}
            for key in ("pvc.json", "verifier.created", "live"):
                (root / key).write_text(json.dumps(obj))
            command = """source scripts/wotlk-b2-steps.sh
D=$1 RUN=run CLEANUP_RUN=run
k() {
    case "$1" in
        get) cat "$D/live" ;;
        delete) cat "$5" >"$D/sent" ;;
    esac
}
remove_one verifier"""
            args = ["bash", "-c", command, "test", directory]
            subprocess.run(args, cwd=ROOT, check=True)
            sent = root / "sent"
            self.assertEqual(json.loads(sent.read_text())["preconditions"],
                             dict(uid="expected", resourceVersion="7"))
            sent.unlink()
            obj["metadata"]["uid"] = "replacement"
            (root / "live").write_text(json.dumps(obj))
            self.assertNotEqual(subprocess.run(args, cwd=ROOT).returncode, 0)
            self.assertFalse(sent.exists())
