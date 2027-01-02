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
    root = docs(directory / "root.yaml")
    for name in ("kubescape", "kubescape-runtime-bindings"):
        require(("Kustomization", "flux-system", name) not in set(map(ident, root)),
                "Retired owner remains active: " + name)
    policies = docs(directory / "policies.yaml")
    require(("ValidatingPolicy", "", "kubescape-runtime-boundary") not in set(map(ident, policies)),
            "Retired runtime boundary still rendered")
    policy_resources = {ident(d): d for d in policies}
    sync_resources = ("CronJob", "ConfigMap", "ServiceAccount", "ClusterRole", "ClusterRoleBinding")
    require(not any(kind in sync_resources and name == "kyverno-github-issue-sync"
                    for kind, _, name in policy_resources), "Retired Kyverno GitHub writer still managed")
    assurance = policy_resources[("CronJob", "kyverno", "kyverno-policy-assurance")]["spec"]
    require(assurance["schedule"] == "25 * * * *" and assurance["timeZone"] == "Etc/UTC"
            and assurance.get("suspend") is False and assurance["concurrencyPolicy"] == "Forbid"
            and 10 <= assurance.get("startingDeadlineSeconds", 0) < 3600,
            "Assurance must run hourly with a bounded start delay")
    infra = docs(directory / "infra.yaml")
    by_id = {ident(d): d for d in infra}
    require(("CronJob", "monitoring", "security-incident-publisher") not in by_id, "Publisher still active")
    for name in ("security-policy-publisher", "security-admission-observer"):
        require(("CronJob", "monitoring", name) not in by_id, "Retired reporter still active")
    require(("PersistentVolumeClaim", "monitoring", "security-incident-publisher-state") not in by_id,
            "Retired native publisher claim still managed")
    for name in ("security-policy-publisher-state", "security-admission-observer-state"):
        require(("PersistentVolumeClaim", "monitoring", name) not in by_id,
                "Retired publisher claim still managed")
    receipt = json.loads((directory / "graph.json").read_text())
    # check_production_graph.py already rejects all unreviewed duplicate owners.
    # The existing exact two-owner Namespace/wotlk contract is intentionally retained.
    require(all(entry["identity"] == ["", "Namespace", "", "wotlk"]
                for entry in receipt["duplicateIdentities"]), "Unexpected duplicate production ownership")
    require(not any(x["name"] in {"kubescape", "kubescape-runtime-bindings"} for x in receipt["owners"]),
            "Retired runtime owner reachable in production graph")
    require(not any(path == "infra/kubescape" or path.startswith("infra/kubescape/")
                    for path in receipt["roots"]), "Retired scanner render root present")
    require(not any(x["path"].startswith("./infra/kubescape") for x in receipt["owners"]),
            "Retired scanner source path reachable")
    print("Verified retired owners, source roots and boundary absent; retired reporter claims absent.")

if __name__ == "__main__":
    main(Path(sys.argv[1]))
