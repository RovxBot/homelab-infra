"""Offline budget/guardrail checks for deliberately inert StackRox qualification fixtures."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "ops/stackrox/qualification"

def read(name):
    return json.loads((FIXTURE / name).read_text())

def quantity(value, suffix):
    if not value.endswith(suffix):
        raise ValueError(value)
    return int(value[:-len(suffix)])

def memory_mi(value):
    return quantity(value, "Gi") * 1024 if value.endswith("Gi") else quantity(value, "Mi")

class StackRoxQualificationTest(unittest.TestCase):
    def setUp(self):
        self.central = read("central.json")["spec"]
        self.secured = read("secured-cluster.json")["spec"]
        self.contract = read("contract.json")

    def test_inert_and_not_approved(self):
        self.assertEqual(self.contract["status"], "qualification-only")
        self.assertTrue(all(v is False for v in self.contract["gates"].values()))
        self.assertFalse((FIXTURE / "kustomization.yaml").exists())
        self.assertFalse((ROOT / "ops/stackrox/kustomization.yaml").exists())
        for path in (ROOT / "clusters").rglob("*.yaml"):
            self.assertNotIn("ops/stackrox", path.read_text(), str(path))
        for path in (ROOT / "infra").rglob("kustomization.yaml"):
            self.assertNotIn("ops/stackrox", path.read_text(), str(path))

    def test_no_exposure_or_admission_enforcement(self):
        self.assertTrue(all(v["enabled"] is False for v in self.central["central"]["exposure"].values()))
        self.assertEqual(self.secured["admissionControl"]["enforcement"], "Disabled")
        self.assertEqual(self.secured["admissionControl"]["failurePolicy"], "Ignore")
        self.assertEqual(self.secured["scannerV4"]["scannerComponent"], "AutoSense")
        self.assertEqual(self.secured["perNode"]["collector"]["collection"], "CORE_BPF")
        self.assertEqual(self.secured["perNode"]["fileActivityMonitoring"]["mode"], "Disabled")

    def test_budget(self):
        c, s = self.central, self.secured
        parts = [c["central"], c["central"]["db"], c["centralWorker"], c["configAsCode"],
                 c["scannerV4"]["indexer"], c["scannerV4"]["matcher"], c["scannerV4"]["db"],
                 s["sensor"], s["admissionControl"]]
        for name in ("indexer", "matcher"):
            self.assertEqual(c["scannerV4"][name]["scaling"], {"autoScaling": "Disabled", "replicas": 1})
        self.assertEqual(s["admissionControl"]["replicas"], 1)
        for _ in range(self.contract["capacitySnapshot"]["nodeCount"]):
            parts.extend(s["perNode"][name] for name in ("collector", "compliance", "nodeInventory"))
        cpu, mem = self.contract["operatorReserve"]["cpuMillis"], self.contract["operatorReserve"]["memoryMi"]
        for part in parts:
            requests, limits = part["resources"]["requests"], part["resources"]["limits"]
            cores = quantity(requests["cpu"], "m")
            ram = memory_mi(requests["memory"])
            self.assertGreater(cores, 0)
            self.assertGreater(ram, 0)
            self.assertLessEqual(cores, quantity(limits["cpu"], "m"))
            self.assertLessEqual(ram, memory_mi(limits["memory"]))
            cpu += cores
            mem += ram
        self.assertEqual(cpu, self.contract["expected"]["cpuMillis"])
        self.assertEqual(mem, self.contract["expected"]["memoryMi"])
        self.assertLess(cpu, self.contract["capacitySnapshot"]["conservativeN1AvailableCpuMillis"])
        self.assertLess(mem, self.contract["capacitySnapshot"]["conservativeN1AvailableMemoryMi"])
        sizes = [c["central"]["db"]["persistence"]["persistentVolumeClaim"],
                 c["scannerV4"]["db"]["persistence"]["persistentVolumeClaim"]]
        self.assertEqual(sum(quantity(p["size"], "Gi") for p in sizes), self.contract["expected"]["logicalStorageGi"])
        self.assertTrue(all(p["storageClassName"] == "longhorn" for p in sizes))
        self.assertEqual(self.contract["expected"]["nominalReplicaStorageGi"], 3 * self.contract["expected"]["logicalStorageGi"])
