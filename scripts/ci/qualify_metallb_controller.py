"""Render the exact enrolled MetalLB chart and fail closed on new exposure."""
import argparse
from pathlib import Path
import subprocess
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONTROLLER = ROOT / "infra/metallb/controller"
OWNER = "homelab.cooked.beer/owner"
CONTROLLER_IMAGE = "quay.io/metallb/controller:v0.16.1@sha256:f51ab515de9ccd20dc3dccb093e48df8adddac019326c456f449e55ba91b6420"
SPEAKER_IMAGE = "quay.io/metallb/speaker:v0.16.1@sha256:16561e96531e1852d5c229ad7fae6e994dcfa983ff7f4de6b6208b34a4e2ddbc"


def load(path):
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check_configuration():
    source, release = load(CONTROLLER / "release.yaml")
    namespace, = load(CONTROLLER / "namespace.yaml")
    spec = release["spec"]
    values = spec["values"]
    labels = namespace["metadata"]["labels"]
    require(namespace["metadata"]["name"] == "metallb-system", "wrong namespace")
    require(labels[OWNER] == "platform", "namespace owner")
    for level in ("enforce", "audit", "warn"):
        require(labels[f"pod-security.kubernetes.io/{level}"] ==
                ("privileged" if level == "enforce" else "restricted"), "PSA boundary")
        require(labels[f"pod-security.kubernetes.io/{level}-version"] == "latest", "PSA version")
    require(values["loadBalancerClass"] == "metallb.io/metallb", "class scope")
    require(values["crds"] == {"enabled": True, "validationFailurePolicy": "Fail"}, "CRD gate")
    require(values["controller"]["enabled"] is True, "controller disabled")
    require(values["speaker"]["enabled"] is True, "native speaker enabled")
    require(values["speaker"]["memberlist"] == {"enabled": True, "mlBindPort": 7946}, "memberlist scope")
    require(values["speaker"]["ignoreExcludeLB"] is False, "node exclusion labels respected")
    require(values["speaker"]["tolerateMaster"] is True, "all Linux VLAN60 nodes")
    require(values["speaker"]["frr"]["enabled"] is False, "FRR disabled")
    require(values["frrk8s"] == {"enabled": False, "external": False}, "FRR-K8s disabled")
    require("quay.io/metallb/controller:" + values["controller"]["image"]["tag"] == CONTROLLER_IMAGE, "controller pin")
    require("quay.io/metallb/speaker:" + values["speaker"]["image"]["tag"] == SPEAKER_IMAGE, "speaker pin")
    require(spec["chart"]["spec"]["version"] == "0.16.1", "chart pin")
    require(source["spec"]["url"] == "https://metallb.github.io/metallb", "chart source")
    root, = load(ROOT / "clusters/home/kustomization.yaml")
    active = [p for p in root["resources"] if "metallb" in p or "media-internal/lan" in p]
    require(active == ["infrastructure/metallb-controller-kustomization.yaml",
                       "../../infra/metallb/flux/pool-kustomization.yaml",
                       "../../infra/metallb/flux"], "only controller/speaker, pool and dedicated Jellyfin LAN owner may be enrolled")
    flux, = load(ROOT / "clusters/home/infrastructure/metallb-controller-kustomization.yaml")
    require(flux["spec"]["path"] == "./infra/metallb/controller", "controller path")
    require(flux["spec"]["wait"] is True, "wait for HelmRelease")
    require(flux["spec"]["dependsOn"] == [{"name": "cilium"}, {"name": "kyverno-policies"}], "dependencies")
    require(flux["spec"]["prune"] is False and flux["spec"]["deletionPolicy"] == "Orphan", "preserve CRDs on handback")
    check_pool_configuration()
    lan, = load(ROOT / "infra/metallb/flux/kustomizations.yaml")
    require(lan["metadata"] == {"name": "jellyfin-lan-https", "namespace": "flux-system"}, "LAN owner identity")
    require(lan["spec"] == {"interval": "5m", "timeout": "10m",
        "path": "./infra/media-internal/lan", "prune": True, "wait": True,
        "sourceRef": {"kind": "GitRepository", "name": "flux-system"},
        "dependsOn": [{"name": "metallb-vlan60-pool"}, {"name": "media-private-certificates"},
                      {"name": "media-private-https"}]}, "LAN owner dependencies")
    root, = load(CONTROLLER / "kustomization.yaml")
    require(root["resources"] == ["namespace.yaml", "rbac.yaml", "release.yaml"], "controller resources only")
    check_supplemental_rbac(load(CONTROLLER / "rbac.yaml"))
    check_guard_configuration()
    return source, release, namespace


