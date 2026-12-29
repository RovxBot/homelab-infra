"""Exercise the handback state machine with a Flux ownership model."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ops/vlan60"))
import restore_flux as flux


REV = "a" * 40
ROOT = flux.ROOT_KS
FIRST = "Kustomization/flux-system/first"
SECOND = "Kustomization/flux-system/second"
PARKED = "Kustomization/flux-system/parked"
RELEASE = "HelmRelease/apps/release"
CRON = "CronJob/apps/schedule"
ZERO = "Deployment/apps/zero"


def object_for(key, parent=None, **spec):
    kind, ns, name = key.split("/")
    obj = {"kind": kind, "metadata": {"name": name, "namespace": ns, "uid": key,
                                     "resourceVersion": "1", "generation": 1}, "spec": spec}
    if parent:
        obj["metadata"]["labels"] = {flux.GROUP + "/name": parent.split("/")[-1],
                                     flux.GROUP + "/namespace": parent.split("/")[1]}
    return obj


class ControllerModel:
    def __init__(self, tuppr_in_inventory):
        self.owners = {ROOT: ROOT, FIRST: ROOT, SECOND: ROOT, PARKED: ROOT, RELEASE: FIRST,
                       flux.TUPPR_KS: ROOT, flux.TUPPR_HR: flux.TUPPR_KS, CRON: FIRST, ZERO: SECOND}
        self.desired = {
            key: object_for(key, parent, **(
                {"dependsOn": [{"name": "first"}]} if key == SECOND else
                {"suspend": True} if key in {PARKED, flux.TUPPR_KS} else
                {"schedule": "25 * * * *"} if key == CRON else
                {"replicas": 0} if key == ZERO else {}))
            for key, parent in self.owners.items()
        }
        self.saved = deepcopy(self.desired)
        for key in flux.TUPPR:
            if tuppr_in_inventory:
                self.saved[key]["spec"]["suspend"] = False
            else:
                del self.saved[key]
        self.live = deepcopy(self.desired)
        for key, obj in self.live.items():
            if obj["kind"] in flux.CONTROL:
                obj["spec"]["suspend"] = key not in flux.TUPPR
        self.live[PARKED]["metadata"]["annotations"] = {flux.RECONCILE: "disabled",
                                                       "reconcile.fluxcd.io/requestedAt": "original"}
        self.live[SECOND]["metadata"]["annotations"] = {flux.RECONCILE: "enabled"}
        self.events = []
        self.interrupt = None

    def get(self, key):
        return deepcopy(self.live[key])

    def mark_ready(self, key):
        obj = self.live[key]
        obj["status"] = {"lastAppliedRevision": "main@sha1:" + REV,
                         "observedGeneration": obj["metadata"]["generation"],
                         "conditions": [{"type": "Ready", "status": "True"}]}

    def patch(self, original, fields=None, annotation=None):
        key = flux.ident(original)
        obj = self.live[key]
        if self.interrupt == (key, annotation):
            self.interrupt = None
            raise flux.Stop("simulated interruption")
        if annotation:
            label, value = annotation
            ann = obj["metadata"].setdefault("annotations", {})
            if value is None:
                ann.pop(label)
            else:
                ann[label] = value
        if fields:
            for field, value in fields.items():
                if value is None:
                    obj["spec"].pop(field, None)
                else:
                    obj["spec"][field] = value
        self.events.append((key, fields, annotation))
        self.reconcile()

    def reconcile(self):
        # Model v1.9.1 ignoring held child resources on apply. An already
        # running parent can reassert desired suspension after any mutation.
        for key, obj in self.live.items():
            if obj["kind"] != "Kustomization" or flux.suspended(obj):
                continue
            for child, parent in self.owners.items():
                live = self.live[child]
                ann = flux.annotations(live)
                if parent != key or child == key or ann.get(flux.RECONCILE) == "disabled" or ann.get(flux.SSA) == "Ignore":
                    continue
                desired = self.desired[child]
                if desired["kind"] in flux.CONTROL and "suspend" in flux.spec(desired):
                    live["spec"]["suspend"] = flux.suspended(desired)
            if key == FIRST and flux.suspended(self.live[RELEASE]):
                obj["status"] = {"lastAttemptedRevision": "main@sha1:" + REV,
                                 "conditions": [{"type": "Healthy", "status": "Unknown",
                                                 "observedGeneration": obj["metadata"]["generation"],
                                                 "message": f"Running health checks for revision main@sha1:{REV} with a timeout of 5m"}]}
            else:
                self.mark_ready(key)
        for key, obj in self.live.items():
            if obj["kind"] == "HelmRelease" and not flux.suspended(obj):
                self.mark_ready(key)


class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.plan_key = "KubernetesUpgrade/default/stage3-kubernetes-135"
        self.plan = object_for(self.plan_key, kubernetes={"version": "v1.35.12"})
        self.plan["metadata"]["annotations"] = {"tuppr.home-operations.com/suspend": "true"}
        self.plan["status"] = {
            "phase": "Pending", "observedGeneration": 1, "targetVersion": "v1.35.12",
            "conditions": [
                {"type": "Ready", "status": "True", "reason": "Suspended", "observedGeneration": 1},
                {"type": "Progressing", "status": "False", "reason": "Suspended", "observedGeneration": 1},
            ],
            "history": [{"phase": "Failed", "fromVersion": "v1.34.1",
                         "toVersion": "v1.35.12", "completedAt": "2026-12-28T08:44:51Z"}],
        }
        self.talos = [object_for(f"TalosUpgrade/default/{name}")
                      for name in ("stage2-canary", "stage2-remaining")]
        for obj in self.talos:
            obj["status"] = {"phase": "Completed"}
        self.nodes = [{"status": {"nodeInfo": {"kubeletVersion": "v1.35.12",
                                               "osImage": "Talos (v1.13.14)"},
                                  "conditions": [{"type": "Ready", "status": "True"}]}}
                      for _ in range(8)]
        self.jobs = []
        self.handback = object.__new__(flux.Handback)
        self.handback.state = None

    def kube(self, *args):
        if args == ("--server=https://10.70.60.5:6443", "get", "--raw=/readyz"):
            return "ok"
        if args == ("get", "nodes", "-o", "json"):
            items = self.nodes
        elif args == ("get", "talosupgrades,kubernetesupgrades", "-o", "json"):
            items = [self.plan, *self.talos]
        elif args == ("-n", "system-upgrade", "get", "jobs", "-o", "json"):
            items = self.jobs
        else:
            raise AssertionError(f"unexpected kubectl request: {args}")
        return json.dumps({"items": items})

    def verify_platform(self):
        with patch.object(flux, "kube", side_effect=self.kube):
            return self.handback.platform()

    def test_suspended_pending_historical_failure_is_accepted(self):
        self.assertEqual(self.verify_platform()[self.plan_key], self.plan_key)

    def test_original_suspended_failed_phase_still_accepted(self):
        self.plan["status"] = {"phase": "Failed"}
        self.assertEqual(self.verify_platform()[self.plan_key], self.plan_key)

    def test_pending_requires_exact_suspended_failure_evidence(self):
        changes = {
            "unparked": lambda p: p["metadata"]["annotations"].clear(),
            "running": lambda p: p["status"].update(phase="Running"),
            "wrong target": lambda p: p["status"].update(targetVersion="v1.36.0"),
            "wrong spec": lambda p: p["spec"]["kubernetes"].update(version="v1.36.0"),
            "missing history": lambda p: p["status"]["history"].clear(),
            "wrong historical target": lambda p: p["status"]["history"][-1].update(toVersion="v1.35.1"),
            "wrong historical source": lambda p: p["status"]["history"][-1].update(fromVersion="v1.35.1"),
            "newer nonfailed history": lambda p: p["status"]["history"].append({"phase": "Running"}),
            "uncompleted history": lambda p: p["status"]["history"][-1].pop("completedAt"),
            "not suspended": lambda p: p["status"]["conditions"][0].update(reason="Completed"),
            "progressing": lambda p: p["status"]["conditions"][1].update(status="True"),
            "stale condition": lambda p: p["status"]["conditions"][0].update(observedGeneration=0),
            "stale status": lambda p: p["status"].update(observedGeneration=0),
            "duplicate condition": lambda p: p["status"]["conditions"].append(p["status"]["conditions"][0]),
        }
        original = deepcopy(self.plan)
        for label, change in changes.items():
            with self.subTest(label=label):
                self.plan = deepcopy(original)
                change(self.plan)
                with self.assertRaisesRegex(flux.Stop, "Unexpected upgrade state"):
                    self.verify_platform()

    def test_pending_does_not_bypass_other_platform_checks(self):
        self.jobs = [{"status": {"active": 1}}]
        with self.assertRaisesRegex(flux.Stop, "Nonterminal upgrade Job"):
            self.verify_platform()
        self.jobs = []
        self.talos[0]["status"]["phase"] = "Pending"
        with self.assertRaisesRegex(flux.Stop, "Unexpected upgrade state"):
            self.verify_platform()
        self.talos[0]["status"]["phase"] = "Completed"
        self.nodes[0]["status"]["nodeInfo"]["kubeletVersion"] = "v1.34.1"
        with self.assertRaisesRegex(flux.Stop, "Unexpected node readiness or versions"):
            self.verify_platform()
        self.nodes[0]["status"]["nodeInfo"]["kubeletVersion"] = "v1.35.12"
        self.handback.state = {"upgrades": {self.plan_key: "replaced"}}
        with self.assertRaisesRegex(flux.Stop, "An upgrade record was replaced"):
            self.verify_platform()


class HandbackTests(unittest.TestCase):
    def harness(self, tuppr_in_inventory=False):
        model = ControllerModel(tuppr_in_inventory)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "state.json"
        factory = lambda: flux.Handback(REV, model.saved, model.desired, model.owners, path)
        for target, side_effect in {
            "get": model.get, "patch": model.patch, "list_live": lambda: deepcopy(model.live),
        }.items():
            mock = patch.object(flux, target, side_effect=side_effect)
            mock.start()
            self.addCleanup(mock.stop)
        for target, value in {"source": None, "source_ready": True, "platform": {}}.items():
            mock = patch.object(flux.Handback, target, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(flux, "kube", return_value="")
        mock.start()
        self.addCleanup(mock.stop)
        return model, factory

    def test_tuppr_present_in_saved_inventory(self):
        model, handback = self.harness(True)
        handback().restore()
        for key in flux.TUPPR:
            self.assertTrue(flux.suspended(model.live[key]))
            self.assertFalse(flux.suspended(model.saved[key]))

    def test_tuppr_absent_from_saved_inventory(self):
        model, handback = self.harness()
        handback().restore()
        for key in flux.TUPPR:
            self.assertTrue(flux.suspended(model.live[key]))
            self.assertNotIn(key, model.saved)

    def test_tuppr_helmrelease_suspension_drift_stops_verification(self):
        model, handback = self.harness()
        handback().restore()
        model.live[flux.TUPPR_HR]["spec"]["suspend"] = False
        with self.assertRaisesRegex(flux.Stop, "Tuppr must remain suspended"):
            handback().verify()

    def test_parent_reassertion_and_dependency_order(self):
        model, handback = self.harness()
        model.desired[SECOND]["spec"]["suspend"] = False
        def check_root_patch(original, fields=None, annotation=None):
            model.patch(original, fields, annotation)
            if flux.ident(original) == ROOT and fields == {"suspend": False}:
                self.assertTrue(flux.suspended(model.live[SECOND]))
                self.assertEqual(flux.annotations(model.live[SECOND])[flux.SSA], "Ignore")
                self.assertTrue(flux.suspended(model.live[CRON]))

        with patch.object(flux, "patch", side_effect=check_root_patch):
            handback().restore()
        activated = [key for key, fields, _ in model.events if fields == {"suspend": False}]
        self.assertEqual(activated, [ROOT, FIRST, RELEASE, SECOND])
        self.assertEqual(flux.annotations(model.live[SECOND]), {flux.RECONCILE: "enabled"})

    def test_preexisting_hold_and_zero_replicas_preserved(self):
        model, handback = self.harness()
        handback().restore()
        self.assertTrue(flux.suspended(model.live[PARKED]))
        self.assertEqual(flux.annotations(model.live[PARKED]),
                         {flux.RECONCILE: "disabled", "reconcile.fluxcd.io/requestedAt": "original"})
        self.assertEqual(flux.spec(model.live[ZERO])["replicas"], 0)
        self.assertNotIn(flux.RECONCILE, flux.annotations(model.live[ZERO]))
        self.assertTrue(flux.suspended(model.live[CRON]))

    def test_retry_after_root_and_helm_hold_release(self):
        model, handback = self.harness()
        model.interrupt = (FIRST, None)
        with self.assertRaisesRegex(flux.Stop, "simulated interruption"):
            handback().restore()
        self.assertFalse(flux.suspended(model.live[ROOT]))
        self.assertTrue(flux.suspended(model.live[RELEASE]))
        self.assertTrue(flux.suspended(model.live[SECOND]))
        self.assertNotIn(flux.RECONCILE, flux.annotations(model.live[RELEASE]))
        handback().restore()
        activated = [key for key, fields, _ in model.events if fields == {"suspend": False}]
        self.assertEqual(activated, [ROOT, FIRST, RELEASE, SECOND])

    def test_unexpected_cronjob_stops_before_writes(self):
        model, handback = self.harness()
        model.live["CronJob/apps/new"] = object_for("CronJob/apps/new")
        with self.assertRaisesRegex(flux.Stop, "Unexpected live control object"):
            handback().restore()
        self.assertFalse(model.events)

    def test_replaced_uid_stops_retry(self):
        model, handback = self.harness()
        model.interrupt = (FIRST, None)
        with self.assertRaises(flux.Stop):
            handback().restore()
        model.live[CRON]["metadata"]["uid"] = "new"
        with self.assertRaisesRegex(flux.Stop, "Replaced"):
            handback().restore()

    def test_cron_armed_then_finish_restores_absent_deadline(self):
        model, handback = self.harness()
        handback().restore()
        previous, following = "2026-12-28T10:25:00Z", "2026-12-28T11:25:00Z"
        with patch.object(flux, "datetime", wraps=datetime) as clock:
            clock.now.return_value = flux.timestamp("2026-12-28T11:00:24Z")
            handback().cron_start(CRON, previous, following)
        cron = model.live[CRON]
        self.assertFalse(flux.suspended(cron))
        self.assertEqual(flux.spec(cron)["startingDeadlineSeconds"], 15)
        self.assertEqual(flux.annotations(cron)[flux.RECONCILE], "disabled")
        cron["status"] = {"lastScheduleTime": following}
        with patch.object(flux, "datetime", wraps=datetime) as clock:
            clock.now.return_value = flux.timestamp("2026-12-28T11:25:08Z")
            handback().cron_finish(CRON, following)
        self.assertNotIn("startingDeadlineSeconds", flux.spec(cron))
        self.assertNotIn(flux.RECONCILE, flux.annotations(cron))
        handback().verify()

    def test_out_of_window_catchup_is_rejected(self):
        model, handback = self.harness()
        handback().restore()
        with self.assertRaisesRegex(flux.Stop, "between-schedules"):
            handback().cron_start(CRON, "2020-01-01T10:25:00Z", "2020-01-01T11:25:00Z")
        self.assertTrue(flux.suspended(model.live[CRON]))


if __name__ == "__main__":
    unittest.main()
