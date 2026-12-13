"""Exercise the deployed assurance script with synthetic Kubernetes list responses."""

from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import yaml


ROOT = Path(__file__).resolve().parents[3]
MANIFEST = ROOT / "infra/kyverno/automation/policy-assurance.yaml"
NOW = datetime(2026, 1, 15, tzinfo=timezone.utc)
CATEGORIES = ("policyInventory", "policyConfiguration", "policyReadiness",
              "exceptionInventory", "exceptionMetadata", "exceptionDue", "exceptionExpired")


class PolicyAssuranceTest(unittest.TestCase):
    def setUp(self):
        with MANIFEST.open() as stream:
            config_map = next(yaml.safe_load_all(stream))
        self.assurance = {"__name__": "assurance"}
        exec(compile(config_map["data"]["assurance.py"], str(MANIFEST), "exec"), self.assurance)

        self.policies = {"validatingpolicies": [], "namespacedvalidatingpolicies": []}
        for kind, namespace, name, actions in self.assurance["EXPECTED"]:
            self.policies[kind.lower().removesuffix("policy") + "policies"].append({
                "metadata": {"namespace": namespace, "name": name},
                "spec": {
                    "failurePolicy": "Fail",
                    "validationActions": actions.split(","),
                    "evaluation": {"admission": {"enabled": True}},
                },
                "status": {"conditionStatus": {"ready": True, "conditions": [{"status": "True"}]}},
            })
        self.exceptions = [
            {"metadata": {
                "namespace": "kyverno",
                "name": name,
                "labels": {"homelab.cooked.beer/owner": "test-owner"},
                "annotations": {
                    "kyverno.cooked.beer/expires-at": self.deadline(15),
                    "kyverno.cooked.beer/reason": "synthetic exception",
                    "github.cooked.beer/issue-create": "true",
                },
            }}
            for name in sorted(self.assurance["EXCEPTIONS"])
        ]
        self.first_policy = self.policies["validatingpolicies"][0]
        self.annotations = self.exceptions[0]["metadata"]["annotations"]

    @staticmethod
    def deadline(days):
        return (NOW.date() + timedelta(days=days)).isoformat()

    def run_assurance(self, collection_failure=False, now=NOW):
        inventory = {**self.policies, "policyexceptions": self.exceptions}

        def open_list(request, *, timeout):
            resource = urlsplit(request.full_url).path.rsplit("/", 1)[-1]
            if collection_failure and resource == "policyexceptions":
                raise OSError("synthetic collection error")
            return io.BytesIO(json.dumps({"items": inventory[resource]}).encode())

        stdout = io.StringIO()
        opener = SimpleNamespace(open=open_list)
        utc_clock = Mock(now=Mock(return_value=now))
        with (patch.object(Path, "read_text", return_value="test-token"),
              patch("ssl.create_default_context"),
              patch("urllib.request.build_opener", return_value=opener),
              patch.dict(self.assurance, {"datetime": utc_clock}),
              redirect_stdout(stdout)):
            exit_code = self.assurance["main"]()
        if not collection_failure:
            utc_clock.now.assert_called_once_with(timezone.utc)
        return exit_code, json.loads(stdout.getvalue())

    def assert_result(self, exit_code, status, **counts):
        expected = dict.fromkeys(CATEGORIES, 0)
        expected.update(counts, status=status)
        self.assertEqual(self.run_assurance(), (exit_code, expected))

    def test_clean_inventory(self):
        self.assert_result(0, "ok")

    def test_advisory_only_includes_today_and_day_fourteen(self):
        self.annotations["kyverno.cooked.beer/expires-at"] = self.deadline(14)
        self.exceptions[1]["metadata"]["annotations"]["kyverno.cooked.beer/expires-at"] = self.deadline(0)
        self.assert_result(0, "warning", exceptionDue=2)

    def test_expiry_rolls_over_at_utc_midnight(self):
        for exception in self.exceptions:
            exception["metadata"]["annotations"]["kyverno.cooked.beer/expires-at"] = self.deadline(16)
        self.annotations["kyverno.cooked.beer/expires-at"] = NOW.date().isoformat()
        for instant, expected in ((NOW + timedelta(hours=23, minutes=59), "warning"),
                                  (NOW + timedelta(days=1), "failed")):
            with self.subTest(instant=instant):
                status, result = self.run_assurance(now=instant)
                self.assertEqual(result["status"], expected)
                self.assertEqual(status, int(expected == "failed"))
                self.assertEqual(result["exceptionDue"], int(expected == "warning"))
                self.assertEqual(result["exceptionExpired"], int(expected == "failed"))

    def test_exception_metadata_issue_reference_must_be_valid(self):
        self.annotations.pop("github.cooked.beer/issue-create")
        self.annotations["github.cooked.beer/issue-url"] = "https://example.invalid/issues/1"
        self.assert_result(1, "failed", exceptionMetadata=1)
        self.annotations["github.cooked.beer/issue-url"] = "https://github.com/synthetic/repo/issues/1"
        self.assert_result(0, "ok")

    def test_expired_exception(self):
        self.annotations["kyverno.cooked.beer/expires-at"] = self.deadline(-1)
        self.assert_result(1, "failed", exceptionExpired=1)

    def test_policy_inventory(self):
        self.policies["validatingpolicies"].pop()
        self.assert_result(1, "failed", policyInventory=1)

    def test_policy_configuration(self):
        self.first_policy["spec"]["failurePolicy"] = "Ignore"
        self.assert_result(1, "failed", policyConfiguration=1)

    def test_policy_readiness(self):
        self.first_policy["status"]["conditionStatus"]["ready"] = False
        self.assert_result(1, "failed", policyReadiness=1)

    def test_exception_inventory(self):
        self.exceptions.pop()
        self.assert_result(1, "failed", exceptionInventory=1)

    def test_exception_metadata(self):
        del self.annotations["kyverno.cooked.beer/reason"]
        self.assert_result(1, "failed", exceptionMetadata=1)

    def test_mixed_advisory_and_critical_findings(self):
        self.annotations["kyverno.cooked.beer/expires-at"] = self.deadline(14)
        self.first_policy["status"]["conditionStatus"]["ready"] = False
        self.assert_result(1, "failed", exceptionDue=1, policyReadiness=1)

    def test_collection_failure(self):
        self.assertEqual(self.run_assurance(collection_failure=True),
                         (1, {"status": "unknown", "phase": "policy_inventory"}))
