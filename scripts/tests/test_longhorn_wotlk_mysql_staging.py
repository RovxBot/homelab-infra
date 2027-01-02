"""Guard the additive storage and isolated workload for WotLK MySQL staging."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shlex
import sys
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
    def test_static_staging_check_runs_runtime_and_sql_guards_without_benchmark(self):
        args = ["guard", "--context", "test", "--static", "--check-storage", "staging",
                "--claim", benchmark.STATIC_CLAIM, "--claim-uid", "claim-uid",
                "--pod", benchmark.STAGING + "-abc", "--pod-uid", "pod-uid"]
        placement = {"restore_handle": benchmark.STATIC_CLAIM, "image": benchmark.IMAGE}
        output = io.StringIO()
        with patch.object(sys, "argv", args), redirect_stdout(output), \
                patch.object(benchmark.Staging, "verify", autospec=True, return_value=placement) as verify, \
                patch.object(benchmark, "require_server") as server, \
                patch.object(benchmark, "benchmark") as run_benchmark:
            benchmark.main()
            verify.assert_called_once()
            target, = verify.call_args.args
            self.assertTrue(target.static)
            self.assertEqual((target.claim, target.claim_uid, target.pod, target.uid),
                             (benchmark.STATIC_CLAIM, "claim-uid", benchmark.STAGING + "-abc", "pod-uid"))
            server.assert_called_once_with(target)
            run_benchmark.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), placement)

    def test_refuses_production_and_unprovisioned_claim_names_before_any_reads(self):
        for name in ("wotlk-mysql-data", "wotlk-mariadb-data", "wotlk-mysql-staging-unprovisioned"):
            for static in (False, True):
                with self.subTest(name=name, static=static), self.assertRaises(benchmark.Stop):
                    benchmark.verify_binding(self.fail, name, "test-uid", static=static)

    def test_commit_metrics_require_all_distinct_events_per_connection(self):
        result = benchmark.commit(["11\t1000000000\n15\t3000000000", "11\t2000000000\n15\t6000000000"], 4)
        self.assertEqual(result, {"count": 4, "avg_ms": 3, "p95_ms": 6, "p99_ms": 6})
        for bad in ("11\t1000000000", "11\t1000000000\n11\t3000000000"):
            with self.assertRaises(benchmark.Stop):
                benchmark.commit([bad], 2)


class VerifierServiceTests(unittest.TestCase):
    pod = dict(metadata=dict(name=benchmark.VERIFIER, uid="verifier-uid",
                             labels={benchmark.VERIFIER_LABEL: "restore"}),
               status=dict(podIPs=[dict(ip="192.0.2.1"), dict(ip="2001:db8::1")]))

    def check(self, *slices, services=()):
        resources = {"services": {"items": list(services)}, "endpointslices": {"items": list(slices)}}
        benchmark.no_service(resources.__getitem__, self.pod)

    def test_null_and_empty_endpoints(self):
        for endpoints in (None, []):
            with self.subTest(endpoints=endpoints):
                self.check(dict(endpoints=endpoints))

    def test_unrelated_endpoints(self):
        self.check(dict(endpoints=[dict(addresses=["192.0.2.2"],
                                        targetRef=dict(name="other", uid="other-uid")),
                                   dict(addresses=["192.0.2.3"])]))

    def test_verifier_address_is_rejected(self):
        for address in ("192.0.2.1", "2001:db8::1"):
            with self.subTest(address=address), self.assertRaisesRegex(benchmark.Stop, "exposes it"):
                self.check(dict(endpoints=None), dict(endpoints=[dict(addresses=[address])]))

    def test_verifier_target_ref_is_rejected_by_name_or_uid(self):
        for ref in (dict(name=benchmark.VERIFIER), dict(uid="verifier-uid")):
            with self.subTest(ref=ref), self.assertRaisesRegex(benchmark.Stop, "exposes it"):
                self.check(dict(endpoints=[dict(addresses=["192.0.2.2"], targetRef=ref)]))

    def test_matching_service_is_rejected_with_no_endpoints(self):
        with self.assertRaisesRegex(benchmark.Stop, "Service selects staging"):
            self.check(dict(endpoints=None), services=[dict(spec=dict(selector=self.pod["metadata"]["labels"]))])

    def test_malformed_endpoint_collections_are_rejected(self):
        malformed_slices = [{}, None] + [dict(endpoints=value) for value in ({}, "", False, 0, [None])]
        for endpoint_slice in malformed_slices:
            with self.subTest(endpoint_slice=endpoint_slice), \
                    self.assertRaisesRegex(benchmark.Stop, "EndpointSlice"):
                self.check(endpoint_slice)
        for items in (None, {}, ""):
            with self.subTest(items=items), self.assertRaisesRegex(benchmark.Stop, "EndpointSlice list"):
                resources = {"services": dict(items=[]), "endpointslices": dict(items=items)}
                benchmark.no_service(resources.__getitem__, self.pod)

    def test_malformed_endpoint_fields_are_rejected(self):
        for endpoint in ({}, dict(addresses="192.0.2.1"), dict(addresses=[]),
                         dict(addresses=[None]), dict(addresses=["192.0.2.2"], targetRef=None),
                         dict(addresses=["192.0.2.2"], targetRef=dict(uid=123))):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(benchmark.Stop, "EndpointSlice"):
                self.check(dict(endpoints=[endpoint]))

    def test_unexpected_error_names_check_and_omits_exception_details(self):
        def get(_kind):
            raise TypeError("private response contents")

        args = ["guard", "--context", "test", "--static", "--check-storage", "verifier",
                "--claim", benchmark.STATIC_CLAIM, "--claim-uid", "claim-uid",
                "--pod", benchmark.VERIFIER, "--pod-uid", "verifier-uid"]
        with patch.object(sys, "argv", args), patch.object(
            benchmark.Staging, "verify", side_effect=lambda **_: benchmark.no_service(get, self.pod)
        ), self.assertRaises(SystemExit) as error:
            benchmark.main()
        self.assertRegex(str(error.exception), r"^Benchmark stopped on unexpected staging evidence "
                         r"in no_service \(line \d+, TypeError\)$")


class StaticRestoreTests(unittest.TestCase):
    claim_uid = "reviewed-pvc-uid"
    handle = benchmark.STATIC_VOLUME
    directory = "ops/wotlk/mysql-static-restore"

    def setUp(self):
        self.claim, = documents(f"{self.directory}/pvc.yaml")
        self.pv, = documents(f"{self.directory}/pv.yaml")
        self.claim["metadata"]["uid"] = self.claim_uid
        self.claim["status"] = dict(phase="Bound", capacity=dict(storage="20Gi"),
                                    accessModes=["ReadWriteOnce"])
        self.pv["status"] = dict(phase="Bound")
        self.pv["spec"]["claimRef"]["uid"] = self.claim_uid
        url = (f"s3://cooked-k8s@us-east-005/longhorn?backup={benchmark.BACKUP}"
               f"&volume={benchmark.NEW}")
        self.volume = dict(metadata=dict(name=self.handle, uid=benchmark.STATIC_UID,
                           labels={"recurring-job-group.longhorn.io/default": "enabled"}),
                           spec=dict(fromBackup=url, numberOfReplicas=3, dataEngine="v1",
                                     backupTargetName="default", size=str(20 * benchmark.GIB),
                                     diskSelector=["wotlk-mysql"], dataLocality="disabled", encrypted=False,
                                     accessMode="rwo", recurringJobSelector=None),
                           status=dict(restoreRequired=False))
        self.backup = dict(metadata=dict(name=benchmark.BACKUP, labels={
            "backup-volume": benchmark.NEW, "backup-target": "default"}),
            status=dict(url=url, volumeName=benchmark.NEW, snapshotName=benchmark.BACKUP,
                        state="Completed", progress=100, error="",
                        snapshotCreatedAt="2026-12-20T04:17:48Z", backupCreatedAt="2026-12-20T06:24:26Z"))
        prod_name = "wotlk-mysql-data"
        self.prod = dict(metadata=dict(name=prod_name, uid="production-claim-uid"),
                         spec=dict(volumeName=benchmark.NEW), status=dict(phase="Bound"))
        self.prod_pv = dict(metadata=dict(name=benchmark.NEW), status=dict(phase="Bound"),
                            spec=dict(claimRef=dict(name=prod_name, uid="production-claim-uid", namespace="wotlk"),
                                      csi=dict(driver="driver.longhorn.io", volumeHandle=benchmark.NEW)))
        self.prod_volume = dict(metadata=dict(name=benchmark.NEW, uid="production-volume-uid"))
        spec = dict(volumes=[dict(persistentVolumeClaim=dict(claimName=prod_name))])
        statefulset = dict(metadata=dict(name="wotlk-mariadb", uid="production-sts"),
                           spec=dict(template=dict(spec=spec)))
        pod = dict(metadata=dict(name="wotlk-mariadb-0", ownerReferences=[
            dict(kind="StatefulSet", name="wotlk-mariadb", uid="production-sts", controller=True)]),
            spec=spec, status=dict(conditions=[dict(type="Ready", status="True")]))
        self.jobs = dict(items=[dict(spec=dict(groups=None)), dict(spec=dict(groups=["production"]))])
        self.objects = {
            ("pvc", self.handle, "wotlk"): self.claim, ("pv", self.handle, None): self.pv,
            ("pvc", prod_name, "wotlk"): self.prod, ("pv", benchmark.NEW, None): self.prod_pv,
            ("volumes.longhorn.io", self.handle, benchmark.LH): self.volume,
            ("volumes.longhorn.io", benchmark.NEW, benchmark.LH): self.prod_volume,
            ("backups.longhorn.io", benchmark.BACKUP, benchmark.LH): self.backup,
            ("recurringjobs.longhorn.io", None, benchmark.LH): self.jobs,
            ("statefulset", "wotlk-mariadb", "wotlk"): statefulset, ("pod", "wotlk-mariadb-0", "wotlk"): pod,
        }

    def get(self, kind, name=None, namespace="wotlk"):
        return self.objects[kind, name, namespace]

    def verify(self):
        return benchmark.verify_binding(self.get, self.handle, self.claim_uid, static=True)

    def test_exact_static_prebinding(self):
        self.assertEqual(self.verify(), (self.pv, self.volume))

    def test_static_binding_requires_opt_in_and_exact_claim(self):
        with self.assertRaises(benchmark.Stop):
            benchmark.verify_binding(self.fail, self.handle, self.claim_uid)
        with self.assertRaises(benchmark.Stop):
            benchmark.verify_binding(self.fail, "wotlk-mysql-data", self.claim_uid, static=True)
        with self.assertRaises(benchmark.Stop):
            benchmark.verify_binding(self.get, self.handle, "different-claim-uid", static=True)

    def test_rejects_each_changed_identity_or_provenance(self):
        for obj, field, wrong in (
            (self.claim["metadata"], "uid", "replacement-pvc"),
            (self.claim["spec"], "storageClassName", "longhorn"),
            (self.pv["spec"]["claimRef"], "uid", "replacement-pvc"),
            (self.pv["spec"]["claimRef"], "namespace", "default"),
            (self.pv["spec"], "persistentVolumeReclaimPolicy", "Delete"),
            (self.pv["spec"]["csi"], "volumeHandle", benchmark.NEW),
            (self.pv["spec"]["csi"], "volumeHandle", benchmark.OLD),
            (self.volume["metadata"], "uid", "replacement-volume"),
            (self.volume["spec"], "fromBackup", "other backup"),
            (self.volume["spec"], "recurringJobSelector", [{"name": "default", "isGroup": True}]),
            (self.backup["status"], "progress", 99),
            (self.backup["status"], "volumeName", benchmark.OLD),
            (self.backup["status"], "backupCreatedAt", "2026-12-20T06:24:27Z"),
            (self.prod_pv["spec"]["claimRef"], "uid", self.claim_uid),
            (self.prod_volume["metadata"], "uid", benchmark.STATIC_UID),
            (self.jobs["items"][0]["spec"], "groups", ["default"]),
        ):
            with self.subTest(field=field, wrong=wrong), patch.dict(obj, {field: wrong}):
                with self.assertRaises(benchmark.Stop):
                    self.verify()

    def test_dynamic_binding_still_requires_its_own_class_and_uid_derived_handle(self):
        claim = "wotlk-b2-2498-20261222t132329z-abcdef123456"
        handle = "pvc-" + self.claim_uid
        self.claim["metadata"]["name"] = claim
        self.claim["spec"].update(volumeName=handle, storageClassName=claim)
        self.pv["metadata"]["name"] = handle
        self.pv["spec"]["claimRef"]["name"] = claim
        self.pv["spec"]["csi"]["volumeHandle"] = handle
        sc = dict(parameters=dict(fromBackup=self.volume["spec"]["fromBackup"],
                                  restoreVolumeRecurringJob="disabled"))
        self.objects.update({
            ("pvc", claim, "wotlk"): self.claim, ("pv", handle, None): self.pv,
            ("volumes.longhorn.io", handle, benchmark.LH): self.volume, ("storageclass", claim, None): sc,
        })
        self.assertEqual(benchmark.verify_binding(self.get, claim, self.claim_uid), (self.pv, self.volume))
        with patch.dict(sc["parameters"], {"fromBackup": "other backup"}), self.assertRaises(benchmark.Stop):
            benchmark.verify_binding(self.get, claim, self.claim_uid)

    def test_attached_requires_csi_node_and_three_matching_rw_replicas(self):
        node = "metal4"
        pod = dict(metadata=dict(name=benchmark.VERIFIER), spec=dict(nodeName=node, volumes=[
            dict(persistentVolumeClaim=dict(claimName=self.handle))]))
        self.volume["status"].update(state="attached", currentNodeID=node, robustness="healthy")
        attachment = dict(metadata={}, spec=dict(source=dict(persistentVolumeName=self.handle),
                         attacher="driver.longhorn.io", nodeName=node), status=dict(attached=True))
        replicas = [dict(metadata=dict(name=f"replica-{n}"), status=dict(currentState="running"),
                         spec=dict(active=True, nodeID=n, volumeName=self.handle, healthyAt="verified",
                                   diskID=f"disk-{n}"))
                    for n in ("metal0", "metal6", "metal7")]
        engine = dict(metadata={}, spec=dict(active=True, nodeID=node, volumeName=self.handle),
                      status=dict(currentState="running", replicaModeMap={
                          r["metadata"]["name"]: "RW" for r in replicas}))
        selector = f"longhornvolume={self.handle}"
        inventory = {
            ("pv", None): [self.pv], ("pods", "wotlk"): [pod],
            ("volumeattachments", None): [attachment],
            ("engines.longhorn.io", benchmark.LH): [engine],
            ("replicas.longhorn.io", benchmark.LH): replicas,
        }
        disk_status = {n: dict(diskUUID=f"disk-{n}", storageAvailable=100 * benchmark.GIB,
                              storageMaximum=200 * benchmark.GIB,
                              conditions=[dict(type="Ready", status="True")])
                       for n in ("metal0", "metal6", "metal7")}

        def get(kind, *selection, namespace="wotlk"):
            if kind == "settings.longhorn.io":
                self.assertEqual(selection, ("storage-minimal-available-percentage",))
                return dict(value="25")
            if kind == "nodes.longhorn.io":
                replica_node, = selection
                return dict(status=dict(diskStatus={"mysql": disk_status[replica_node]}),
                            spec=dict(disks={"mysql": dict(tags=["wotlk-mysql"], allowScheduling=True)}))
            if selection:
                self.assertEqual(selection, ("-l", selector))
            return dict(items=inventory[kind, namespace])

        def verify():
            return benchmark.verify_attached(get, self.pv, self.volume, pod, static=True)

        self.assertEqual(verify(), ["metal0", "metal6", "metal7"])
        for obj, field, wrong in (
            (self.volume["status"], "state", "detached"),
            (attachment["status"], "attached", False),
            (attachment["spec"], "nodeName", "different-node"),
            (engine["status"]["replicaModeMap"], "replica-metal0", "WO"),
            (engine["status"]["replicaModeMap"], "unrelated-replica", "RW"),
            (engine["status"], "rebuildStatus", {"replica-metal7": {"isRebuilding": True}}),
            (replicas[0]["spec"], "failedAt", "failed"),
            (replicas[0]["spec"], "nodeID", "metal6"),
            (disk_status["metal0"], "storageAvailable", 69 * benchmark.GIB),
        ):
            with self.subTest(field=field, wrong=wrong), patch.dict(obj, {field: wrong}):
                with self.assertRaises(benchmark.Stop):
                    verify()

    def test_manual_verifier_reuses_isolated_mysql_config_and_pinned_image(self):
        verifier, = documents(f"{self.directory}/verifier.yaml")
        policy, = documents(f"{self.directory}/policy.yaml")
        self.assertEqual(verifier["metadata"]["name"], benchmark.VERIFIER)
        self.assertEqual(policy["spec"]["endpointSelector"]["matchLabels"],
                         {benchmark.VERIFIER_LABEL: "restore"})
        self.assertEqual(policy["metadata"]["name"], benchmark.VERIFIER + "-deny-all")
        self.assertEqual(policy["spec"]["ingressDeny"], [{"fromEntities": ["all"]}])
        self.assertEqual(policy["spec"]["egressDeny"], [{"toEntities": ["all"]}])
        spec = verifier["spec"]
        self.assertEqual(spec["restartPolicy"], "Never")
        self.assertFalse(spec["automountServiceAccountToken"] or spec["enableServiceLinks"])
        container, = spec["containers"]
        self.assertEqual(container["image"], benchmark.IMAGE)
        self.assertEqual(spec["volumes"][1]["persistentVolumeClaim"]["claimName"], self.handle)
        for flag in ("--skip-networking", "--mysqlx=0", "--event-scheduler=DISABLED",
                     "--skip-replica-start", "--super-read-only=ON"):
            self.assertIn(flag, container["args"][0])
        self.assertNotIn("docker-entrypoint", container["args"][0])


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
            {"name": "data", "persistentVolumeClaim": {"claimName": "wotlk-mysql-production84-20261223"}},
        ])
        container, = pod["containers"]
        self.assertIn({"name": "data", "mountPath": "/var/lib/mysql", "subPath": "mysql"},
                      container["volumeMounts"])
        self.assertEqual(container["image"], "container-registry.oracle.com/mysql/community-server@sha256:c01dbe11c31f1a0c417eac202afbfba98b2a6fdbfd023eabe4f50c326f1ff55c")
        self.assertEqual(container["command"], ["/bin/bash", "-ec"])
        self.assertIn("test -s auto.cnf", container["args"][0])
        self.assertIn("exec /usr/sbin/mysqld --defaults-file=", container["args"][0])
        self.assertNotIn("docker-entrypoint.sh", container["args"][0])
        self.assertEqual(container["securityContext"]["runAsUser"], 27)
        self.assertEqual(container["securityContext"]["runAsGroup"], 27)
        self.assertIs(container["securityContext"]["runAsNonRoot"], True)
        self.assertIn("startupProbe", container)
        pv, pvc = documents(f"{APP}/mysql84-production-storage.yaml")
        self.assertEqual(pv["metadata"]["name"], "wotlk-mysql-production84-20261223")
        self.assertEqual(pv["spec"]["csi"]["volumeHandle"], pvc["spec"]["volumeName"])
        self.assertEqual(pv["spec"]["persistentVolumeReclaimPolicy"], "Retain")
        self.assertEqual(pv["spec"]["claimRef"], {"namespace": "wotlk", "name": pvc["metadata"]["name"]})
        self.assertEqual(pv["spec"]["storageClassName"], pvc["spec"]["storageClassName"])
        self.assertEqual(pvc["spec"]["storageClassName"], "")
        for obj in (pv, pvc):
            self.assertEqual(obj["metadata"]["annotations"][PRUNE], "disabled")
        self.assertEqual(mysql["spec"]["replicas"], 1)
        self.assertEqual(mysql["spec"]["serviceName"], "wotlk-mariadb")
        self.assertEqual(mysql["spec"]["selector"]["matchLabels"], {"app": "wotlk-mariadb"})

    def test_production_mysql_pin_is_excluded_from_renovate(self):
        config = json.loads((ROOT / "renovate.json").read_text())
        rules = [rule for rule in config["packageRules"]
                 if rule.get("matchFileNames") == [f"{APP}/mariadb-statefulset.yaml"]
                 and rule.get("matchPackageNames") ==
                 ["container-registry.oracle.com/mysql/community-server"]]
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["matchDatasources"], ["docker"])
        self.assertIs(rules[0]["enabled"], False)
        self.assertNotIn("matchUpdateTypes", rules[0])

    def test_retired_source_pv_is_not_managed_by_staging(self):
        self.assertFalse((ROOT / STAGING / "source-pv-retention.yaml").exists())
        layout, = documents(f"{STAGING}/kustomization.yaml")
        self.assertNotIn("source-pv-retention.yaml", layout["resources"])

    def test_retired_staging_is_outside_the_production_graph(self):
        root, = documents("clusters/home/kustomization.yaml")
        self.assertNotIn(STAGING_FLUX, root["resources"])
        self.assertFalse((ROOT / "clusters/home" / STAGING_FLUX).exists())
        # Historical migration fixtures remain isolated and are not deployed.
        resources, = documents(f"{STAGING}/kustomization.yaml")
        self.assertEqual(resources["namespace"], "wotlk")
        self.assertCountEqual(resources["resources"], [
            "storage.yaml", "mysql.yaml", "config.yaml", "networkpolicy.yaml",
        ])

    def test_restore_deployment_is_parked_on_the_static_claim(self):
        workload, = documents(f"{STAGING}/mysql.yaml")
        self.assertEqual(workload["kind"], "Deployment")
        spec = workload["spec"]
        self.assertEqual(spec["replicas"], 0)
        self.assertEqual(spec["revisionHistoryLimit"], 0)
        self.assertEqual(spec["strategy"], {"type": "Recreate"})
        pod = spec["template"]["spec"]
        self.assertEqual(pod["volumes"], [
            {"name": "config", "configMap": {"name": "wotlk-mysql-staging-config"}},
            {"name": "data", "persistentVolumeClaim": {"claimName": benchmark.STATIC_CLAIM}},
        ])
        staging_config, = documents(f"{STAGING}/config.yaml")
        self.assertEqual(staging_config["metadata"]["name"], pod["volumes"][0]["configMap"]["name"])
        _, production_claim = documents(f"{STAGING}/storage.yaml")
        self.assertNotEqual(production_claim["metadata"]["name"],
                            pod["volumes"][1]["persistentVolumeClaim"]["claimName"])
        mysql, = pod["containers"]
        self.assertEqual(mysql["image"], benchmark.IMAGE)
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
        for key in ("resources",):
            self.assertEqual(mysql[key], production[key], key)
        self.assertEqual(mysql["env"], [env for env in production["env"] if "valueFrom" in env])
        config, = documents(f"{STAGING}/config.yaml")
        self.assertEqual(config["data"]["zz-staging.cnf"].splitlines(), [
            "[mysqld]",
            "innodb_buffer_pool_size = 3G",
            "innodb_flush_log_at_trx_commit = 1",
            "sync_binlog = 1",
            "log_bin = binlog",
            "innodb_doublewrite = ON",
            "binlog_expire_logs_seconds = 86400",
            "max_binlog_size = 256M",
        ])
        self.assertIs(pod["automountServiceAccountToken"], False)
        self.assertFalse(pod.get("hostNetwork"))
        self.assertFalse(mysql.get("ports"))
        startup = mysql["startupProbe"]["exec"]["command"]
        socket_query = mysql["readinessProbe"]["exec"]["command"]
        self.assertEqual(startup[:2], socket_query[:2])
        self.assertIn('test "$(cat /proc/1/comm)" = mysqld', startup[2])
        self.assertIn(socket_query[2], startup[2])

    def test_direct_io_is_preserved_in_staging_and_production(self):
        workload, = documents(f"{STAGING}/mysql.yaml")
        mysql, = workload["spec"]["template"]["spec"]["containers"]
        self.assertEqual(mysql["command"], ["/bin/bash", "-ec"])
        script, = mysql["args"]
        startup = script.replace("\\\n", "").splitlines()[-1]
        self.assertEqual(shlex.split(startup), [
            "exec", "docker-entrypoint.sh", "mysqld", "--skip-networking", "--mysqlx=0",
            "--event-scheduler=DISABLED", "--skip-replica-start", "--innodb-flush-method=O_DIRECT",
        ])

        production, = documents(f"{APP}/mariadb-config-configmap.yaml")
        config = production["data"]["zz-binlog-retention.cnf"]
        for option in (
            "innodb_flush_method = O_DIRECT", "innodb_log_writer_threads = ON",
            "innodb_flush_log_at_trx_commit = 1", "sync_binlog = 1",
            "innodb_doublewrite = ON", "log_bin = binlog",
            "innodb_redo_log_capacity = 104857600", "innodb_buffer_pool_size = 3G",
            "read_only = OFF", "super_read_only = OFF", "event_scheduler = ON",
            "upgrade = NONE",
        ):
            self.assertIn(option, config)
        production_layout, = documents(f"{APP}/kustomization.yaml")
        self.assertFalse(any("mysql-staging" in path for path in production_layout["resources"]))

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
        cronjob, = [doc for doc in documents("infra/longhorn/weekly-system-backup.yaml")
                    if doc["kind"] == "CronJob"]
        self.assertIs(cronjob["spec"]["suspend"], False)
        self.assertEqual(cronjob["spec"]["schedule"], "15 4 * * 0")
        self.assertEqual(cronjob["spec"]["startingDeadlineSeconds"], 900)
        self.assertFalse((ROOT / "infra/longhorn/weekly-backup-retention.yaml").exists())
        self.assertNotIn("weekly-backup-retention.yaml",
                         documents("infra/longhorn/kustomization.yaml")[0]["resources"])
        for name in ("auto-cleanup-system-generated-snapshot",
                     "auto-cleanup-recurring-job-backup-snapshot",
                     "auto-cleanup-snapshot-after-on-demand-backup-completed"):
            self.assertEqual(settings[name], "true")
        photo, = [doc for doc in documents("infra/backups/restic-immich-photos.yaml")
                  if doc["kind"] == "CronJob"]
        self.assertEqual(photo["spec"]["schedule"], "45 4 * * 5")
        self.assertEqual(photo["spec"]["timeZone"], "Australia/Adelaide")
        self.assertIs(photo["spec"]["suspend"], False)
        pod = photo["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        self.assertEqual({v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"]
                          if "persistentVolumeClaim" in v}, {"nfs-immich-uploads-vlan70"})
        self.assertTrue(next(v for v in pod["containers"][0]["volumeMounts"]
                             if v["name"] == "photos")["readOnly"])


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
