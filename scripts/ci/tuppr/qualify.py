#!/usr/bin/env python3
"""Validate immutable release artifacts and inactive plans without cluster credentials."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import urllib.parse
import urllib.request
import yaml
from jsonschema import Draft7Validator

# Upstream CRD uses the YAML 1.1 special scalar `=` for a string default.
yaml.SafeLoader.add_constructor('tag:yaml.org,2002:value', yaml.SafeLoader.construct_scalar)

ROOT = Path(__file__).resolve().parents[3]
TUPPR = ROOT / "infra/tuppr"
STAGE = ROOT / "ops/tuppr/stage2"
REGISTRY = "https://ghcr.io"
SUSPEND = "tuppr.home-operations.com/suspend"
ALL_NODES = {"metal0", "metal2", "metal3", "metal4", "metal5", "metal6", "metal7", "metal8"}


def load(path):
    return yaml.safe_load(path.read_text())


def check_network_policies(docs):
    expected = {
        "tuppr-default-deny": ("networking.k8s.io/v1", "NetworkPolicy"),
        "tuppr-controller": ("cilium.io/v2", "CiliumNetworkPolicy"),
        "tuppr-upgrade-jobs": ("cilium.io/v2", "CiliumNetworkPolicy"),
        "tuppr-kubernetes-upgrade-api": ("cilium.io/v2", "CiliumNetworkPolicy"),
    }
    assert len(docs) == len(expected)
    by_name = {doc["metadata"]["name"]: doc for doc in docs}
    assert set(by_name) == set(expected)
    for name, (api, kind) in expected.items():
        doc = by_name[name]
        assert doc["apiVersion"] == api and doc["kind"] == kind
        assert doc["metadata"]["namespace"] == "system-upgrade"
    assert by_name["tuppr-default-deny"]["spec"] == {
        "podSelector": {}, "policyTypes": ["Ingress", "Egress"],
        "ingress": [], "egress": [],
    }
    for name in ("tuppr-controller", "tuppr-upgrade-jobs", "tuppr-kubernetes-upgrade-api"):
        spec = by_name[name]["spec"]
        assert spec["endpointSelector"]["matchLabels"]
        assert spec.get("ingress") or spec.get("egress")
        assert not ({"ingressDeny", "egressDeny", "enableDefaultDeny"} & spec.keys())

    assert by_name["tuppr-kubernetes-upgrade-api"]["spec"] == {
        "endpointSelector": {"matchLabels": {
            "homelab.cooked.beer/tuppr-role": "upgrade",
            "app.kubernetes.io/part-of": "tuppr",
            "app.kubernetes.io/name": "kubernetes-upgrade",
            "app.kubernetes.io/instance": "stage3-kubernetes-135",
            "homelab.cooked.beer/tuppr-kubernetes-api": "v1.35.12",
            "io.cilium.k8s.policy.serviceaccount": "default",
        }},
        "egress": [
            {"toCIDR": ["10.96.0.1/32"],
             "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]},
            {"toEntities": ["kube-apiserver"],
             "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"},
                                    {"port": "6443", "protocol": "TCP"}]}]},
        ],
    }


def check_kubernetes_plan(plan, schema, health_checks):
    assert plan["apiVersion"] == "tuppr.home-operations.com/v1alpha1"
    assert plan["kind"] == "KubernetesUpgrade"
    assert plan["metadata"] == {"name": "stage3-kubernetes-135",
                                "annotations": {SUSPEND: "true"}}
    spec = plan["spec"]
    validator = Draft7Validator(strict_schema(schema["properties"]["spec"]))
    validator.validate(spec)
    assert spec == {
        "kubernetes": {"version": "v1.35.12", "endpoint": "https://10.96.0.1:443"},
        "talosctl": {"image": {"repository": "ghcr.io/siderolabs/talosctl",
                               "tag": "v1.13.14", "pullPolicy": "IfNotPresent"}},
        "healthChecks": health_checks,
    }
    for forbidden in ("parallelism", "nodeSelector", "policy"):
        assert not validator.is_valid({**spec, forbidden: {}})


def check_kubernetes_job_contract():
    policies = list(yaml.safe_load_all((TUPPR / "job-mutation.yaml").read_text()))
    assert [p["metadata"]["name"] for p in policies] == [
        "tuppr-stage2-job-hardening", "tuppr-kubernetes135-job-hardening"]
    policy = policies[1]["spec"]
    condition = policy["matchConditions"][0]["expression"]
    for required in ("request.namespace == 'system-upgrade'",
                     "request.userInfo.username == 'system:serviceaccount:system-upgrade:tuppr'",
                     "o.kind == 'KubernetesUpgrade'", "o.name == 'stage3-kubernetes-135'",
                     "'upgrade-k8s'", "'--to=v1.35.12'",
                     "'--endpoint=https://10.96.0.1:443'"):
        assert required in condition
    patch = policy["mutations"][0]["jsonPatch"]["expression"]
    assert "ghcr.io/siderolabs/talosctl:v1.13.14@sha256:b5dcfbb7c52fc889298863e7c4808ea480990b9efd3f09e0901d1da7ec3823c2" in patch
    assert "/spec/template/spec/automountServiceAccountToken', value: false" in patch
    assert "/spec/template/spec/containers/0/resources/limits/cpu', value: '1'" in patch
    assert "/spec/template/metadata/labels/homelab.cooked.beer~1tuppr-kubernetes-api', value: 'v1.35.12'" in patch
    job = load(STAGE / "kubernetes-job-dry-run.yaml")
    pod = job["spec"]["template"]
    assert job["metadata"]["ownerReferences"][0]["name"] == "stage3-kubernetes-135"
    assert pod["metadata"]["labels"]["app.kubernetes.io/name"] == "kubernetes-upgrade"
    container = pod["spec"]["containers"][0]
    assert container["name"] == "upgrade-k8s"
    assert container["image"] == "ghcr.io/siderolabs/talosctl:v1.13.14"
    assert container["args"] == ["upgrade-k8s", "--endpoints=192.168.1.190",
                                  "--nodes=192.168.1.190", "--to=v1.35.12",
                                  "--endpoint=https://10.96.0.1:443"]


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def registry(repo, ref, expected):
    token_url = REGISTRY + "/token?" + urllib.parse.urlencode({
        "service": "ghcr.io", "scope": f"repository:{repo}:pull"
    })
    with urllib.request.urlopen(token_url, timeout=60) as response:
        token = json.load(response)["token"]
    headers = {"Authorization": "Bearer " + token, "Accept":
               "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json"}
    def get(path):
        request = urllib.request.Request(f"{REGISTRY}/v2/{repo}/{path}", headers=headers)
        with urllib.request.urlopen(request, timeout=90) as response:
            return response.read()
    data = get("manifests/" + ref)
    assert sha(data) == expected, f"registry digest mismatch: {repo}:{ref}"
    return json.loads(data), get


def strict_schema(schema):
    # Kubernetes structural schemas prune unspecified fields. Reject them in CI.
    if isinstance(schema, dict):
        schema = {key: strict_schema(value) for key, value in schema.items()}
        if schema.get("type") == "object" and "properties" in schema:
            schema.setdefault("additionalProperties", False)
    elif isinstance(schema, list):
        schema = [strict_schema(value) for value in schema]
    return schema


def check_plan(plan, schema):
    assert plan["apiVersion"] == "tuppr.home-operations.com/v1alpha1"
    assert plan["kind"] == "TalosUpgrade"
    assert plan["metadata"]["annotations"][SUSPEND] == "true"
    Draft7Validator(strict_schema(schema["properties"]["spec"])).validate(plan["spec"])
    spec = plan["spec"]
    assert spec["talos"] == {"version": "v1.13.14", "prePull": True}
    assert spec["talosctl"]["image"]["tag"] == spec["talos"]["version"]
    assert spec["parallelism"] == 1
    assert spec["policy"]["force"] is False
    assert spec["policy"]["nodrain"] is False
    assert spec["policy"]["waitForVolumeDetach"] is True
    assert spec["policy"]["placement"] == "hard"
    assert spec["policy"]["stage"] is False
    assert not spec.get("hooks")
    assert {x["name"] for x in spec["healthChecks"] if x["apiVersion"] == "v1" and x["kind"] == "Node"} == ALL_NODES
    assert any(x["kind"] == "Volume" and "detached" in x["expr"] for x in spec["healthChecks"])
    selector = spec["nodeSelector"]["matchExpressions"]
    assert len(selector) == 1 and selector[0]["key"] == "kubernetes.io/hostname" and selector[0]["operator"] == "In"
    return set(selector[0]["values"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--chart", type=Path, help="locally downloaded, independently verified OCI chart layer")
    parser.add_argument("--helm", default="helm")
    args = parser.parse_args()
    source = load(TUPPR / "ocirepository.yaml")["spec"]["ref"]
    release = load(TUPPR / "helmrelease.yaml")
    root = load(ROOT / "clusters/home/kustomization.yaml")
    assert "infrastructure/tuppr-source.yaml" in root["resources"]
    assert "infrastructure/tuppr-kustomization.yaml" in root["resources"]
    git_source = load(ROOT / "clusters/home/infrastructure/tuppr-source.yaml")
    assert git_source["apiVersion"] == "source.toolkit.fluxcd.io/v1"
    assert git_source["kind"] == "GitRepository"
    assert git_source["metadata"] == {"name": "tuppr", "namespace": "flux-system"}
    assert git_source["spec"] == {"interval": "10m",
                                 "url": "https://github.com/RovxBot/homelab-infra.git",
                                 "ref": {"branch": "main"}}
    flux = load(ROOT / "clusters/home/infrastructure/tuppr-kustomization.yaml")
    assert flux["spec"]["suspend"] is True and flux["spec"]["path"] == "./infra/tuppr"
    assert flux["spec"]["sourceRef"] == {"kind": "GitRepository", "name": "tuppr", "namespace": "flux-system"}
    assert flux["spec"]["dependsOn"] == [{"name": "cilium"}]
    assert flux["spec"]["prune"] is False
    check_network_policies(list(yaml.safe_load_all((TUPPR / "networkpolicy.yaml").read_text())))
    assert set(load(TUPPR / "kustomization.yaml")["resources"]) == {
        "namespace.yaml", "networkpolicy.yaml", "job-mutation.yaml", "ocirepository.yaml", "helmrelease.yaml"}
    check_kubernetes_job_contract()
    inventory = load(STAGE / "inventory.yaml")
    assert set(inventory["profiles"]["gpu"]["nodes"]) == {"metal4"}
    assert set(inventory["profiles"]["standard"]["nodes"]) == ALL_NODES - {"metal4"}
    assert inventory["profiles"]["gpu"]["schematic"] != inventory["profiles"]["standard"]["schematic"]
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        if args.chart:
            chart = args.chart
        else:
            manifest, get = registry("home-operations/charts/tuppr", source["tag"], source["digest"])
            layer = next(x for x in manifest["layers"] if x["mediaType"] == "application/vnd.cncf.helm.chart.content.v1.tar+gzip")
            layer_bytes = get("blobs/" + layer["digest"])
            assert sha(layer_bytes) == layer["digest"]
            chart = tmp / "chart.tgz"
            chart.write_bytes(layer_bytes)
        values = tmp / "values.yaml"
        values.write_text(yaml.safe_dump(release["spec"]["values"]))
        rendered = subprocess.check_output([args.helm, "template", "tuppr", str(chart), "--namespace", "system-upgrade", "--kube-version", "1.34.1", "--include-crds", "-f", str(values)], text=True)
        docs = [d for d in yaml.safe_load_all(rendered) if d]
        crds = {d["spec"]["names"]["kind"]: d for d in docs if d["kind"] == "CustomResourceDefinition"}
        assert set(crds) == {"TalosUpgrade", "KubernetesUpgrade"}
        for crd in crds.values():
            assert crd["spec"]["scope"] == "Cluster"
            assert [v["name"] for v in crd["spec"]["versions"] if v["served"]] == ["v1alpha1"]
        schema = crds["TalosUpgrade"]["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
        canary = load(STAGE / "canary.yaml")
        remaining = load(STAGE / "remaining.yaml")
        assert check_plan(canary, schema) == {"metal5"}
        assert check_plan(remaining, schema) == ALL_NODES - {"metal5"}
        kubernetes_schema = crds["KubernetesUpgrade"]["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
        check_kubernetes_plan(load(STAGE / "kubernetes-135.yaml"), kubernetes_schema, canary["spec"]["healthChecks"])
        # Deliberate unknown-field rejection (Kubernetes would otherwise prune).
        bad = json.loads(json.dumps(canary))
        bad["spec"]["concurrency"] = 2
        assert not Draft7Validator(strict_schema(schema["properties"]["spec"])).is_valid(bad["spec"])
        deployment = next(d for d in docs if d["kind"] == "Deployment")
        pod = deployment["spec"]["template"]
        manager = pod["spec"]["containers"][0]
        assert deployment["spec"]["replicas"] == 2
        assert pod["metadata"]["labels"]["homelab.cooked.beer/owner"] == "platform"
        assert "@sha256:" in manager["image"] and manager["resources"]["limits"]["cpu"]
        assert manager["securityContext"]["allowPrivilegeEscalation"] is False
        assert manager["readinessProbe"] and manager["livenessProbe"]
        assert pod["spec"]["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
        assert any(d["apiVersion"] == "talos.dev/v1alpha1" and d["spec"]["roles"] == ["os:admin"] for d in docs)
        role = next(d for d in docs if d["kind"] == "ClusterRole")
        assert all("*" not in rule["resources"] and "secrets" not in rule["resources"] for rule in role["rules"])
        if not args.chart:
            controller_ref = manager["image"].split("@")[1]
            registry("home-operations/tuppr", source["tag"], controller_ref)
            registry("siderolabs/talosctl", "v1.13.14", "sha256:b5dcfbb7c52fc889298863e7c4808ea480990b9efd3f09e0901d1da7ec3823c2")
    print("PASS: pinned artifacts, Helm render at Kubernetes 1.34.1, both exact CRDs, suspended plan schemas and safety invariants. Live CEL admission and network qualification remain required.")


if __name__ == "__main__":
    main()
