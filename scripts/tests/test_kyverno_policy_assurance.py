"""Policy assurance verifies authored active inventory and fails closed on drift."""
from datetime import date
import copy
import json
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCUMENTS = list(yaml.safe_load_all((ROOT / "infra/kyverno/automation/policy-assurance.yaml").read_text()))
ASSURANCE = {}
exec(compile(DOCUMENTS[0]["data"]["assurance.py"], "assurance.py", "exec"), ASSURANCE)
TODAY = date(2026, 11, 24)
BASE = ASSURANCE["BASE"]
POLICY_FILES = [
    "infra/kyverno-policies/policies/workloads.yaml",
    "infra/kyverno-policies/policies/namespace.yaml",
    "infra/kyverno-policies/policies/flux.yaml",
    "infra/kyverno-policies/policies/runners.yaml",
    "infra/stackrox/foundation/guard.yaml",
    "apps/music-assistant/foundation/guard.yaml",
]


class PolicyAssuranceTests(unittest.TestCase):
    def setUp(self):
        self.objects = {BASE+"validatingpolicies": [], BASE+"namespacedvalidatingpolicies": [],
                        BASE+"policyexceptions": []}
        for path in POLICY_FILES:
            for item in yaml.safe_load_all((ROOT/path).read_text()):
                kind = item["kind"]
                if kind not in ("ValidatingPolicy", "NamespacedValidatingPolicy"):
                    continue
                item["status"] = {"conditionStatus":{"ready":True,"conditions":[{"status":"True"}]}}
                self.objects[BASE+kind.lower().replace("policy","policies")].append(item)
        self.objects[BASE+"policyexceptions"] = list(yaml.safe_load_all(
            (ROOT/"infra/kyverno-policies/exceptions/exceptions.yaml").read_text()))
        self.objects[BASE+"policyexceptions"].extend(yaml.safe_load_all(
            (ROOT/"infra/stackrox/foundation/exceptions.yaml").read_text()))
        self.objects[BASE+"policyexceptions"].append(yaml.safe_load(
            (ROOT/"infra/stackrox/foundation/collector-exception.yaml").read_text()))
        for item in self.objects[BASE+"policyexceptions"]:
            item["metadata"]["annotations"]["kyverno.cooked.beer/expires-at"]="2027-01-01"

    def evaluate(self):
        return ASSURANCE["inventory"](lambda path:self.objects[path], TODAY)

    def test_reviewed_inventory_is_exact(self):
        self.assertEqual(sum(self.evaluate().values()), 0)
        expected = {(kind, ns, name, action) for kind, ns, name, action in ASSURANCE["EXPECTED"]}
        authored = {(p["kind"],p["metadata"].get("namespace",""),p["metadata"]["name"],",".join(sorted(p["spec"]["validationActions"])))
                    for key in ("validatingpolicies","namespacedvalidatingpolicies") for p in self.objects[BASE+key]}
        self.assertEqual(expected, authored)
        self.assertEqual(len(expected),26)
        self.assertEqual(ASSURANCE["EXCEPTIONS"], {p["metadata"]["name"] for p in self.objects[BASE+"policyexceptions"]})

    def test_weekly_restart_image_satisfies_digest_and_latest_policy(self):
        cron = yaml.safe_load((ROOT/"apps/wotlk/restart-cronjob.yaml").read_text())
        image = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["image"]
        self.assertRegex(image, r"^bitnami/kubectl(?::[^@]+)?@sha256:[a-f0-9]{64}$")
        self.assertNotIn(":latest", image)
        self.assertEqual(cron["spec"]["schedule"], "30 23 * * 2")
        self.assertEqual(cron["spec"]["timeZone"], "Australia/Adelaide")

    def test_due_expired_invalid_and_unexpected_exceptions(self):
        items = self.objects[BASE+"policyexceptions"]
        for item, expiry in zip(items, ["2026-12-08","2026-11-23","2026-02-30","2026-12-09","2026-11-24"]):
            item["metadata"]["annotations"]["kyverno.cooked.beer/expires-at"]=expiry
        result=self.evaluate()
        self.assertEqual(result["exceptionDue"],2)
        self.assertEqual(result["exceptionExpired"],1)
        self.assertEqual(result["exceptionMetadata"],1)
        items[0]["metadata"]["namespace"]="private-namespace"
        result=self.evaluate()
        self.assertEqual(result["exceptionInventory"],2)
        self.assertNotIn("private-namespace",json.dumps(result))

    def test_retired_exception_is_absent_and_reintroduction_is_drift(self):
        self.assertEqual(len(ASSURANCE["EXCEPTIONS"]), 9)
        self.assertIn("stackrox-collector-runtime", ASSURANCE["EXCEPTIONS"])
        self.assertNotIn("wotlk-latest-tag", ASSURANCE["EXCEPTIONS"])
        items = self.objects[BASE+"policyexceptions"]
        retired = copy.deepcopy(items[0])
        retired["metadata"]["name"] = "wotlk-latest-tag"
        items.append(retired)
        self.assertEqual(self.evaluate()["exceptionInventory"], 1)

    def test_metallb_speaker_exception_remains_subject_to_review_and_drift(self):
        items = self.objects[BASE+"policyexceptions"]
        speaker = next(item for item in items
                       if item["metadata"]["name"] == "metallb-native-speaker")
        annotations = speaker["metadata"]["annotations"]
        annotations["kyverno.cooked.beer/expires-at"] = "2026-12-08"
        self.assertEqual(self.evaluate()["exceptionDue"], 1)
        self.assertEqual(self.evaluate()["exceptionInventory"], 0)
        annotations["kyverno.cooked.beer/expires-at"] = "2026-11-23"
        self.assertEqual(self.evaluate()["exceptionExpired"], 1)
        items.remove(speaker)
        self.assertEqual(self.evaluate()["exceptionInventory"], 1)

    def test_missing_or_weak_policy_and_unready_status(self):
        policies=self.objects[BASE+"validatingpolicies"]
        policies[0]["spec"]["validationActions"]=["Audit"]
        policies[1]["spec"]["failurePolicy"]="Ignore"
        policies[2]["spec"]["evaluation"]["admission"]["enabled"]=False
        policies[3]["status"]["conditionStatus"]["ready"]=False
        policies.pop()
        result=self.evaluate()
        self.assertEqual(result["policyInventory"],1)
        self.assertEqual(result["policyConfiguration"],3)
        self.assertEqual(result["policyReadiness"],1)

    def test_flux_guardrails_requires_both_audit_and_warn(self):
        policy = next(p for p in self.objects[BASE+"validatingpolicies"]
                      if p["metadata"]["name"] == "platform-flux-guardrails")
        for actions, failures in ((["Audit","Warn"],0), (["Warn","Audit"],0),
                                  (["Audit"],1), (["Warn"],1), (["Deny"],1)):
            with self.subTest(actions=actions):
                policy["spec"]["validationActions"]=actions
                self.assertEqual(self.evaluate()["policyConfiguration"],failures)

    def test_permissions_and_job_are_bounded(self):
        role=next(d for d in DOCUMENTS if d["kind"]=="ClusterRole")
        self.assertEqual(role["rules"],[{"apiGroups":["policies.kyverno.io"],
            "resources":["validatingpolicies","namespacedvalidatingpolicies","policyexceptions"],"verbs":["list"]}])
        job=next(d for d in DOCUMENTS if d["kind"]=="CronJob")
        spec=job["spec"]["jobTemplate"]["spec"]
        self.assertEqual(spec["backoffLimit"],0)
        self.assertEqual(spec["activeDeadlineSeconds"],180)
        self.assertEqual(job["spec"]["concurrencyPolicy"],"Forbid")
        pod=spec["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"],"kyverno-policy-assurance")
        self.assertEqual(len(pod["containers"]),1)
        self.assertFalse(pod["containers"][0].get("env"))
        self.assertEqual(pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"],True)


if __name__ == "__main__":
    unittest.main()
