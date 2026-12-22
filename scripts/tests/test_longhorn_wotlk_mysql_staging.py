"""Guard the additive storage and isolated workload for WotLK MySQL staging."""

from pathlib import Path
import unittest
from unittest.mock import patch

import yaml

from scripts import wotlk_mysql_benchmark as benchmark


ROOT = Path(__file__).resolve().parents[2]
APP = "apps/wotlk"
STAGING = f"{APP}/mysql-staging"
STAGING_FLUX = "apps/wotlk-mysql-staging-kustomization.yaml"
STAGING_SELECTOR = {"homelab.cooked.beer/wotlk-mysql-staging": "restore"}
PRUNE = "kustomize.toolkit.fluxcd.io/prune"
SSA = "kustomize.toolkit.fluxcd.io/ssa"


def documents(path):
    return list(yaml.safe_load_all((ROOT / path).read_text()))


class BenchmarkTests(unittest.TestCase):
    def test_refuses_production_and_unprovisioned_claim_names_before_any_reads(self):
        for name in ("wotlk-mysql-data", "wotlk-mariadb-data", "wotlk-mysql-staging-unprovisioned"):
            with self.assertRaises(benchmark.Stop):
                benchmark.verify_binding(self.fail, name, "test-uid")

    def test_commit_metrics_require_all_distinct_events_per_connection(self):
        result = benchmark.commit(["11\t1000000000\n15\t3000000000", "11\t2000000000\n15\t6000000000"], 4)
        self.assertEqual(result, {"count": 4, "avg_ms": 3, "p95_ms": 6, "p99_ms": 6})
        for bad in ("11\t1000000000", "11\t1000000000\n11\t3000000000"):
            with self.assertRaises(benchmark.Stop):
                benchmark.commit([bad], 2)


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

    def test_retired_source_claim_is_not_in_production(self):
        self.assertFalse((ROOT / APP / "mariadb-pvc.yaml").exists())
        layout, = documents(f"{APP}/kustomization.yaml")
        self.assertNotIn("mariadb-pvc.yaml", layout["resources"])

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

    def test_retired_source_pv_is_not_managed_by_staging(self):
        self.assertFalse((ROOT / STAGING / "source-pv-retention.yaml").exists())
        layout, = documents(f"{STAGING}/kustomization.yaml")
        self.assertNotIn("source-pv-retention.yaml", layout["resources"])

    def test_staging_waits_for_production_and_disk_tags(self):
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
            "storage.yaml", "mysql.yaml", "config.yaml", "networkpolicy.yaml",
        ])

    def test_restore_deployment_is_scaled_down_and_cannot_mount_production_claim(self):
        workload, = documents(f"{STAGING}/mysql.yaml")
        self.assertEqual(workload["kind"], "Deployment")
        spec = workload["spec"]
        self.assertEqual(spec["replicas"], 0)
        self.assertEqual(spec["revisionHistoryLimit"], 0)
        self.assertEqual(spec["strategy"], {"type": "Recreate"})
        pod = spec["template"]["spec"]
        self.assertEqual(pod["volumes"], [
            {"name": "config", "configMap": {"name": "wotlk-mysql-staging-config"}},
            {"name": "data", "persistentVolumeClaim": {"claimName": "wotlk-mysql-staging-unprovisioned"}},
        ])
        staging_config, = documents(f"{STAGING}/config.yaml")
        self.assertEqual(staging_config["metadata"]["name"], pod["volumes"][0]["configMap"]["name"])
        _, production_claim = documents(f"{STAGING}/storage.yaml")
        self.assertNotEqual(production_claim["metadata"]["name"],
                            pod["volumes"][1]["persistentVolumeClaim"]["claimName"])
        mysql, = pod["containers"]
        self.assertNotIn("MYSQL_ROOT_HOST", {env["name"] for env in mysql["env"]})
        for gate in ("test -s auto.cnf", "test -s ibdata1", "test -d mysql",
                     "--skip-networking", "--mysqlx=0", "--event-scheduler=DISABLED", "--skip-replica-start"):
            self.assertIn(gate, mysql["args"][0])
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
        for key in ("image", "resources", "readinessProbe", "livenessProbe"):
            self.assertEqual(mysql[key], production[key], key)
        self.assertEqual(mysql["env"], [env for env in production["env"] if "valueFrom" in env])
        config, = documents(f"{STAGING}/config.yaml")
        for setting in ("innodb_buffer_pool_size = 3G", "innodb_flush_log_at_trx_commit = 1",
                        "sync_binlog = 1", "innodb_doublewrite = ON", "log_bin = binlog"):
            self.assertIn(setting, config["data"]["zz-staging.cnf"].splitlines())
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertFalse(pod.get("hostNetwork"))
        self.assertFalse(mysql.get("ports"))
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

    def test_storage_safeguards_and_separate_backup_schedules(self):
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
            self.assertIs(cronjob["spec"]["suspend"], path == "weekly-backup-retention.yaml")
            if path == "weekly-system-backup.yaml":
                self.assertEqual(cronjob["spec"]["startingDeadlineSeconds"], 900)


