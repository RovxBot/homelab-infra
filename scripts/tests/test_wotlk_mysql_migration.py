"""No Kubernetes or database access. Exercise the operator state machine offline."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from scripts import wotlk_mysql_migration as m


TABLES = [f"{db}\tt\tInnoDB" for db in m.SCHEMAS]
SQL = "".join(f"USE `{db}`;\nCREATE TABLE `t` (id int);\n" for db in m.SCHEMAS)
FOOTER = "-- Dump completed on 2026-12-12\n"
ACCOUNT = {"grants": {"wow@%": ["GRANT SELECT ON *.* TO `wow`@`%`"]},
           "create": "CREATE USER fake PRIVATE_AUTH"}
IDS = [["s", "source"], ["t", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"]]


def emit(data, rc=0):
    return [sys.executable, "-c", f"import sys;sys.stdout.write({data!r});sys.exit({rc})"]


class Workflow(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name) / "backup"
        self.args = SimpleNamespace(directory=self.folder, context="home", writers_confirmed=True,
                                    approve_import=m.NEW)
        self.db = Mock(target=m.STAGING + "-abc")
        self.db.inspect.return_value = IDS, ACCOUNT, {"allocated_app_bytes": 1}
        self.db.position.return_value = ["bin", "10"]
        self.db.inventory.return_value = {"tables": TABLES, "ddl": ["acore_auth\tCREATE DATABASE `acore_auth`"]}
        self.db.remote.return_value = emit(SQL + FOOTER)
        self.db.client.return_value = [sys.executable, "-c", """
import sys,re
payload=""
for line in sys.stdin:
    payload+=line
    if line.strip()=="SELECT 1;":
        print(1,flush=True)
        break
