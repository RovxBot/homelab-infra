"""Prevent reintroduction of the retired Kubescape runtime-status exception."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ACTOR = "system:serviceaccount:kubescape:kubescape-assessment"
NAME = "kubescape-assessment-status"


class AssessmentStatusGuardrailTests(unittest.TestCase):
    def test_retired_status_writer_is_not_exempt(self):
        data = yaml.safe_load((ROOT / "infra/kyverno-policies/policies/flux.yaml").read_text())
        self.assertEqual(data["metadata"]["name"], "platform-flux-guardrails")
        self.assertEqual(data["spec"]["validationActions"], ["Audit", "Warn"])
        conditions = {c["name"]: c["expression"] for c in data["spec"]["matchConditions"]}
        self.assertNotIn("kubescape-assessment-status-writer", conditions)
        self.assertFalse(any(ACTOR in expression or NAME in expression for expression in conditions.values()))
        self.assertIn("has-flux-label", conditions)
        self.assertIn("longhorn-controller", conditions)
        self.assertIn("system:serviceaccount:flux-system:kustomize-controller",
                      data["spec"]["validations"][0]["expression"])

    def test_frozen_legacy_contract_is_not_modified(self):
        # Historical migration-inventory source hashes and accepted legacy
        # admission behavior must not be rewritten by a post-migration fix.
        data = yaml.safe_load((ROOT / "infra/kyverno/policies/platform-flux-guardrails.yaml").read_text())
        rule = data["spec"]["rules"][0]
        self.assertEqual(rule["validate"]["failureAction"], "Audit")
        self.assertFalse(any(
            entry.get("subjects", [{}])[0].get("name") == "kubescape-assessment"
            for entry in rule["exclude"]["any"]))

    def test_generator_is_source_of_truth(self):
        source = (ROOT / "scripts/ci/kyverno/build.py").read_text()
        self.assertNotIn('name="kubescape-assessment-status-writer"', source)
        self.assertNotIn("request.name == 'kubescape-assessment-status'", source)
        self.assertNotIn(ACTOR, source)


if __name__ == "__main__":
    unittest.main()