def check_pool_configuration():
    pool_root = ROOT / "infra/metallb/pool"
    manifest, = load(pool_root / "pool.yaml")
    require(manifest == {
        "apiVersion": "metallb.io/v1beta1", "kind": "IPAddressPool",
        "metadata": {"name": "vlan60-jellyfin", "namespace": "metallb-system"},
        "spec": {"addresses": ["10.70.60.20-10.70.60.29"], "autoAssign": False,
                 "serviceAllocation": {"namespaces": ["media"], "serviceSelectors": [
                     {"matchLabels": {"homelab.cooked.beer/lan-vip": "jellyfin"}}]}}
    }, "exact non-auto-assign pool and service scope")
    root, = load(pool_root / "kustomization.yaml")
    require(root["resources"] == ["pool.yaml", "advertisement.yaml"], "only reviewed pool and advertisement")
    adv, = load(pool_root / "advertisement.yaml")
    require(adv == {"apiVersion": "metallb.io/v1beta1", "kind": "L2Advertisement",
        "metadata": {"name": "vlan60-jellyfin", "namespace": "metallb-system"},
        "spec": {"ipAddressPools": ["vlan60-jellyfin"],
                 "interfaces": ["enp0s25.60", "enp0s31f6.60"],
                 "nodeSelectors": [{"matchExpressions": [{"key": "kubernetes.io/hostname",
                     "operator": "In", "values": ["metal4", "metal5", "metal6", "metal7", "metal8"]}]}]}},
        "exact VLAN60 advertisement and eligible worker scope")
    owner, = load(ROOT / "infra/metallb/flux/pool-kustomization.yaml")
    require(owner["metadata"] == {"name": "metallb-vlan60-pool", "namespace": "flux-system"}, "pool owner")
    require(owner["spec"] == {"interval": "10m", "timeout": "5m",
        "path": "./infra/metallb/pool", "prune": True, "wait": True,
        "sourceRef": {"kind": "GitRepository", "name": "flux-system"},
        "dependsOn": [{"name": "metallb-controller"}]}, "pool owner gate")
    staged_root, = load(ROOT / "infra/metallb/flux/kustomization.yaml")
    require(staged_root["resources"] == ["kustomizations.yaml"], "no duplicate pool owner or additional LAN enrollment")


NS = "metallb-system"
SA = "metallb-controller"
LOCAL_ROLE = "metallb-controller-self-pod"
RBAC = "rbac.authorization.k8s.io"


def check_supplemental_rbac(resources):
    require(len(resources) == 2, "exactly one supplemental Role and RoleBinding")
    role, binding = resources
    for obj, kind in ((role, "Role"), (binding, "RoleBinding")):
        require(obj["apiVersion"] == RBAC + "/v1" and obj["kind"] == kind,
                "namespace-scoped RBAC only")
        require(obj["metadata"] == {"name": LOCAL_ROLE, "namespace": NS,
                                    "labels": {OWNER: "platform"}}, "RBAC identity")
    require(role["rules"] == [{"apiGroups": [""], "resources": ["pods"],
                               "verbs": ["get"]}], "only GET in own namespace")
    require(binding["roleRef"] == {"apiGroup": RBAC, "kind": "Role",
                                   "name": LOCAL_ROLE}, "exact Role reference")
    require(binding["subjects"] == [{"kind": "ServiceAccount", "name": SA,
                                     "namespace": NS}], "only controller SA")