payload+=sys.stdin.read()
assert 'PREPARE gated' in payload and '@@skip_networking=1' in payload
assert 'information_schema.schemata' in payload and 'ALTER USER' in payload
print(re.findall("SELECT '([a-f0-9]{32})'",payload)[-1])
"""]
        mock = patch.object(m, "Cluster", return_value=self.db)
        mock.start()
        self.addCleanup(mock.stop)
        self.stage("preflight")
        self.args.grants_sha256 = m.digest(self.folder / "grants.json")

    def stage(self, stage):
        self.args.stage = stage
        result = m.migrate(self.args)
        if stage == "export":
            self.args.export_sha256 = result["export_sha256"]
        return result

    def test_acceptance_is_sanitized_and_cannot_cut_over(self):
        self.stage("export")
        self.stage("import")
        report = self.stage("verify")
        self.assertFalse(report["cutover_authorized"])
        for value in ("PRIVATE_AUTH", "wow", "GRANT", IDS[1][1]):
            self.assertNotIn(value, json.dumps(report))
        for p in self.folder.iterdir():
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.db.inventory.call_args.args, (self.db.target,))
        self.assertTrue(self.db.inventory.call_args.kwargs["check"])

    def test_writer_attestation_required(self):
        self.args.writers_confirmed = False
        with self.assertRaises(m.Stop):
            self.stage("export")
        self.db.remote.assert_not_called()

    def test_position_change_invalidates_export(self):
        self.db.position.side_effect = [["a", "1"], ["a", "2"]]
        with self.assertRaises(m.Stop):
            self.stage("export")
        self.assertFalse((self.folder / "export.json").exists())

    def test_transport_failure_even_with_footer(self):
        self.db.remote.return_value = emit(SQL + FOOTER, 9)
        with self.assertRaises(m.Stop):
            self.stage("export")
        self.assertFalse((self.folder / "export.json").exists())

    def test_silent_partial_capture(self):
        for partial in (SQL, SQL.replace("CREATE TABLE", "-- missing") + FOOTER):
            path = self.folder / "incomplete.gz"
            with self.assertRaises(m.Stop):
                m.capture(emit(partial), path, {"tables": TABLES})
            path.unlink()

    def test_corruption_prevents_import(self):
        self.stage("export")
        archive = self.folder / "schemas.sql.gz"
        archive.write_bytes(archive.read_bytes()[:-5])
        with self.assertRaises(m.Stop):
            self.stage("import")
        with self.assertRaises(EOFError):
            m.validate(archive, {"tables": TABLES})
        self.db.client.assert_not_called()

    def test_wrong_approval_and_changed_pod(self):
        self.stage("export")
        self.args.approve_import = m.OLD
        with self.assertRaises(m.Stop):
            self.stage("import")
        self.args.approve_import = m.NEW
        self.db.inspect.return_value = IDS[::-1], ACCOUNT, {}
        with self.assertRaises(m.Stop):
            self.stage("import")
        self.db.client.assert_not_called()

    def test_source_cannot_be_import_target(self):
        self.stage("export")
        self.db.target = m.SOURCE
        with self.assertRaises(m.Stop):
            self.stage("import")
        self.db.client.assert_not_called()

    def test_missing_ack_blocks_retry_and_verification(self):
        self.stage("export")
        self.db.client.return_value = [sys.executable, "-c", "import sys;print(1,flush=True);sys.stdin.read()"]
        for stage in ("import", "import", "verify"):
            with self.assertRaises((m.Stop, FileNotFoundError)):
                self.stage(stage)
        self.db.client.assert_called_once()
        self.assertTrue((self.folder / "import.started").exists())
        self.assertFalse((self.folder / "import.complete").exists())

    def test_resumed_writes_or_drift_block_acceptance(self):
        self.stage("export")
        self.stage("import")
        self.db.position.return_value = ["bin", "11"]
        with self.assertRaises(m.Stop):
            self.stage("verify")
        self.db.position.return_value = ["bin", "10"]
        self.db.inventory.return_value = {"tables": TABLES[:-1]}
        with self.assertRaises(m.Stop):
            self.stage("verify")
        self.assertFalse((self.folder / "acceptance.json").exists())

    def test_diagnostics_do_not_leak_raw_errors(self):
        output = io.StringIO()
        with patch.object(m, "migrate", side_effect=ValueError("PRIVATE_AUTH")), \
             patch.object(sys, "argv", ["tool", "preflight", "new", "--context", "home"]), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(output), \
             self.assertRaises(SystemExit) as exit_status:
            m.main()
        self.assertNotIn("PRIVATE_AUTH", output.getvalue() + str(exit_status.exception))


class Recovery(unittest.TestCase):
    def setUp(self):
        self.now = m.datetime(2026, 12, 12, tzinfo=m.timezone.utc)
        self.name = "system-backup-synthetic"
        self.backup = dict(state="Completed", volumeName=m.OLD, progress=100, url="synthetic",
                           snapshotName=self.name, snapshotCreatedAt="2026-12-11T00:00:00Z",
                           backupCreatedAt="2026-12-11T00:05:00Z")
        self.archive = dict(state="Ready", createdAt="2026-12-11T00:10:00Z")
        self.engine = {}
        self.resources = {
            "jobs": [],
            "engines.longhorn.io": [dict(status=self.engine)],
            "backups.longhorn.io": [dict(metadata=dict(name=self.name), status=self.backup)],
            "systembackups.longhorn.io": [dict(metadata=dict(creationTimestamp="2026-12-10T23:59:00Z"),
                                              spec=dict(volumeBackupPolicy="always"), status=self.archive)]
        }

    def check(self):
        def get(resource, _, namespace):
            self.assertEqual(namespace, m.LH)
            return dict(items=self.resources[resource])
        return m.recovery(get, self.name, self.now)

    def test_exact_24_hours_passes_without_staging_backup(self):
        self.check()
        self.now += m.timedelta(seconds=1)
        with self.assertRaisesRegex(m.Stop, "24-hour"):
            self.check()
        self.now -= m.timedelta(days=2)
        with self.assertRaisesRegex(m.Stop, "24-hour"):
            self.check()

    def test_wrong_archive_or_snapshot(self):
        for obj, key, value in [(self.archive, "state", "Error"),
                                (self.archive, "createdAt", "2026-12-11T00:04:59Z"),
                                (self.backup, "snapshotName", "different"),
                                (self.backup, "volumeName", m.NEW)]:
            with patch.dict(obj, {key: value}), self.assertRaises(m.Stop):
                self.check()
        self.resources["systembackups.longhorn.io"] *= 2
        with self.assertRaises(m.Stop):
            self.check()

    def test_job_and_transfer_conflicts(self):
        for changed in [dict(backupStatus={"v": dict(state="in_progress")}),
                        dict(restoreStatus={"v": dict(isRestoring=True)})]:
            with patch.dict(self.engine, changed), self.assertRaises(m.Stop):
                self.check()
        with patch.dict(self.backup, state="InProgress"), self.assertRaises(m.Stop):
            self.check()
        self.resources["jobs"].append(dict(status=dict(active=1)))
        with self.assertRaises(m.Stop):
            self.check()

    def test_original_uid_and_prune(self):
        annotations = {"kustomize.toolkit.fluxcd.io/prune": "disabled"}
        meta = dict(uid="d9b73256-cbd9-4221-845d-2cbb69a551c8", annotations=annotations)
        m.source_retention(dict(metadata=meta))
        with patch.dict(meta, uid="changed"), self.assertRaises(m.Stop):
            m.source_retention(dict(metadata=meta))
        with patch.dict(annotations, {next(iter(annotations)): "enabled"}), self.assertRaises(m.Stop):
            m.source_retention(dict(metadata=meta))


class Isolation(unittest.TestCase):
    def setUp(self):
        self.db = object.__new__(m.Cluster)
        self.db.cmd = ["kubectl"]
        self.pod = dict(metadata=dict(name="stage", uid="pod-1"), status=dict(podIP="10.0.0.1"),
                        spec=dict(nodeName="metal8"))
        self.owner = dict(kind="Pod", name="stage", uid="pod-1")
        self.cep = dict(metadata=dict(uid="cep-1", ownerReferences=[self.owner]),
                        status=dict(id=32, identity=dict(id=42), state="ready"))
        self.db.get = Mock(return_value=self.cep)
        self.endpoint = dict(id=32, status=dict(identity=dict(id=42), state="ready",
                             networking=dict(addressing=[dict(ipv4="10.0.0.1")]),
                             policy=dict(spec={"policy-revision": 7}, realized={"policy-revision": 7})))
        self.endpoint["status"]["external-identifiers"] = {"pod-name": "wotlk/stage"}
        self.table = "Deny Ingress 0 ANY NONE 0 0\nDeny Egress 0 ANY NONE 0 0"

    def check(self):
        agent = dict(items=[dict(metadata=dict(name="agent"))])
        endpoint = json.dumps([self.endpoint])
        with patch.object(m, "run", side_effect=[json.dumps(agent), endpoint, self.table, endpoint]) as call:
            self.db.isolation(self.pod)
            self.assertIn("spec.nodeName=metal8", call.call_args_list[0].args[0])
            self.assertEqual(call.call_args_list[2].args[0][-5:], ["bpf", "policy", "get", "32", "-n"])

    def test_exact_endpoint_both_directions_and_live_revision(self):
        self.check()
        for obj, key, value in [(self.owner, "uid", "recreated"),
                                (self.cep["status"], "id", 10),
                                (self.cep["status"]["identity"], "id", 11),
                                (self.endpoint["status"]["policy"]["spec"], "policy-revision", 8),
                                (self.pod["status"], "podIP", "10.0.0.2")]:
            with patch.dict(obj, {key: value}), self.assertRaises(m.Stop):
                self.check()
        for bad in ["Allow Egress 0 ANY", "Deny Egress 1 ANY", "Deny Egress 0 TCP"]:
            with patch.object(self, "table", self.table.replace("Deny Egress 0 ANY", bad)), self.assertRaises(m.Stop):
                self.check()

    def test_stale_sample(self):
        with patch.object(m.time, "monotonic", side_effect=[0, 61]), self.assertRaises(m.Stop):
            self.check()

    def test_x_plugin_gate(self):
        self.db.sql = Mock(side_effect=[f"{IDS[1][1]}\t8.0.46\t1\t/var/lib/mysql/\t3221225472\tOFF\t1\t86400",
                                        "0", "0", "0"])
        with self.assertRaisesRegex(m.Stop, "X Plugin"):
            self.db.server("target", True, True)
        self.assertIn("mysqlx", self.db.sql.call_args.args[1])

    def test_bounded_errors_are_redacted(self):
        with patch.object(m.sp, "run", side_effect=m.sp.TimeoutExpired(["PRIVATE_AUTH"], 1)):
            with self.assertRaisesRegex(m.Stop, "timed out") as error:
                m.run(["kubectl"], b"PRIVATE_AUTH")
            self.assertNotIn("PRIVATE_AUTH", str(error.exception))
        with patch.object(m.sp, "run", return_value=Mock(returncode=1, stderr=b"ERROR 1045 PRIVATE_AUTH")):
            with self.assertRaisesRegex(m.Stop, "MySQL 1045") as error:
                m.run(["kubectl"], b"PRIVATE_AUTH")
            self.assertNotIn("PRIVATE_AUTH", str(error.exception))
        with self.assertRaisesRegex(m.Stop, "timed out"):
            with m.stream([sys.executable, "-c", "import time;time.sleep(30)"], "import", deadline=.1) as proc:
                proc.stdout.read()
        self.assertIsNotNone(proc.poll())


class Guards(unittest.TestCase):
    def test_lock_covers_all_schemas_and_objects(self):
        self.assertIn("--lock-all-tables", m.DUMP)
        self.assertFalse({"--force", "--single-transaction", "--all-databases"} & set(m.DUMP))
        self.assertTrue({"--events", "--routines", "--triggers"} <= set(m.DUMP))
        self.assertEqual(m.DUMP[m.DUMP.index("--databases")+1:], m.SCHEMAS)

    def test_staging_mount_cannot_use_old_claim_or_wrong_subdirectory(self):
        data = dict(name="data", mountPath="/var/lib/mysql", subPath="mysql")
        claim = dict(claimName="wotlk-mysql-data")
        container = dict(name="mysql", image=m.IMAGE, args=["--skip-networking", "--mysqlx=0"],
                         volumeMounts=[data, dict(name="config", mountPath="/etc/mysql/conf.d")])
        pod = dict(metadata=dict(name=m.STAGING + "-test", labels={m.LABEL: "restore"}),
                   status=dict(containerStatuses=[dict(name="mysql", ready=True)]),
                   spec=dict(containers=[container], volumes=[
                       dict(name="data", persistentVolumeClaim=claim),
                       dict(name="config", configMap=dict(name="wotlk-mariadb-config"))]))
        self.assertEqual(m.mount(pod, True), claim["claimName"])
        data["subPath"] = ""
        with self.assertRaises(m.Stop):
            m.mount(pod, True)
        data["subPath"] = "mysql"
        claim["claimName"] = "wotlk-mariadb-data"
        with self.assertRaises(m.Stop):
            m.mount(pod, True)

    def test_nonempty_destination_rejected_before_stream(self):
        db = object.__new__(m.Cluster)
        db.get = Mock()
        db.isolation = Mock()
        db.sql = Mock(side_effect=["123", "\n".join(m.SYSTEM.union(m.SCHEMAS)),
                                   "\n".join(m.SYSTEM.union({"partial_restore"}))])
        db.server = Mock(return_value=("uuid", 0, 10 * m.GIB))
        db.account = Mock()
        pods = [dict(metadata=dict(name=n, uid=n)) for n in [m.SOURCE, m.STAGING + "-test"]]
        with patch.object(m, "workloads", return_value=(*pods, {})), patch.object(m, "mount"), \
             patch.object(m, "storage", return_value={}), self.assertRaisesRegex(m.Stop, "nonempty"):
            db.inspect(True)

    def test_writer_init_pods_jobs_and_weekly_restart_block_capture(self):
        def obj(n, **spec):
            return dict(metadata=dict(name=n, uid=n), spec=spec, status=dict(phase="Running"))
        src, dst = obj(m.SOURCE), obj(m.STAGING + "-test")
        dst["metadata"]["labels"] = {m.LABEL: "restore"}
        dst["status"]["podIP"] = "staging"
        resources = {
            "pods": dict(items=[src, dst]),
            "deployments": dict(items=[obj(w, replicas=int(w == m.STAGING)) for w in m.WRITERS | {m.STAGING}]),
            "ciliumnetworkpolicies.cilium.io": dict(spec=dict(
                endpointSelector=dict(matchLabels={m.LABEL: "restore"}),
                ingressDeny=[dict(fromEntities=["all"])], egressDeny=[dict(toEntities=["all"])])),
            "endpointslices": dict(items=[dict(metadata=dict(labels={
                "kubernetes.io/service-name": "wotlk-mariadb"}),
                endpoints=[dict(targetRef=dict(name=m.SOURCE), addresses=["source"])]),
                dict(endpoints=None), dict(endpoints=[])]),
            "cronjobs": dict(items=[obj(n, suspend=True) for n in m.SCHEDULES]),
            "cronjob": obj("backup", suspend=True),
            "backuptargets.longhorn.io": dict(status=dict(available=True),
                spec=dict(backupTargetURL="s3://cooked-k8s@us-east-005/longhorn")),
            "jobs": dict(items=[]),
        }

        def get(resource, *_):
            return resources.get(resource)

        with patch.object(m, "controller", return_value=dict(name="rs")), patch.object(m, "bound"):
            m.workloads(get, True)
            with patch.dict(resources["endpointslices"]["items"][0], endpoints=None), \
                    self.assertRaisesRegex(m.Stop, "unexpected production endpoints"):
                m.workloads(get, True)
            for key in ["pods", "jobs"]:
                resources[key]["items"].append(obj("db-import"))
                with self.assertRaises(m.Stop):
                    m.workloads(get, True)
                resources[key]["items"].pop()
            weekly, = resources["cronjobs"]["items"]
            self.assertEqual(m.name(weekly), "wotlk-weekly-restart")
            resources["cronjobs"]["items"].append(obj("unexpected-job", suspend=True))
            with self.assertRaisesRegex(m.Stop, "schedule inventory changed"):
                m.workloads(get, False)
            resources["cronjobs"]["items"].pop()
            weekly["spec"]["suspend"] = False
            with self.assertRaises(m.Stop):
                m.workloads(get, True)
            self.assertEqual(m.workloads(get, False)[2]["enabled_schedules"], [m.name(weekly)])

    def test_grants_and_auth_stay_separate(self):
        db = object.__new__(m.Cluster)
        db.sql = Mock(side_effect=["root@%\nroot@localhost\nwow@%", "wow@%", "root1", "root2",
                                   "GRANT USAGE ON *.* TO `wow`@`%`", "AB" * 70,
                                   "CREATE USER ... REQUIRE NONE ACCOUNT UNLOCK PASSWORD REQUIRE CURRENT DEFAULT"])
        account = db.account("test")
        self.assertNotIn("AB" * 70, str(account["grants"]))
        self.assertIn("0x" + "AB" * 70, account["create"])
        self.assertIn("PASSWORD REQUIRE CURRENT DEFAULT", account["create"])

    def test_retention_replication_and_disk_gates(self):
        ref = dict(name="claim", uid="uid", namespace="wotlk")
        pvc = dict(metadata=dict(ref, annotations={"kustomize.toolkit.fluxcd.io/prune": "disabled"}),
                   spec=dict(volumeName=m.NEW), status=dict(phase="Bound", capacity=dict(storage="20Gi")))
        pv = dict(metadata={}, status=dict(phase="Bound"), spec=dict(
            claimRef=ref, persistentVolumeReclaimPolicy="Retain",
            csi=dict(driver="driver.longhorn.io", volumeHandle=m.NEW)))
        volume = dict(metadata={}, status=dict(state="attached", robustness="healthy",
                      currentNodeID="worker", actualSize="123"), spec=dict(dataEngine="v1",
                      numberOfReplicas=3, size=20*m.GIB, backupTargetName="default"))
        modes = dict.fromkeys(["metal0", "metal6", "metal7"], "RW")
        engine = dict(spec=dict(volumeName=m.NEW, active=True),
                      status=dict(currentState="running", replicaModeMap=modes))
        disk = dict(diskUUID="disk", storageAvailable=50*m.GIB, storageMaximum=100*m.GIB,
                    conditions=[dict(type="Ready", status="True")])

        def get(resource, obj, *_):
            replica = dict(status=dict(currentState="running"), spec=dict(volumeName=m.NEW,
                           nodeID=obj, diskID="disk", active=True, healthyAt="ok"))
            return {"pvc": pvc, "pv": pv, "volumes.longhorn.io": volume,
                    "engines.longhorn.io": dict(items=[engine]), "replicas.longhorn.io": replica,
                    "nodes.longhorn.io": dict(status=dict(diskStatus=dict(d=disk)))}[resource]

        with patch.object(m, "mount", return_value="claim"):
            args = get, dict(spec=dict(nodeName="worker")), True, 10*m.GIB
            self.assertEqual(m.storage(*args)["rw_replicas"], 3)
            for obj, key, bad in [(pv["spec"], "persistentVolumeReclaimPolicy", "Delete"),
                                  (modes, "metal6", "WO"),
                                  (disk, "storageAvailable", 30*m.GIB),
                                  (engine["status"], "rebuildStatus", {"r": "active"})]:
                old = obj.get(key)
                obj[key] = bad
                with self.assertRaises(m.Stop):
                    m.storage(*args)
                obj[key] = old

    def test_context_mismatch(self):
        with patch.object(m, "run", return_value="another"), self.assertRaises(m.Stop):
            m.Cluster("home")

    def test_session_and_network_gates(self):
        db = object.__new__(m.Cluster)
        for isolated, connections in [(0, "0"), (1, "1")]:
            db.sql = Mock(side_effect=[f"{IDS[1][1]}\t8.0.46\t{isolated}\t/var/lib/mysql/\t3221225472\tOFF\t1\t86400",
                                       connections])
            with self.assertRaises(m.Stop):
                db.server("target", True, True)


if __name__ == "__main__":
    unittest.main()
