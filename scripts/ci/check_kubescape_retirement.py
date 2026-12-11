"""Fail closed on unexpected retained resources or reactivated retired workloads."""
import json
from pathlib import Path
import sys
import yaml

def docs(path):
    return [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict)]

def ident(d):
    m = d["metadata"]
    return d["kind"], m.get("namespace", ""), m["name"]

def require(condition, message):
    if not condition:
        raise SystemExit(message)

def main(directory):
    retained = docs(directory / "retained.yaml")
    expected = {("Namespace", "", "kubescape"), ("Namespace", "", "kubescape-runtime-test")}
    require(len(retained) == len(expected) and set(map(ident, retained)) == expected,
            "Unexpected scanner or missing retained resource")
    for d in retained:
        require(d["metadata"]["labels"].get("pod-security.kubernetes.io/enforce") == "restricted",
                "Retired namespace must enforce restricted PSA")
        require(d["metadata"]["annotations"].get("kustomize.toolkit.fluxcd.io/prune") == "disabled",
                "Retained resource lacks prune protection")
    root = docs(directory / "root.yaml")
    for name in ("kubescape", "kubescape-runtime-bindings"):
        require(("Kustomization", "flux-system", name) not in set(map(ident, root)),
                "Retired owner remains active: " + name)
    policies = docs(directory / "policies.yaml")
    require(("ValidatingPolicy", "", "kubescape-runtime-boundary") not in set(map(ident, policies)),
            "Retired runtime boundary still rendered")
    infra = docs(directory / "infra.yaml")
    by_id = {ident(d): d for d in infra}
    require(("CronJob", "monitoring", "security-incident-publisher") not in by_id, "Publisher still active")
    for name in ("security-policy-publisher", "security-admission-observer"):
        require(("CronJob", "monitoring", name) in by_id, "Independent reporter missing")
    require(("PersistentVolumeClaim", "monitoring", "security-incident-publisher-state") not in by_id,
            "Retired native publisher claim still managed")
    for name in ("security-policy-publisher-state", "security-admission-observer-state"):
        claim = by_id[("PersistentVolumeClaim", "monitoring", name)]
        require(claim["metadata"]["annotations"].get("kustomize.toolkit.fluxcd.io/prune") == "disabled",
                "Publisher PVC lost retention")
    receipt = json.loads((directory / "graph.json").read_text())
    # check_production_graph.py already rejects all unreviewed duplicate owners.
    # The existing exact two-owner Namespace/wotlk contract is intentionally retained.
    require(all(entry["identity"] == ["", "Namespace", "", "wotlk"]
                for entry in receipt["duplicateIdentities"]), "Unexpected duplicate production ownership")
    require(not any(x["name"] in {"kubescape", "kubescape-runtime-bindings"} for x in receipt["owners"]),
            "Retired runtime owner reachable in production graph")
    print("Verified retired owners and boundary absent; historical restricted namespaces and independent reporter claims preserved.")

if __name__ == "__main__":
    main(Path(sys.argv[1]))