def check_guard_configuration():
    policy_root = ROOT / "infra/kyverno-policies"
    policy, binding = load(policy_root / "policies/metallb-pods.yaml")
    require(policy["kind"] == "ValidatingAdmissionPolicy" and policy["spec"]["failurePolicy"] == "Fail",
            "native fail-closed pod guard")
    require(policy["spec"]["matchConditions"] == [{"name": "metallb-only",
                "expression": "request.namespace == 'metallb-system'"}], "guard scope")
    require(policy["spec"]["matchConstraints"]["resourceRules"] == [{
        "apiGroups": [""], "apiVersions": ["v1"], "operations": ["CREATE", "UPDATE"],
        "resources": ["pods", "pods/ephemeralcontainers", "pods/resize"]}], "guard coverage")
    require(binding["kind"] == "ValidatingAdmissionPolicyBinding" and binding["spec"] == {
        "policyName": "metallb-pods", "validationActions": ["Deny"]}, "guard binding")
    require(all(d["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/prune"] == "disabled"
                for d in (policy, binding)), "preserve guard on rollback")
    root, = load(policy_root / "kustomization.yaml")
    require("policies/metallb-pods.yaml" in root["resources"], "guard dependency enrollment")
    exceptions = load(policy_root / "exceptions/exceptions.yaml")
    exc, = [d for d in exceptions if d["metadata"]["name"] == "metallb-native-speaker"]
    require({ref["name"] for ref in exc["spec"]["policyRefs"]} == {
        "platform-pod-standards-disallow-host-network",
        "platform-pod-standards-require-runtime-hardening"}, "only necessary workload exceptions")
    condition, = exc["spec"]["matchConditions"]
    require(condition["name"] == "exact-native-speaker" and " ".join(condition["expression"].split()) == (
        "object.kind == 'DaemonSet' && request.namespace == 'metallb-system' && "
        "object.metadata.name == 'metallb-speaker' && object.spec.template.spec.serviceAccountName == "
        "'metallb-speaker' && object.spec.template.spec.containers.size() == 1 && "
        "object.spec.template.spec.containers[0].image == " + "'" + SPEAKER_IMAGE + "'"),
        "exact speaker exception")
    return policy, binding


