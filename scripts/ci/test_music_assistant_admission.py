#!/usr/bin/env python3
"""Exercise the scoped host-network exception and compensating Pod policy."""
import argparse
import copy
from pathlib import Path
import subprocess
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "apps/music-assistant/foundation/guard.yaml"
POLICY = ROOT / "infra/kyverno-policies/policies/workloads.yaml"
EXCEPTIONS = ROOT / "infra/kyverno-policies/exceptions/exceptions.yaml"
CONTROLLER = "system:serviceaccount:kube-system:replicaset-controller"


def evaluate(kyverno, policy, resources, tmp, username=CONTROLLER, exceptions=None):
    resource_file = tmp / "resources.yaml"
    resource_file.write_text(yaml.safe_dump_all(resources))
    user_file = tmp / "userinfo.yaml"
    user_file.write_text(yaml.safe_dump({
        "apiVersion": "cli.kyverno.io/v1alpha1",
        "kind": "UserInfo",
        "metadata": {"name": "test"},
        "userInfo": {"username": username},
    }))
    command = [kyverno, "apply", str(policy), "--resource", str(resource_file),
               "--userinfo", str(user_file), "--policy-report"]
    if exceptions:
        command += ["--exceptions", str(exceptions)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    reports = list(yaml.safe_load_all(result.stdout))
    rows = [row for report in reports if report for row in report.get("results", [])]
    assert rows and all(row["result"] not in ("error", "warn") for row in rows), (
        result.stdout + result.stderr)
    return {(row["resources"][0]["namespace"], row["resources"][0]["name"], row["policy"]):
            row["result"] for row in rows}


def main(kyverno):
    rendered = subprocess.check_output(
        ["kustomize", "build", str(ROOT / "apps/music-assistant")], text=True)
    deployment = next(d for d in yaml.safe_load_all(rendered) if d["kind"] == "Deployment")
    template = deployment["spec"]["template"]
    namespace = deployment["metadata"]["namespace"]
    pod = {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": dict(template["metadata"], name="music-assistant-valid", namespace=namespace,
                         ownerReferences=[{"apiVersion": "apps/v1", "kind": "ReplicaSet",
                                           "name": "music-assistant-test", "uid": "test-uid",
                                           "controller": True, "blockOwnerDeletion": True}]),
        "spec": template["spec"],
    }
    cases = {
        "root": lambda d: d["spec"]["securityContext"].update(runAsUser=0),
        "privileged": lambda d: d["spec"]["containers"][0]["securityContext"].update(privileged=True),
        "direct": lambda d: d["metadata"].pop("ownerReferences"),
        "hostpath": lambda d: d["spec"]["volumes"].append({"name": "host", "hostPath": {"path": "/"}}),
        "ephemeral": lambda d: d["spec"].update(ephemeralContainers=[{"name": "debug", "image": "alpine"}]),
        "extra-capabilities": lambda d: d["spec"]["containers"][0]["securityContext"]["capabilities"].update(add=["NET_ADMIN"]),
        "exec-probe": lambda d: d["spec"]["containers"][0].update(livenessProbe={"exec": {"command": ["true"]}}),
    }
    resources = [pod]
    for name, mutate in cases.items():
        candidate = copy.deepcopy(pod)
        candidate["metadata"]["name"] = name
        mutate(candidate)
        resources.append(candidate)
    guard_name = namespace + "/music-assistant-pods"
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        rows = evaluate(kyverno, GUARD, resources, tmp)
        expected = {(namespace, "music-assistant-valid", guard_name): "pass"}
        expected.update({(namespace, name, guard_name): "fail" for name in cases})
        assert rows == expected, rows
        wrong_user = evaluate(kyverno, GUARD, [pod], tmp, username="ordinary-user")
        assert wrong_user == {(namespace, "music-assistant-valid", guard_name): "fail"}, wrong_user
        adjacent = copy.deepcopy(deployment)
        adjacent["metadata"]["name"] = "other"
        outside = copy.deepcopy(deployment)
        outside["metadata"]["namespace"] = "other"
        rows = evaluate(kyverno, POLICY, [deployment, adjacent, outside], tmp, exceptions=EXCEPTIONS)
        host_policy = "platform-pod-standards-disallow-host-network"
        assert rows[(namespace, "music-assistant", host_policy)] == "skip", rows
        assert rows[(namespace, "other", host_policy)] == "fail", rows
        assert rows[("other", "music-assistant", host_policy)] == "fail", rows
        assert all(value == "pass" for (ns, name, policy), value in rows.items()
                   if ns == namespace and name == "music-assistant" and policy != host_policy), rows
    print("Music Assistant admission: valid Pod/Deployment pass; seven unsafe Pod shapes, "
          "wrong identity and two adjacent host-network exceptions denied.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kyverno", required=True)
    main(parser.parse_args().kyverno)