class DisposableRestoreTests(unittest.TestCase):
    def setUp(self):
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.pop, 0)
        from wotlk_b2_restore import NEW, render

        self.render = render
        self.run_name = "wotlk-b2-2498-20261213t000000z-abcdef000000"
        self.url = f"s3://cooked-k8s@us-east-005/longhorn?volume={NEW}&backup=b"
        captured = "2026-12-13T00:05:24Z"
        self.backup_status = dict(state="Completed", progress=100, volumeName=NEW, volumeSize=str(20 << 30),
                                  snapshotName="s", snapshotCreatedAt="2026-12-13T00:05:27Z",
                                  backupCreatedAt="2026-12-13T01:08:52Z", url=self.url)
        self.backup = dict(metadata=dict(name="b", uid="bid", namespace="longhorn-system",
                                         labels={"backup-volume": NEW, "backup-target": "default"}),
                           spec=dict(snapshotName="s", backupMode="full"), status=self.backup_status)
        self.snapshot = dict(metadata=dict(name="s", uid="sid", namespace="longhorn-system"),
                             spec=dict(volume=NEW), status=dict(readyToUse=True, creationTime=captured))
        self.engine_snapshot = dict(name="s", created=captured, removed=False)
        self.engine = dict(metadata=dict(namespace="longhorn-system"), spec=dict(active=True, volumeName=NEW),
                           status=dict(currentState="running", replicaModeMap=dict(a="RW", b="RW", c="RW"),
                                       snapshots={"s": self.engine_snapshot}))
        self.engines = dict(items=[self.engine])
        self.capture = dict(sourceVolume=NEW, snapshotName="s", captureTime=captured,
                            lockAcquiredAt="2026-12-13T00:05:22Z", lockReleasedAt="2026-12-13T00:05:26Z")

    def render_restore(self, run=None, snapshot_uid="sid"):
        return self.render(run or self.run_name, self.backup, self.snapshot, "bid", snapshot_uid,
                           self.engines, self.capture)

    def test_private_restore_with_observed_timestamp_sequence(self):
        objects = self.render_restore()
        labels = objects["policy"]["spec"]["endpointSelector"]["matchLabels"]
        for obj in objects.values():
            self.assertEqual(obj["metadata"]["labels"], labels)
            self.assertNotIn("annotations", obj["metadata"])
        self.assertEqual(objects["sc"]["parameters"]["fromBackup"], self.url)
        self.assertEqual(objects["pvc"]["spec"]["storageClassName"], self.run_name)
        self.assertNotIn("volumes", objects["probe"]["spec"])
        verifier = objects["verifier"]["spec"]
        self.assertEqual(verifier["volumes"][1]["persistentVolumeClaim"]["claimName"], self.run_name)
        mysql, = verifier["containers"]
        self.assertEqual(len(mysql["env"]), 3)
        self.assertNotIn("startupProbe", mysql)
        self.assertIn("--skip-networking", mysql["args"][0])
        for wrong in ("wotlk-mysql-data", "../bad"):
            with self.assertRaises(ValueError):
                self.render_restore(run=wrong)
        with self.assertRaises(ValueError):
            self.render_restore(snapshot_uid="changed")
        self.snapshot["status"]["readyToUse"] = False
        with self.assertRaises(ValueError):
            self.render_restore()

    def test_equal_backup_instants_are_allowed(self):
        self.backup_status.update(snapshotCreatedAt="2026-12-13T00:05:24.000+00:00",
                                  backupCreatedAt="2026-12-13T00:05:24Z")
        self.render_restore()

    def test_rejects_invalid_timestamp_order(self):
        for record, field, value in (
            (self.capture, "lockAcquiredAt", "2026-12-13T00:05:24.000000001Z"),
            (self.capture, "lockReleasedAt", "2026-12-13T00:05:24Z"),
            (self.backup_status, "snapshotCreatedAt", "2026-12-13T00:05:23.999999999Z"),
            (self.backup_status, "backupCreatedAt", "2026-12-13T00:05:26.999999999Z"),
        ):
            with self.subTest(field=field), patch.dict(record, {field: value}):
                with self.assertRaisesRegex(ValueError, "quiescence window|timestamp order"):
                    self.render_restore()

    def test_rejects_capture_identity_or_state_drift(self):
        for label, record, updates in (
            ("receipt snapshot", self.capture, {"snapshotName": "other"}),
            ("receipt volume", self.capture, {"sourceVolume": "other"}),
            ("requested snapshot", self.backup["spec"], {"snapshotName": "other"}),
            ("backup mode", self.backup["spec"], {"backupMode": "incremental"}),
            ("recorded snapshot", self.backup_status, {"snapshotName": "other"}),
            ("Snapshot CR", self.snapshot["metadata"], {"name": "other"}),
            ("snapshot volume", self.snapshot["spec"], {"volume": "other"}),
            ("engine source", self.engine["spec"], {"volumeName": "other"}),
            ("engine snapshot", self.engine_snapshot, {"name": "other"}),
            ("removed snapshot", self.engine_snapshot, {"removed": True}),
            ("replica modes", self.engine["status"], {"replicaModeMap": {"a": "RW", "b": "RW", "c": "WO"}}),
        ):
            with self.subTest(label=label), patch.dict(record, updates):
                with self.assertRaises(ValueError):
                    self.render_restore()
        for record, field in ((self.capture, "captureTime"), (self.snapshot["status"], "creationTime"),
                              (self.engine_snapshot, "created")):
            with self.subTest(field=field), patch.dict(record, {field: "2026-12-13T00:05:25Z"}):
                with self.assertRaisesRegex(ValueError, "capture timestamp mismatch"):
                    self.render_restore()

    def test_rejects_missing_evidence(self):
        for record, field in (
            (self.engines, "items"), (self.engine["status"], "snapshots"),
            (self.capture, "captureTime"), (self.capture, "lockAcquiredAt"), (self.capture, "lockReleasedAt"),
            (self.snapshot["status"], "creationTime"), (self.engine_snapshot, "created"),
            (self.backup_status, "snapshotCreatedAt"), (self.backup_status, "backupCreatedAt"),
        ):
            with self.subTest(field=field), patch.dict(record):
                del record[field]
                with self.assertRaises(ValueError):
                    self.render_restore()

    def test_rejects_malformed_timestamps(self):
        for value in ("2026-12-13T01:08:52", "2026-12-13T01:08:52+01:00",
                      "2026-02-30T01:08:52Z", "2026-12-13T01:08:52.1234567890Z", 42):
            with self.subTest(value=value), patch.dict(self.backup_status, backupCreatedAt=value):
                with self.assertRaises(ValueError):
                    self.render_restore()

    def test_cli_requires_capture_file_before_writing_manifests(self):
        import json
        import subprocess
        import sys
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, contents in (("backup.json", self.backup), ("snapshot.json", self.snapshot),
                                   ("engines", self.engines)):
                (root / name).write_text(json.dumps(contents))
            args = [sys.executable, str(ROOT / "scripts/wotlk_b2_restore.py"), directory,
                    self.run_name, "bid", "sid"]
            result = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Restore rendering refused", result.stderr)
            self.assertCountEqual([path.name for path in root.iterdir()], ["backup.json", "snapshot.json", "engines"])

            (root / "capture.json").write_text(json.dumps(self.capture))
            subprocess.run(args, capture_output=True, check=True)
            self.assertEqual(json.loads((root / "sc.json").read_text())["parameters"]["fromBackup"], self.url)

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