def bound_rules(resources, service_account=SA):
    """Resolve explicit chart bindings for this service account, retaining scope."""
    roles = {(d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d["rules"]
             for d in resources if d["kind"] in ("Role", "ClusterRole")}
    result = []
    for d in resources:
        if d["kind"] not in ("RoleBinding", "ClusterRoleBinding"):
            continue
        ns = d["metadata"].get("namespace")
        if not any(s["kind"] == "ServiceAccount" and s["name"] == service_account
                   and s.get("namespace", ns) == NS for s in d["subjects"]):
            continue
        ref = d["roleRef"]
        scope = ns if d["kind"] == "RoleBinding" else None
        key = (ref["kind"], ns if ref["kind"] == "Role" else None, ref["name"])
        require(key in roles, f"unresolved controller RBAC: {key}")
        result.extend((scope, rule) for rule in roles[key])
    return result


def allows(rules, namespace, group, resource, verb, name=None):
    return any(
        (scope is None or scope == namespace)
        and (group in rule["apiGroups"] or "*" in rule["apiGroups"])
        and (resource in rule["resources"] or "*" in rule["resources"])
        and (verb in rule["verbs"] or "*" in rule["verbs"])
        and ("resourceNames" not in rule or name in rule["resourceNames"])
        for scope, rule in rules
    )


def check_startup_rbac(chart, supplemental):
    """Qualify controller startup, memberlist, reconciliation and webhook RBAC.

    Based on v0.16.1 controller/main.go, internal/k8s/k8s.go, webhook.go,
    pool_controller.go, pool_status_controller.go and configuration_state_controller.go.
    The chart now binds the shared local pod-lister and memberlist permissions.
    Keep the existing exact supplemental role for safe controller-only rollback.
    """
    check_supplemental_rbac(supplemental)
    baseline = bound_rules(chart)
    require(allows(baseline, NS, "", "pods", "get"), "shared pod-lister missing")
    require(allows(baseline, NS, "", "pods", "list"), "memberlist pod discovery missing")
    effective = bound_rules(chart + supplemental)
    # Namespace None means the permission is required cluster-wide. Named
    # certificate operations must match the chart's restricted resourceNames.
    checks = [
        (NS, "", "pods", ("get",), None),
        (None, "", "services", ("get", "list", "watch"), None),
        (None, "", "services/status", ("update",), None),
        (None, "", "namespaces", ("get", "list", "watch"), None),
        (None, "", "nodes", ("list",), None),
        (None, "", "events", ("create", "patch"), None),
        (NS, "", "secrets", ("get", "list", "watch", "create", "update", "patch"), None),
        (NS, "metallb.io", "ipaddresspools", ("get", "list", "watch"), None),
        (NS, "metallb.io", "ipaddresspools/status", ("update",), None),
        (NS, "metallb.io", "communities", ("get", "list", "watch"), None),
        (NS, "metallb.io", "bfdprofiles", ("get", "list", "watch"), None),
        (NS, "metallb.io", "bgppeers", ("get", "list"), None),
        (NS, "metallb.io", "bgpadvertisements", ("get", "list"), None),
        (NS, "metallb.io", "l2advertisements", ("get", "list"), None),
        (None, "metallb.io", "configurationstates", ("get", "list", "watch", "create", "patch"), None),
        (None, "metallb.io", "configurationstates/status", ("get", "patch", "update"), None),
        (None, "admissionregistration.k8s.io", "validatingwebhookconfigurations", ("list", "watch"), None),
        (None, "admissionregistration.k8s.io", "validatingwebhookconfigurations",
         ("get", "update", "patch"), "metallb-webhook-configuration"),
        (None, "apiextensions.k8s.io", "customresourcedefinitions", ("list", "watch"), None),
        (None, "apiextensions.k8s.io", "customresourcedefinitions",
         ("get", "update", "patch"), "bgppeers.metallb.io"),
        (None, "authentication.k8s.io", "tokenreviews", ("create",), None),
        (None, "authorization.k8s.io", "subjectaccessreviews", ("create",), None),
    ]
    for namespace, group, resource, verbs, name in checks:
        for verb in verbs:
            require(allows(effective, namespace, group, resource, verb, name),
                    f"missing controller permission: {namespace} {group}/{resource} {verb} {name}")
    for namespace in (None, "default", NS):
        for verb in ("get", "list", "watch", "create", "update", "patch", "delete"):
            if namespace == NS and verb in ("get", "list"):
                continue
            require(not allows(effective, namespace, "", "pods", verb),
                    f"unexpected pod permission: {namespace} {verb}")
    require(allows(effective, NS, "apps", "deployments", "get", SA), "memberlist owner")
    require(not allows(effective, NS, "apps", "deployments", "get", "other"), "deployment scope")
    speaker = bound_rules(chart, "metallb-speaker")
    for namespace, group, resource in [
        *[(None, "", r) for r in ("services", "endpoints", "nodes", "namespaces")],
        (None, "discovery.k8s.io", "endpointslices"),
        *[(NS, "metallb.io", r) for r in ("ipaddresspools", "l2advertisements", "bgpadvertisements",
                                        "bgppeers", "communities", "bfdprofiles")],
        (NS, "", "secrets"), (NS, "", "configmaps"),
    ]:
        for verb in ("get", "list", "watch"):
            require(allows(speaker, namespace, group, resource, verb),
                    f"missing speaker permission: {namespace} {group}/{resource} {verb}")
    for verb in ("get", "list"):
        require(allows(speaker, NS, "", "pods", verb), "speaker membership lookup")
        require(not allows(speaker, "default", "", "pods", verb), "cross-namespace pod access")
    require(not allows(speaker, "default", "", "secrets", "get"), "cross-namespace secrets")
    require(not allows(speaker, NS, "", "secrets", "create"), "speaker must not write secrets")
    require(not allows(speaker, None, "frrk8s.metallb.io", "frrconfigurations", "create"), "no FRR")



def check_pool_crd_scopes(resources):
    # Match the precise Helm-installed contracts in check_production_graph.
    reviewed = {"IPAddressPool", "L2Advertisement"}
    scopes = [(d["spec"]["names"]["kind"], d["spec"]["scope"])
              for d in resources if d["kind"] == "CustomResourceDefinition"
              and d["spec"]["group"] == "metallb.io"
              and d["spec"]["names"]["kind"] in reviewed]
    require(sorted(scopes) == sorted((kind, "Namespaced") for kind in reviewed),
            "reviewed MetalLB CRD scope contract")


def check_rendered(resources):
    forbidden = {"IPAddressPool", "L2Advertisement", "BGPAdvertisement", "BGPPeer",
                 "BFDProfile", "StatefulSet", "Job", "CronJob", "Pod"}
    require(not any(d["kind"] in forbidden for d in resources), "unexpected advertising or workload resource")
    require(not any(d["kind"] == "Service" and d["spec"].get("type", "ClusterIP") != "ClusterIP"
                    for d in resources), "exposed service")
    require(not any(d["kind"] == "Service" and any("nodePort" in p for p in d["spec"].get("ports", []))
                    for d in resources), "NodePort")
    require(len([d for d in resources if d["kind"] == "CustomResourceDefinition"]) == 9, "unexpected CRD inventory")
    check_pool_crd_scopes(resources)
    deployment, = [d for d in resources if d["kind"] == "Deployment"]
    require(deployment["metadata"]["name"] == "metallb-controller", "controller identity")
    require(deployment["metadata"]["namespace"] == "metallb-system", "controller namespace")
    template = deployment["spec"]["template"]
    require(template["metadata"]["labels"][OWNER] == "platform", "owner label")
    require(deployment["metadata"]["labels"][OWNER] == "platform", "deployment owner")
    pod = template["spec"]
    require(not any(pod.get(k, False) for k in ("hostNetwork", "hostPID", "hostIPC")), "host namespace access")
    require(not pod.get("initContainers") and not pod.get("ephemeralContainers"), "unexpected containers")
    require(not any("hostPath" in v for v in pod.get("volumes", [])), "hostPath")
    require(pod["serviceAccountName"] == "metallb-controller", "service account")
    context = pod["securityContext"]
    require(context["runAsNonRoot"] is True and context["runAsUser"] == 65534, "nonroot")
    require(context["seccompProfile"] == {"type": "RuntimeDefault"}, "seccomp")
    container, = pod["containers"]
    require(container["name"] == "controller" and container["image"] == CONTROLLER_IMAGE, "controller image")
    require("--lb-class=metallb.io/metallb" in container["args"], "class argument")
    require("--webhook-mode=enabled" in container["args"], "webhook disabled")
    env = {e["name"]: e.get("value") for e in container.get("env", [])}
    require(env == {"METALLB_POD_NAME": None, "METALLB_ML_SECRET_NAME": "metallb-memberlist",
                    "METALLB_DEPLOYMENT": "metallb-controller"}, "controller memberlist config")
    require(all("hostPort" not in p for p in container.get("ports", [])), "host port")
    context = container["securityContext"]
    require(context["allowPrivilegeEscalation"] is False and not context.get("privileged", False), "privilege")
    require(context["readOnlyRootFilesystem"] is True, "read-only root")
    require(context["capabilities"] == {"drop": ["ALL"]}, "capabilities")
    require("readinessProbe" in container and "livenessProbe" in container, "probes")
    for key in ("requests", "limits"):
        require(all(container["resources"][key].get(r) for r in ("cpu", "memory")), "resource budgets")
    speaker, = [d for d in resources if d["kind"] == "DaemonSet"]
    check_speaker(speaker)
    return deployment


def check_speaker(speaker):
    require(speaker["metadata"]["name"] == "metallb-speaker" and
            speaker["metadata"]["namespace"] == NS, "exact speaker identity")
    template = speaker["spec"]["template"]
    require(speaker["metadata"]["labels"][OWNER] == template["metadata"]["labels"][OWNER] == "platform",
            "speaker owner")
    pod = template["spec"]
    require(pod["serviceAccountName"] == "metallb-speaker", "speaker SA")
    require(pod["hostNetwork"] is True and
            not any(pod.get(k, False) for k in ("hostPID", "hostIPC", "shareProcessNamespace")),
            "speaker host network only")
    require(not pod.get("initContainers") and not pod.get("ephemeralContainers"), "no sidecars or init")
    require(pod["securityContext"] == {"runAsNonRoot": False, "runAsUser": 0, "runAsGroup": 0,
                                       "seccompProfile": {"type": "RuntimeDefault"}}, "speaker UID/seccomp")
    require(pod["nodeSelector"] == {"kubernetes.io/os": "linux"}, "Linux placement")
    require(not any("hostPath" in v for v in pod.get("volumes", [])), "no host files")
    require({v["name"] for v in pod["volumes"]} == {"memberlist", "metallb-excludel2", "memberlist-config"},
            "speaker volume inventory")
    container, = pod["containers"]
    require(container["name"] == "speaker" and container["image"] == SPEAKER_IMAGE, "speaker pin")
    require(container["args"] == ["--port=9120", "--log-level=info", "--lb-class=metallb.io/metallb"],
            "native backend only")
    require(container["securityContext"] == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                            "capabilities": {"drop": ["ALL"], "add": ["NET_RAW"]}},
            "only NET_RAW, no privilege escalation")
    require({(p["containerPort"], p.get("protocol", "TCP")) for p in container["ports"]} ==
            {(9120, "TCP"), (7946, "TCP"), (7946, "UDP")}, "speaker port scope")
    require(all("hostPort" not in p for p in container["ports"]), "no explicit hostPort")
    env = {e["name"]: e.get("value") for e in container["env"]}
    require(env == {"METALLB_NODE_NAME": None, "METALLB_HOST": None, "METALLB_ML_BIND_ADDR": None,
                    "METALLB_ML_LABELS": "app.kubernetes.io/name=metallb,app.kubernetes.io/component=speaker",
                    "METALLB_ML_BIND_PORT": "7946", "METALLB_ML_SECRET_KEY_PATH": "/etc/ml_secret_key",
                    "METALLB_POD_NAME": None}, "native memberlist config")
    require("readinessProbe" in container and "livenessProbe" in container, "speaker probes")
    for key in ("requests", "limits"):
        require(all(container["resources"][key].get(r) for r in ("cpu", "memory")), "speaker resource budgets")
    return speaker


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    source, release, namespace = check_configuration()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    spec = release["spec"]
    with tempfile.TemporaryDirectory() as temp:
        values = Path(temp) / "values.yaml"
        values.write_text(yaml.safe_dump(spec["values"]))
        rendered = subprocess.run(
            ["helm", "template", spec["releaseName"], spec["chart"]["spec"]["chart"],
             "--repo", source["spec"]["url"], "--version", spec["chart"]["spec"]["version"],
             "--namespace", namespace["metadata"]["name"], "--include-crds",
             "--values", str(values)], check=True, text=True, capture_output=True).stdout
    chart = [d for d in yaml.safe_load_all(rendered) if d]
    deployment = check_rendered(chart)
    supplemental = load(CONTROLLER / "rbac.yaml")
    check_startup_rbac(chart, supplemental)
    (args.output_dir / "rbac.yaml").write_text(yaml.safe_dump_all(supplemental))
    (args.output_dir / "rendered.yaml").write_text(rendered)
    (args.output_dir / "controller.yaml").write_text(yaml.safe_dump(deployment))
    speaker, = [d for d in chart if d["kind"] == "DaemonSet"]
    (args.output_dir / "speaker.yaml").write_text(yaml.safe_dump(speaker))
    (args.output_dir / "guard.yaml").write_text(yaml.safe_dump_all(check_guard_configuration()))
    (args.output_dir / "namespace.yaml").write_text(yaml.safe_dump(namespace))
    print("MetalLB controller and native speaker rendering, startup RBAC and guarded security contract passed")


if __name__ == "__main__":
    main()
