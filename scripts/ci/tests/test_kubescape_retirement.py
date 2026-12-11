"""Permanent decommission guard: no scanner claims or workloads; preserve independent policy reporting."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[3]

def read(path):
    return yaml.safe_load((ROOT / path).read_text())

class KubescapeRetirementTest(unittest.TestCase):
    def test_retirement_composition(self):
        root = read("clusters/home/kustomization.yaml")
        self.assertNotIn("infrastructure/kubescape-kustomization.yaml", root["resources"])
        policies = read("infra/kyverno-policies/kustomization.yaml")
        self.assertNotIn("../kubescape/runtime/admission.yaml", policies["resources"])
        self.assertNotIn("infrastructure/kubescape-runtime-bindings-kustomization.yaml", root["resources"])
        self.assertFalse((ROOT / "clusters/home/infrastructure/kubescape-kustomization.yaml").exists())
        self.assertFalse((ROOT / "clusters/home/infrastructure/kubescape-runtime-bindings-kustomization.yaml").exists())
        child = read("scripts/ci/tests/fixtures/retired-kubescape/kubescape-kustomization.yaml")
        self.assertEqual(child["spec"]["path"], "./infra/kubescape")
        self.assertTrue(child["spec"]["prune"])
        retained = read("infra/kubescape/kustomization.yaml")
        self.assertEqual(set(retained["resources"]), {
            "namespace.yaml", "acceptance-namespace.yaml"})
        self.assertNotIn("configMapGenerator", retained)
        for path in ("namespace.yaml", "acceptance-namespace.yaml"):
            namespace = read("infra/kubescape/" + path)
            self.assertEqual(namespace["kind"], "Namespace")
            self.assertEqual(namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")
            self.assertEqual(namespace["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/prune"], "disabled")

    def test_retired_credentials_absent(self):
        for path in ("secrets/kustomization.yaml", "secrets/security-receiver-ca.enc.yaml",
                     "secrets/security-receiver-tls.enc.yaml"):
            self.assertFalse((ROOT / path).exists())

    def test_retired_runtime_hardening_exemption_absent(self):
        policies = list(yaml.safe_load_all((ROOT / "infra/kyverno-policies/policies/workloads.yaml").read_text()))
        policy = next(p for p in policies if p["metadata"]["name"] == "platform-pod-standards-require-runtime-hardening")
        conditions = {c["name"]: c["expression"] for c in policy["spec"]["matchConditions"]}
        self.assertNotIn("bounded-kubescape-node-agent", conditions)
        self.assertFalse(any("kubescape" in expression for expression in conditions.values()))
        self.assertEqual(policy["spec"]["validationActions"], ["Deny"])
        self.assertNotIn("bounded-kubescape-node-agent", (ROOT / "scripts/ci/kyverno/build.py").read_text())

    def test_historical_claims_are_not_recreated_and_policy_reporters_retained(self):
        for path, name, size in (
            ("infra/observability/security-incident-publisher/workload.yaml", "security-incident-publisher-state", "128Mi"),
        ):
            claim = read(path)
            self.assertEqual(claim["kind"], "PersistentVolumeClaim")
            self.assertEqual(claim["metadata"]["name"], name)
            self.assertEqual(claim["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/prune"], "disabled")
            self.assertEqual(claim["spec"]["resources"]["requests"]["storage"], size)
            self.assertEqual(claim["spec"]["storageClassName"], "longhorn")
        shared = read("infra/observability/security-incident-publisher/kustomization.yaml")
        self.assertNotIn("workload.yaml", shared["resources"])
        self.assertFalse((ROOT / "infra/kubescape/retained-receiver-state.yaml").exists())
        self.assertIn("policy-workload.yaml", shared["resources"])
        self.assertIn("admission-workload.yaml", shared["resources"])

    def test_monitoring_retirement(self):
        release = read("infra/observability/gatus-helmrelease.yaml")
        endpoints = release["spec"]["values"]["config"]["endpoints"]
        by_name = {ep["name"]: ep for ep in endpoints if ep.get("group") == "cluster"}
        for name in ("security-receiver-transport", "kubescape-assessments", "security-reporting",
                     "security-cve-reporting", "security-receiver-capacity"):
            self.assertNotIn(name, by_name)
        self.assertIn("kyverno-policy-assurance", by_name)
        self.assertEqual(by_name["security-policy-reporting"]["conditions"], [
            "[STATUS] == 200", "[BODY].kyvernoPublisher == healthy", "[BODY].kyvernoControllers == healthy"])

    def test_retired_schedulers_cannot_refresh_or_publish(self):
        for path in (".github/workflows/grype-database-refresh.yml",
                     ".github/workflows/security-remediation-candidates.yml"):
            workflow = read(path)
            # PyYAML 1.1 interprets the unquoted YAML 'on' key as True.
            triggers = workflow.get("on", workflow.get(True))
            self.assertEqual(set(triggers), {"workflow_dispatch"})
            self.assertEqual(workflow["permissions"], {"contents": "read"})
            source = (ROOT / path).read_text()
            for command in ("--prepare", "grype_propose.py", "--live", "WORKFLOW_PR_TOKEN",
                            "upload-artifact"):
                self.assertNotIn(command, source)

    def test_retired_image_workflows_cannot_publish_or_generate_candidates(self):
        for filename in ("kubescape-scanner-image.yml", "security-receiver-image.yml",
                         "security-native-exporter-render.yml"):
            path = ".github/workflows/" + filename
            workflow = read(path)
            self.assertEqual(workflow["permissions"], {"contents": "read"})
            triggers = workflow.get("on", workflow.get(True))
            self.assertIsNone(triggers["workflow_dispatch"])
            for job in workflow["jobs"].values():
                self.assertEqual(job.get("permissions", {"contents": "read"}), {"contents": "read"})
            source = (ROOT / path).read_text()
            for forbidden in ("docker build", "docker push", "crane push", "GHCR_TOKEN",
                              "packages: write", "upload-artifact", "build_candidate",
                              "build-image.py --output", "security_native_exporter_preflight.py --output",
                              "python3 scripts/ci/scan_image.py", "continue-on-error"):
                self.assertNotIn(forbidden, source)
            self.assertIn("test_kubescape_retirement.py", source)

    def test_retired_collector_source_and_fixtures_absent(self):
        for path in ("infra/kubescape/collector", "ops/security-collector",
                     "scripts/security_collector", "scripts/tests/fixtures/security-collector"):
            self.assertFalse((ROOT / path).exists(), path)
        self.assertFalse(list((ROOT / "scripts/tests").glob("test_security_collector*.py")))
        self.assertFalse((ROOT / ".github/workflows/security-collector-image.yml").exists())
        self.assertNotIn("ops/security-collector/acceptance", (ROOT / "scripts/ci/kustomize_inputs.py").read_text())

    def test_retired_receiver_source_and_manifests_absent(self):
        for path in ("infra/kubescape/receiver", "ops/security-receiver",
                     "scripts/security_receiver", "infra/kubescape/retained-receiver-state.yaml"):
            self.assertFalse((ROOT / path).exists(), path)
        self.assertFalse(list((ROOT / "scripts/tests").glob("test_security_receiver_*.py")))
