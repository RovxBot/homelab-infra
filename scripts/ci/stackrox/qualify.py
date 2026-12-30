#!/usr/bin/env python3
"""Qualify StackRox admission offline. Requires Go 1.27.3+, curl, OpenSSL and PyYAML."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
STACKROX = ROOT / "infra/stackrox"
FOUNDATION = STACKROX / "foundation"
STACKROX_COMMIT = "d9adae85551f6842f54e9c5db3647f8474b90489"
KYVERNO_COMMIT = "f666af06e9bd310c7e730f1523c0430e90371a89"
KUBE_VERSION = "1.35.12"
OPERATOR = "system:serviceaccount:stackrox-operator:stackrox-operator-controller-manager"
DAEMON = "system:serviceaccount:kube-system:daemon-set-controller"
REPLICA = "system:serviceaccount:kube-system:replicaset-controller"
OTHER = "system:serviceaccount:stackrox:qualification-writer"
GUARD = "stackrox-pods"
HARDENING = "platform-pod-standards-require-runtime-hardening"
CA_HASH = "app.stackrox.io/config-hash"
DS_GENERATION = "deprecated.daemonset.template.generation"
POD_GENERATION = "pod-template-generation"


def source(work, repository, commit):
    archive = work / f"{repository.split('/')[-1]}-{commit}.tar.gz"
    if not archive.exists():
        candidate = archive.with_suffix(".download")
        subprocess.run(
            ["curl", "--fail", "--silent", "--show-error", "--location", "--max-time", "120",
             "--output", candidate, f"https://codeload.github.com/{repository}/tar.gz/{commit}"],
            check=True,
        )
        candidate.rename(archive)
    checkout = work / archive.name.removesuffix(".tar.gz")
    if not checkout.exists():
        with tarfile.open(archive) as tar:
            tar.extractall(work, filter="data")
    return checkout


def build(work, checkout, helper, target, *options, package="."):
    shutil.copyfile(HERE / helper, checkout / package / "main.go")
    subprocess.run(
        ["go", "build", *options, "-o", str(work / target), package], cwd=checkout,
        env={**os.environ, "CGO_ENABLED": "0", "GOWORK": "off"}, check=True,
    )


def render(work):
    upstream = source(work, "stackrox/stackrox", STACKROX_COMMIT)
    package = "./operator/homelab-qualification"
    (upstream / package).mkdir(exist_ok=True)
    version_pkg = "github.com/stackrox/rox/pkg/version/internal"
    fact = (upstream / "FACT_VERSION").read_text().strip()
    build(work, upstream, "render.go", "render", "-tags", "release",
          "-ldflags", f"-X {version_pkg}.MainVersion=5.0.2 -X {version_pkg}.FactVersion={fact}",
          package=package)
    ca = work / "test-ca.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=StackRox offline fixture",
         "-keyout", os.devnull, "-out", str(ca)], check=True, capture_output=True,
    )
    release = next(d for d in yaml.safe_load_all((STACKROX / "operator/release.yaml").read_text())
                   if d["kind"] == "HelmRelease")
    assert release["spec"]["chart"]["spec"]["version"] == "5.0.2"
    overrides = release["spec"]["values"]["manager"]["envOverrides"]
    pins = {key: value for key, value in overrides.items() if key.startswith("RELATED_IMAGE_")}
    # Keep ambient ROX_ and RELATED_IMAGE_ values out of the release render.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ROX_", "RELATED_IMAGE_"))}
    output = subprocess.check_output(
        [work / "render", STACKROX / "central/central.yaml",
         STACKROX / "secured-cluster/secured-cluster.yaml", ca],
        env={**env, **pins, "ROX_IMAGE_FLAVOR": "opensource"}, text=True,
    )
    (work / "render.jsonl").write_text(output)
    docs = [json.loads(line) for line in output.splitlines() if line.strip()]
    workloads = [d for d in docs if d["kind"] in {"Deployment", "DaemonSet"}]
    images = {c["image"] for d in workloads for key in ("containers", "initContainers")
              for c in d["spec"]["template"]["spec"].get(key, [])}
    assert images == set(pins.values()), "Rendered operand images differ from Flux pins"
    check_enrollment(workloads, docs)
    return output


def check_enrollment(workloads, docs):
    expected = {
        "sensor": {"sensor": ("750m", "2Gi", "2", "4Gi")},
        "admission-control": {"admission-control": ("50m", "128Mi", "250m", "512Mi")},
        "collector": {"collector": ("60m", "384Mi", "750m", "1Gi"),
                      "compliance": ("60m", "384Mi", "500m", "512Mi")},
    }
    operands = {d["metadata"]["name"]: d for d in workloads if d["metadata"]["name"] in expected}
    assert set(operands) == set(expected)
    for name, workload in operands.items():
        pod = workload["spec"]["template"]["spec"]
        assert workload["kind"] == ("DaemonSet" if name == "collector" else "Deployment")
        assert workload["spec"].get("replicas") == (None if name == "collector" else 1)
        assert not pod.get("overhead") and not pod.get("resources")
        containers = {c["name"]: c["resources"] for c in pod["containers"]}
        assert set(containers) == set(expected[name])
        for container, (cpu, memory, cpu_limit, memory_limit) in expected[name].items():
            assert containers[container] == {"requests": {"cpu": cpu, "memory": memory},
                                             "limits": {"cpu": cpu_limit, "memory": memory_limit}}
        init = {c["name"]: c["resources"] for c in pod.get("initContainers", [])}
        assert init == ({"crs": {"requests": {"cpu": "400m", "memory": "200Mi"},
                               "limits": {"cpu": "1000m", "memory": "1Gi"}}} if name == "sensor" else {})
    webhook, = (d for d in docs if d["kind"] == "ValidatingWebhookConfiguration")
    hook, = webhook["webhooks"]
    assert hook["name"] == "k8sevents.stackrox.io" and hook["failurePolicy"] == "Ignore"
    rule, = hook["rules"]
    assert rule["operations"] == ["CONNECT"]
    assert hook["clientConfig"]["service"]["path"] == "/events"
    assert not any(d["kind"] in {"MutatingWebhookConfiguration", "HorizontalPodAutoscaler"} for d in docs)
    print("Rendered enrollment at eight nodes: 1760m/8320Mi requests; 12250m/16896Mi limits")


def admission_shapes(work, rendered):
    module = work / "kube-admission"
    module.mkdir(exist_ok=True)
    staging = ("api", "apimachinery", "apiserver", "apiextensions-apiserver", "client-go",
               "component-base", "component-helpers", "controller-manager", "kubelet", "cri-api")
    staging_version = "0." + KUBE_VERSION.split(".", 1)[1]
    (module / "go.mod").write_text(
        f"module stackrox-admission-shapes\n\ngo 1.24.0\n\n"
        f"require k8s.io/kubernetes v{KUBE_VERSION}\n"
        f"require k8s.io/pod-security-admission v{staging_version}\n"
        + "".join(f"replace k8s.io/{name} => k8s.io/{name} v{staging_version}\n" for name in staging)
    )
    build(work, module, "admission-shapes.go", "shape", "-mod=mod")
    output = subprocess.check_output([work / "shape"], input=rendered, text=True)
    (work / "admission.jsonl").write_text(output)
    return [json.loads(line) for line in output.splitlines()]


def change(document, path, value):
    mutated = deepcopy(document)
    location = mutated
    for key in path[:-1]:
        location = location[key]
    location[path[-1]] = value
    return mutated


def corpus(documents):
    ds, rolled_ds = (d for d in documents if d["kind"] == "DaemonSet")
    assert all(d["metadata"]["name"] == "collector" for d in (ds, rolled_ds))
    assert [d["metadata"]["annotations"][DS_GENERATION] for d in (ds, rolled_ds)] == ["1", "2"]
    collector, rolled_pod = (d for d in documents if d["kind"] == "Pod"
                             and d["metadata"]["labels"]["app"] == "collector")
    assert [d["metadata"]["labels"][POD_GENERATION] for d in (collector, rolled_pod)] == ["1", "2"]
    pods = {d["metadata"]["labels"]["app"]: d for d in documents
            if d["kind"] == "Pod" and d["metadata"]["labels"]["app"] != "collector"}
    assert set(pods) == {"central", "central-db", "central-worker", "config-controller",
                         "scanner-v4-db", "scanner-v4-indexer", "scanner-v4-matcher", "sensor", "admission-control"}
    central = pods["central"]
    cases = []

    def add(name, document, username, expected="fail", *, operation="CREATE", old=None,
            subresource="", exception=False, hardening=None):
        kind = document["kind"]
        group, resource = {"Pod": ("", "pods"), "ConfigMap": ("", "configmaps"),
                           "DaemonSet": ("apps", "daemonsets")}[kind]
        cases.append(({
            "name": name,
            "request": {
                "kind": {"group": group, "version": "v1", "kind": kind},
                "resource": {"group": group, "version": "v1", "resource": resource},
                "subResource": subresource, "operation": operation, "dryRun": True,
                "namespace": document["metadata"]["namespace"], "name": document["metadata"]["name"],
                "userInfo": {"username": username}, "object": document, "oldObject": old,
            },
        }, expected, exception, hardening))

    add("operator-create", ds, OPERATOR, "pass", exception=True, hardening="fail")
    add("operator-reconcile", ds, OPERATOR, "pass", operation="UPDATE", old=ds, exception=True)
    ds_ca = ("spec", "template", "metadata", "annotations", CA_HASH)
    pod_ca = ("metadata", "annotations", CA_HASH)
    add("operator-ca-rotation", rolled_ds, OPERATOR, "pass",
        operation="UPDATE", old=ds, exception=True)
    add("daemon-invalid-ca-hash", change(ds, ds_ca, "invalid"), OPERATOR, hardening="fail")
    add("daemon-missing-ca-hash", change(ds, ds_ca[:-1], {
        k: v for k, v in ds["spec"]["template"]["metadata"]["annotations"].items() if k != CA_HASH
    }), OPERATOR, hardening="fail")
    add("daemon-status", ds, DAEMON, None, operation="UPDATE", old=ds, subresource="status")
    add("collector-create", collector, DAEMON, "pass")
    add("collector-create-after-rollout", rolled_pod, DAEMON, "pass")
    add("collector-new-ca-hash", change(collector, pod_ca, "a" * 64), DAEMON, "pass")
    add("collector-invalid-ca-hash", change(collector, pod_ca, "invalid"), DAEMON)
    add("collector-ca-hash-label", change(
        collector, ("metadata", "labels", CA_HASH), collector["metadata"]["annotations"][CA_HASH]), DAEMON)
    alternate = json.loads(json.dumps(collector).replace(collector["spec"]["volumes"][-1]["name"],
                                                        "kube-api-access-2bcdf"))
    add("collector-new-token-name", alternate, DAEMON, "pass")
    scheduled = change(collector, ("spec", "nodeName"), "qualification-node")
    versioned = change(scheduled, ("metadata", "resourceVersion"), "43")
    add("collector-metadata-bookkeeping", versioned, DAEMON, "pass", operation="UPDATE", old=scheduled)
    add("collector-change-ca-hash", change(scheduled, pod_ca, "a" * 64), OTHER, operation="UPDATE", old=scheduled)
    add("explicit-node-on-create", scheduled, DAEMON)
    add("collector-status", scheduled, OTHER, None, operation="UPDATE", old=scheduled, subresource="status")
    for name, pod in pods.items():
        add(f"{name}-create", pod, REPLICA, "pass")
        add(f"{name}-update", pod, OTHER, "pass", operation="UPDATE", old=pod)

    add("collector-direct", collector, OTHER)
    add("collector-replica-writer", collector, REPLICA)
    add("collector-operator-pod-writer", collector, OPERATOR)
    add("ordinary-direct", central, OTHER)
    add("wrong-daemon-writer", ds, DAEMON, hardening="fail")
    add("wrong-daemon-update-writer", ds, OTHER, operation="UPDATE", old=ds)
    add("additional-daemon", change(ds, ("metadata", "name"), "another-daemon"), OPERATOR)
    add("foreign-namespace", change(ds, ("metadata", "namespace"), "other"), OPERATOR, None, hardening="fail")

    container = ("containers", 0)
    compliance = ("containers", 1)
    mount = container + ("volumeMounts", 0)
    volume = ("volumes", 0)
    fields = {
        "image": (container + ("image",), "example.invalid/collector:other"),
        "entrypoint": (container + ("command",), ["/unexpected"]),
        "args": (container + ("args",), ["unexpected"]),
        "env-value": (container + ("env", 1, "value"), "unexpected"),
        "env-source": (compliance + ("env", 2, "valueFrom", "fieldRef", "fieldPath"), "spec.nodeName"),
        "env-from": (container + ("envFrom",), [{"configMapRef": {"name": "other"}}]),
        "lifecycle": (container + ("lifecycle",), {"preStop": {"sleep": {"seconds": 1}}}),
        "working-dir": (container + ("workingDir",), "/unexpected"),
        "capabilities": (container + ("securityContext", "capabilities", "add"), ["NET_ADMIN"]),
        "root-user": (compliance + ("securityContext", "runAsUser"), 1234),
        "mount-destination": (mount + ("mountPath",), "/unexpected"),
        "mount-propagation": (mount + ("mountPropagation",), "Bidirectional"),
        "mount-writable": (mount + ("readOnly",), False),
        "mount-subpath": (mount + ("subPath",), "unexpected"),
        "volume-path": (volume + ("hostPath", "path"), "/unexpected"),
        "volume-type": (volume + ("hostPath", "type"), "Directory"),
        "volume-source": (volume, {"name": "proc-ro", "emptyDir": {}}),
        "secret-name": (("volumes", 5, "secret", "secretName"), "other-tls"),
        "host-network": (("hostNetwork",), True),
        "pod-security-context": (("securityContext",), {"runAsUser": 0}),
        "service-account": (("serviceAccountName",), "other"),
        "extra-container": (("containers",), ds["spec"]["template"]["spec"]["containers"] + [
            {"name": "unexpected", "image": "example.invalid/other", "securityContext": {"privileged": True}},
        ]),
        "init-container": (("initContainers",), [{"name": "unexpected", "image": "example.invalid/other"}]),
    }
    for name, (path, value) in fields.items():
        add(f"daemon-{name}", change(ds, ("spec", "template", "spec") + path, value), OPERATOR)
        add(f"daemon-update-{name}", change(ds, ("spec", "template", "spec") + path, value),
            OPERATOR, operation="UPDATE", old=ds)
        add(f"collector-{name}", change(collector, ("spec",) + path, value), DAEMON)

    for name, path, value in (
        ("extra-label", ("labels", "unreviewed"), "true"),
        ("extra-annotation", ("annotations", "unreviewed"), "true"),
        ("unconfined-annotation", ("annotations", "container.apparmor.security.beta.kubernetes.io/compliance"), "unconfined"),
    ):
        add("daemon-" + name, change(ds, ("spec", "template", "metadata") + path, value), OPERATOR)
        add("pod-" + name, change(collector, ("metadata",) + path, value), DAEMON)
    daemon_generation = ("metadata", "annotations", DS_GENERATION)
    pod_generation = ("metadata", "labels", POD_GENERATION)
    add("daemon-missing-generation", change(ds, daemon_generation[:-1], {
        k: v for k, v in ds["metadata"]["annotations"].items() if k != DS_GENERATION
    }), OPERATOR, hardening="fail")
    add("daemon-wrong-initial-generation", change(ds, daemon_generation, "2"), OPERATOR, hardening="fail")
    add("daemon-invalid-generation", change(rolled_ds, daemon_generation, "02"), OPERATOR,
        operation="UPDATE", old=ds, hardening="skip")
    add("daemon-generation-overflow", change(rolled_ds, daemon_generation, "9223372036854775808"),
        OPERATOR, operation="UPDATE", old=ds, hardening="skip")
    add("daemon-template-generation-label", change(
        ds, ("spec", "template", "metadata", "labels", POD_GENERATION), "1"), OPERATOR, hardening="fail")
    add("collector-missing-generation", change(collector, pod_generation[:-1], {
        k: v for k, v in collector["metadata"]["labels"].items() if k != POD_GENERATION
    }), DAEMON)
    add("collector-invalid-generation", change(collector, pod_generation, "01"), DAEMON)
    add("collector-generation-overflow", change(collector, pod_generation, "9223372036854775808"), DAEMON)
    add("collector-update-generation", change(scheduled, pod_generation, "2"), OTHER,
        operation="UPDATE", old=scheduled)
    add("daemon-surge", change(ds, ("spec", "updateStrategy", "rollingUpdate", "maxSurge"), 1), OPERATOR)
    add("daemon-selector", change(ds, ("spec", "selector", "matchLabels", "service"), "other"), OPERATOR)
    add("daemon-revision-history", change(ds, ("spec", "revisionHistoryLimit"), 11), OPERATOR, hardening="fail")
    add("collector-owner-forged", change(collector, ("metadata", "ownerReferences", 0, "apiVersion"), "other/v1"), DAEMON)
    add("collector-owner-missing", change(collector, ("metadata", "ownerReferences"), []), DAEMON)
    add("collector-token-projection", change(
        collector, ("spec", "volumes", -1, "projected", "sources", 0, "serviceAccountToken", "audience"), "other"), DAEMON)
    add("collector-affinity", change(collector, ("spec", "affinity", "podAffinity"), {}), DAEMON)
    add("collector-volume-missing", change(collector, ("spec", "volumes"), []), DAEMON, "error")

    for name, path, value, sub in (
        ("image", ("spec", "containers", 0, "image"), "example.invalid/collector:other", ""),
        ("owner", ("metadata", "ownerReferences", 0, "uid"), "8e491738-317b-42ba-8763-57d91b51bfdd", ""),
        ("revision", ("metadata", "labels", "controller-revision-hash"), "abcd4321", ""),
        ("node", ("spec", "nodeName"), "other-node", ""),
        ("tolerations", ("spec", "tolerations"), [], ""),
        ("deadline", ("spec", "activeDeadlineSeconds"), 60, ""),
        ("grace", ("spec", "terminationGracePeriodSeconds"), 1, ""),
        ("ephemeral", ("spec", "ephemeralContainers"), [{"name": "unexpected", "image": "example.invalid/other"}],
         "ephemeralcontainers"),
        ("resize", ("spec", "containers", 0, "resources", "limits", "cpu"), "1", "resize"),
    ):
        add(f"collector-update-{name}", change(scheduled, path, value), OTHER, operation="UPDATE", old=scheduled,
            subresource=sub)

    security = ("spec", "containers", 0, "securityContext")
    pod_security = ("spec", "securityContext")
    for name, path, value in (
        ("pod-root", pod_security + ("runAsUser",), 0),
        ("container-root", security + ("runAsUser",), 0),
        ("privileged", security + ("privileged",), True),
        ("capabilities", security + ("capabilities", "add"), ["NET_ADMIN"]),
        ("privilege-escalation", security + ("allowPrivilegeEscalation",), True),
        ("proc-mount", security + ("procMount",), "Unmasked"),
        ("seccomp", pod_security + ("seccompProfile", "type"), "Unconfined"),
        ("apparmor", security + ("appArmorProfile",), {"type": "Unconfined"}),
        ("selinux", security + ("seLinuxOptions",), {"type": "unreviewed_t"}),
        ("sysctls", pod_security + ("sysctls",), [{"name": "kernel.unknown", "value": "1"}]),
        ("host-process", security + ("windowsOptions",), {"hostProcess": True}),
        ("host-network", ("spec", "hostNetwork"), True),
        ("host-pid", ("spec", "hostPID"), True),
        ("host-ipc", ("spec", "hostIPC"), True),
        ("host-port", ("spec", "containers", 0, "ports", 0, "hostPort"), 8080),
        ("host-probe", ("spec", "containers", 0, "readinessProbe"),
         {"httpGet": {"host": "example.invalid", "port": 8080}}),
        ("host-hook", ("spec", "containers", 0, "lifecycle"),
         {"postStart": {"httpGet": {"host": "example.invalid", "port": 8080}}}),
        ("legacy-apparmor", ("metadata", "annotations", "container.apparmor.security.beta.kubernetes.io/central"), "unconfined"),
        ("host-path", ("spec", "volumes"), [{"name": "unexpected", "hostPath": {"path": "/unexpected"}}]),
        ("unapproved-source", ("spec", "volumes"), [{"name": "unexpected", "nfs": {"server": "example.invalid", "path": "/"}}]),
        ("wrong-service-account", ("spec", "serviceAccountName"), "other"),
    ):
        add(f"restricted-{name}", change(central, path, value), REPLICA)

    init = deepcopy(pods["central-db"])
    init["spec"]["initContainers"][0]["securityContext"]["privileged"] = True
    add("restricted-init-container", init, REPLICA)
    ephemeral = change(central, ("spec", "ephemeralContainers"), [{"name": "unexpected", "image": "example.invalid/other"}])
    add("restricted-ephemeral-update", ephemeral, OTHER, operation="UPDATE", old=central, subresource="ephemeralcontainers")
    config = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "collector-config", "namespace": "stackrox"}}
    add("collector-custom-config", config, OPERATOR)
    add("collector-custom-config-update", config, OPERATOR, operation="UPDATE", old=config)
    add("unrelated-config", change(config, ("metadata", "name"), "ordinary"), OPERATOR, "pass")
    return cases


def evaluate(work, cases):
    upstream = source(work, "kyverno/kyverno", KYVERNO_COMMIT)
    package = "./cmd/stackrox-qualification"
    (upstream / package).mkdir(exist_ok=True)
    build(work, upstream, "evaluate.go", "evaluate", package=package)
    policies = ROOT / "infra/kyverno-policies/policies/workloads.yaml"
    hardening = next(d for d in yaml.safe_load_all(policies.read_text()) if d["metadata"]["name"] == HARDENING)
    target = work / "runtime-hardening.yaml"
    target.write_text(yaml.safe_dump(hardening))
    responses = subprocess.check_output(
        [work / "evaluate", FOUNDATION / "guard.yaml", target, FOUNDATION / "collector-exception.yaml"],
        input="".join(json.dumps(case) + "\n" for case, *_ in cases), text=True,
    )
    print("Pinned Kyverno webhook accepted the Collector PolicyException without warnings")
    (work / "results.jsonl").write_text(responses)
    def statuses(results, name):
        return [rule["Status"] for rule in results.get(name, [])]

    failures = []
    for (case, expected, exception, active_hardening), response in zip(cases, responses.splitlines(), strict=True):
        result = json.loads(response)
        assert result["name"] == case["name"]
        active, staged = (result["results"][mode] for mode in ("active", "staged"))
        expected_guard = [] if expected is None else [expected]
        excepted = any(rule["Excepted"] for rule in staged.get(HARDENING, []))
        if (statuses(active, GUARD) != expected_guard or statuses(staged, GUARD) != expected_guard
                or excepted != exception
                or any(rule["Excepted"] for rule in staged.get(GUARD, []))
                or (active_hardening and statuses(active, HARDENING) != [active_hardening])
                or (active_hardening and not exception and statuses(staged, HARDENING) != [active_hardening])):
            failures.append(case["name"])
    if failures:
        raise SystemExit(f"{len(failures)} case(s) differed from expectations: {', '.join(failures)}. See {work}/results.jsonl")
    print(f"{len(cases)} admission cases passed with and without the staged exception")
    print(f"Kubernetes {KUBE_VERSION} restricted PSA accepted nine operand Deployments and rejected Collector")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="Private directory for pinned sources, renders and test results")
    work = parser.parse_args().work.resolve()
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    documents = admission_shapes(work, render(work))
    evaluate(work, corpus(documents))


if __name__ == "__main__":
    main()
