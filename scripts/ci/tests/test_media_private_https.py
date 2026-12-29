"""Fail closed on exposure or cross-application proxy routing drift."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[3]
BUNDLE = ROOT / "infra/media-internal"
APPS = {
    "radarr": ("radarr", 7878, 8443, {"jellyseerr", "prowlarr"}),
    "sonarr": ("sonarr", 8989, 8444, {"jellyseerr", "prowlarr"}),
    "prowlarr": ("prowlarr", 9696, 8445, {"radarr", "sonarr"}),
    "seer": ("jellyseerr", 5055, 8446, set()),
    "jellyfin": ("jellyfin", 8096, 8447, {"jellyseerr"}),
    "sabnzbd": ("sabnzbd", 8080, 8448, {"radarr", "sonarr", "prowlarr"}),
}

def docs(path):
    return list(yaml.safe_load_all(path.read_text()))

def name(host):
    return host + ".internal.cooked.beer"

class MediaPrivateHTTPS(unittest.TestCase):
    def test_exact_certificates_and_issuer(self):
        issuer, *certs = docs(BUNDLE / "certificates/certificates.yaml")
        self.assertEqual(issuer["metadata"], {"name": "media-acme", "namespace": "media"})
        solver, = issuer["spec"]["acme"]["solvers"]
        self.assertCountEqual(solver["selector"]["dnsNames"], [name(x) for x in APPS])
        self.assertEqual(solver["dns01"], {"cnameStrategy": "Follow", "cloudflare": {
            "apiTokenSecretRef": {"name": "media-dns01", "key": "api-token"}}})
        self.assertEqual(len(certs), 6)
        for cert in certs:
            host = cert["metadata"]["name"].removesuffix("-origin")
            self.assertIn(host, APPS)
            self.assertEqual(cert["metadata"]["namespace"], "media")
            self.assertEqual(cert["spec"]["dnsNames"], [name(host)])
            self.assertEqual(cert["spec"]["secretName"], host + "-origin-tls")
            self.assertEqual(cert["spec"]["issuerRef"], {"name": "media-acme", "kind": "Issuer"})
            self.assertEqual(cert["spec"]["privateKey"], {"rotationPolicy": "Always"})

    def test_service_exposure_and_redundancy(self):
        resources = docs(BUNDLE / "proxy/workload.yaml")
        services = {d["metadata"]["name"]: d["spec"] for d in resources if d["kind"] == "Service"}
        self.assertEqual(set(services), {n + "-internal" for n in APPS})
        deployment, = [d for d in resources if d["kind"] == "Deployment"]
        self.assertEqual(deployment["spec"]["replicas"], 2)
        pod = deployment["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertFalse(pod.get("hostNetwork", False))
        self.assertTrue(pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"])
        container, = pod["containers"]
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertIn("@sha256:", container["image"])
        ports = {p["name"]: p["containerPort"] for p in container["ports"]}
        self.assertTrue(all("hostPort" not in p for p in container["ports"]))
        for host, (_, _, listener, _) in APPS.items():
            self.assertEqual(services[host + "-internal"], {
                "type": "ClusterIP", "selector": {"app": "media-private-https"},
                "ports": [{"name": "https", "port": 443, "targetPort": host + "-tls", "protocol": "TCP"}]})
            self.assertEqual(ports[host + "-tls"], listener)
            self.assertIn(host + "-origin-tls", [
                v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v])
        self.assertEqual({d["kind"] for d in resources}, {"Service", "ServiceAccount", "PodDisruptionBudget", "Deployment"})

    def test_policy_exact_per_listener_and_backend(self):
        policy, = docs(BUNDLE / "proxy/networkpolicy.yaml")
        spec = policy["spec"]
        self.assertEqual(spec["endpointSelector"]["matchLabels"], {
            "app": "media-private-https", "io.cilium.k8s.policy.serviceaccount": "media-private-https"})
        self.assertEqual(len(spec["ingress"]), 6)
        self.assertEqual(len(spec["egress"]), 7)
        for host, (backend, port, listener, callers) in APPS.items():
            ingress, = [r for r in spec["ingress"] if r["toPorts"] == [
                {"ports": [{"port": str(listener), "protocol": "TCP"}]}]]
            peers = [p["matchLabels"] for p in ingress["fromEndpoints"]]
            self.assertEqual({p["app"] for p in peers if p["io.kubernetes.pod.namespace"] == "media"}, callers)
            self.assertEqual(len(peers), len(callers) + 2)
            self.assertEqual(set(ingress), {"fromEndpoints", "toPorts"})
            self.assertIn({"io.kubernetes.pod.namespace": "homepage", "app": "homepage",
                "io.cilium.k8s.policy.serviceaccount": "homepage"}, peers)
            self.assertIn({"io.kubernetes.pod.namespace": "monitoring", "app.kubernetes.io/instance": "gatus",
                "app.kubernetes.io/name": "gatus", "homelab.cooked.beer/component": "internal-health",
                "io.cilium.k8s.policy.serviceaccount": "default"}, peers)
            egress, = [r for r in spec["egress"] if r["toPorts"] == [
                {"ports": [{"port": str(port), "protocol": "TCP"}]}]]
            self.assertEqual(egress["toEndpoints"], [{"matchLabels": {
                "io.kubernetes.pod.namespace": "media", "app": backend,
                "io.cilium.k8s.policy.serviceaccount": "default"}}])
        dns, = [r for r in spec["egress"] if any(p["port"] == "53" for group in r["toPorts"] for p in group["ports"])]
        self.assertEqual(dns["toEndpoints"], [{"matchLabels": {
            "io.kubernetes.pod.namespace": "kube-system", "k8s-app": "kube-dns"}}])

    def test_nginx_names_and_upstreams(self):
        config = (BUNDLE / "proxy/nginx.conf").read_text()
        probe = (BUNDLE / "proxy/readiness.sh").read_text()
        self.assertEqual(config.count("ssl_reject_handshake on;"), 6)
        self.assertEqual(config.count("proxy_pass http://$backend;"), 6)
        self.assertNotIn("proxy_ssl_verify off", config)
        self.assertNotIn("--insecure", probe)
        for host, (backend, port, listener, _) in APPS.items():
            self.assertIn(f"listen {listener} ssl default_server;", config)
            self.assertIn(f"server_name {name(host)};", config)
            self.assertIn(f"if ($ssl_server_name != {name(host)})", config)
            self.assertIn(f"if ($host != {name(host)})", config)
            self.assertIn(f"set $backend {backend}.media.svc.cluster.local:{port};", config)
            self.assertIn(f"https://{name(host)}:{listener}/__media_tls_ready", probe)

    def test_exact_dns_aliases_and_production_enrollment(self):
        root, = docs(ROOT / "clusters/home/kustomization.yaml")
        self.assertIn("../../infra/media-internal/flux", root["resources"])
        certroot, = docs(BUNDLE / "certificates/kustomization.yaml")
        self.assertIn("../../../secrets/media-dns01.enc.yaml", certroot["resources"])
        rewrites = (ROOT / "infra/internal-dns/resolver/private-rewrites.conf").read_text()
        self.assertIn("rewrite stop name exact stackrox.internal.cooked.beer. central.stackrox.svc.cluster.local.", rewrites)
        for host in APPS:
            self.assertIn(f"rewrite stop name exact {name(host)}. {host}-internal.media.svc.cluster.local.", rewrites)
        self.assertNotIn("rewrite stop name suffix", rewrites)

    def test_exact_media_dns_consumers_and_staged_policies(self):
        root, = docs(ROOT / "infra/internal-dns/foundation/networkpolicy.yaml")
        peers = root["spec"]["ingress"][0]["fromEndpoints"]
        media = [x["matchLabels"] for x in peers if x["matchLabels"].get("io.kubernetes.pod.namespace") == "media"]
        consumers = {"jellyseerr", "radarr", "sonarr", "prowlarr"}
        self.assertCountEqual(media, [{"io.kubernetes.pod.namespace": "media", "app": app,
                                       "io.cilium.k8s.policy.serviceaccount": "default"} for app in consumers])
        self.assertEqual(root["spec"]["ingress"][0]["toPorts"],
            [{"ports": [{"port": "53", "protocol": "UDP"}, {"port": "53", "protocol": "TCP"}]}])
        for host, (app, _, _, _) in APPS.items():
            dep, = docs(ROOT / "apps" / app / "deployment.yaml")
            pod = dep["spec"]["template"]["spec"]
            if app in consumers:
                self.assertEqual(dep["metadata"]["namespace"], "media")
                self.assertEqual(dep["spec"]["template"]["metadata"]["labels"]["app"], app)
                self.assertEqual(pod.get("serviceAccountName", "default"), "default")
                self.assertEqual(pod["dnsPolicy"], "None")
                self.assertEqual(pod["dnsConfig"], {"nameservers": ["10.96.0.53"],
                    "searches": ["media.svc.cluster.local", "svc.cluster.local", "cluster.local"],
                    "options": [{"name": "ndots", "value": "5"}]})
            else:
                self.assertNotEqual(pod.get("dnsPolicy"), "None")
                self.assertNotIn("10.96.0.53", pod.get("dnsConfig", {}).get("nameservers", []))
        arr, = docs(ROOT / "clusters/home/apps/arr-kustomization.yaml")
        self.assertEqual(arr["spec"]["dependsOn"], [{"name": "internal-dns"}])
        arr_root, = docs(ROOT / "clusters/home/apps/arr/kustomization.yaml")
        self.assertTrue(all(f"../../../../apps/{app}" in arr_root["resources"] for app in consumers))
        # SABnzbd is a destination, not a DNS consumer; all three download clients
        # already have exactly scoped access to its HTTPS listener.
        self.assertEqual(APPS["sabnzbd"][3], {"radarr", "sonarr", "prowlarr"})
        candidate = ROOT / "clusters/home/apps/media/policies"
        resources = docs(candidate / "private-https-connectivity.yaml")
        self.assertEqual(len(resources), 6)
        root, = docs(candidate / "kustomization.yaml")
        self.assertIn("private-https-connectivity.yaml", root["resources"])
        for host, (backend, port, _, _) in APPS.items():
            policy, = [p for p in resources if p["metadata"]["name"] == backend + "-private-https-candidate"]
            self.assertEqual(policy["metadata"]["namespace"], "media")
            spec = policy["spec"]
            self.assertEqual(spec["endpointSelector"]["matchLabels"],
                {"app": backend, "io.cilium.k8s.policy.serviceaccount": "default"})
            peers = [{"matchLabels": {
                "io.kubernetes.pod.namespace": "media", "app": "media-private-https",
                "io.cilium.k8s.policy.serviceaccount": "media-private-https"}}]
            if host == "jellyfin":
                peers.append({"matchLabels": {"io.kubernetes.pod.namespace": "media",
                    "app": "jellyfin-lan-https", "io.cilium.k8s.policy.serviceaccount": "jellyfin-lan-https"}})
            self.assertEqual(spec["ingress"], [{"fromEndpoints": peers,
                "toPorts": [{"ports": [{"port": str(port), "protocol": "TCP"}]}]}])
            targets = {
                str(listener) for _, (_, _, listener, callers) in APPS.items() if backend in callers}
            if targets:
                egress, dns = spec["egress"]
                self.assertEqual({x["port"] for x in egress["toPorts"][0]["ports"]}, targets)
                self.assertEqual(egress["toEndpoints"], spec["ingress"][0]["fromEndpoints"])
                self.assertEqual(dns["toPorts"][0]["ports"], [{"port": "53", "protocol": "UDP"},
                    {"port": "53", "protocol": "TCP"}])
                self.assertEqual(dns["toEndpoints"], [{"matchLabels": {"io.kubernetes.pod.namespace": "internal-dns",
                    "app.kubernetes.io/name": "internal-dns", "io.cilium.k8s.policy.serviceaccount": "internal-dns"}}])
            else:
                self.assertNotIn("egress", spec)

    def test_flux_gates(self):
        certs, proxy = docs(BUNDLE / "flux/kustomizations.yaml")
        self.assertTrue(certs["spec"]["wait"])
        self.assertTrue(proxy["spec"]["wait"])
        self.assertEqual(certs["spec"]["deletionPolicy"], "Orphan")
        self.assertFalse(certs["spec"]["prune"])
        self.assertIn({"name": "media-private-certificates"}, proxy["spec"]["dependsOn"])
        self.assertIn({"name": "cert-manager"}, certs["spec"]["dependsOn"])
        self.assertEqual(certs["spec"]["decryption"]["provider"], "sops")

class JellyfinLANStaging(unittest.TestCase):
    def test_exact_pool_and_service(self):
        pool, = docs(ROOT / "infra/metallb/pool/pool.yaml")
        adv, = docs(ROOT / "infra/metallb/pool/advertisement.yaml")
        self.assertEqual(pool["spec"]["addresses"], ["10.70.60.20-10.70.60.29"])
        self.assertIs(pool["spec"]["autoAssign"], False)
        self.assertEqual(pool["spec"]["serviceAllocation"], {
            "namespaces": ["media"], "serviceSelectors": [
                {"matchLabels": {"homelab.cooked.beer/lan-vip": "jellyfin"}}]})
        self.assertEqual(adv["spec"], {"ipAddressPools": ["vlan60-jellyfin"],
            "interfaces": ["enp0s25.60", "enp0s31f6.60"],
            "nodeSelectors": [{"matchExpressions": [{"key": "kubernetes.io/hostname",
                "operator": "In", "values": ["metal4", "metal5", "metal6", "metal7", "metal8"]}]}]})
        sa, pdb, deploy, svc = docs(BUNDLE / "lan/workload.yaml")
        self.assertEqual(svc["metadata"]["annotations"], {
            "metallb.io/address-pool": "vlan60-jellyfin",
            "metallb.io/loadBalancerIPs": "10.70.60.21"})
        self.assertEqual(svc["metadata"]["labels"], {"homelab.cooked.beer/lan-vip": "jellyfin"})
        spec = svc["spec"]
        self.assertEqual(spec["type"], "LoadBalancer")
        self.assertEqual(spec["loadBalancerClass"], "metallb.io/metallb")
        self.assertIs(spec["allocateLoadBalancerNodePorts"], False)
        self.assertEqual(spec["externalTrafficPolicy"], "Local")
        self.assertEqual(spec["ports"], [{"name": "https", "port": 443,
            "targetPort": "jellyfin-tls", "protocol": "TCP"}])
        self.assertEqual(spec["selector"], {"app": "jellyfin-lan-https"})
        self.assertEqual(spec["loadBalancerSourceRanges"],
            ["10.70.10.0/26", "10.70.30.0/27", "10.70.50.0/27", "10.70.90.0/28"])

    def test_isolated_proxy_and_source_policy(self):
        _, pdb, deploy, svc = docs(BUNDLE / "lan/workload.yaml")
        adv, = docs(ROOT / "infra/metallb/pool/advertisement.yaml")
        self.assertEqual(deploy["spec"]["replicas"], 2)
        pod = deploy["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "jellyfin-lan-https")
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertFalse(pod.get("hostNetwork", False))
        self.assertTrue(pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"])
        self.assertEqual(pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
            ["nodeSelectorTerms"], adv["spec"]["nodeSelectors"])
        self.assertEqual(pdb["spec"]["minAvailable"], 1)
        container, = pod["containers"]
        self.assertEqual(container["ports"], [{"name": "jellyfin-tls", "containerPort": 8447, "protocol": "TCP"}])
        self.assertIn("@sha256:", container["image"])
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertEqual([v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v],
                         ["jellyfin-origin-tls"])
        policy, = docs(BUNDLE / "lan/networkpolicy.yaml")
        self.assertEqual(policy["spec"]["endpointSelector"]["matchLabels"], {
            "app": "jellyfin-lan-https", "io.cilium.k8s.policy.serviceaccount": "jellyfin-lan-https"})
        self.assertEqual(policy["spec"]["ingress"], [{"fromCIDR": svc["spec"]["loadBalancerSourceRanges"],
            "toPorts": [{"ports": [{"port": "8447", "protocol": "TCP"}]}]}])
        dns, backend = policy["spec"]["egress"]
        self.assertEqual(dns["toEndpoints"], [{"matchLabels": {
            "io.kubernetes.pod.namespace": "kube-system", "k8s-app": "kube-dns"}}])
        self.assertEqual(backend["toEndpoints"], [{"matchLabels": {
            "io.kubernetes.pod.namespace": "media", "app": "jellyfin",
            "io.cilium.k8s.policy.serviceaccount": "default"}}])
        self.assertEqual(backend["toPorts"], [{"ports": [{"port": "8096", "protocol": "TCP"}]}])
        nginx = (BUNDLE / "lan/nginx.conf").read_text()
        self.assertIn("default 0;", nginx)
        self.assertIn("if ($lan_allowed = 0) { return 403; }", nginx)
        for cidr in svc["spec"]["loadBalancerSourceRanges"]:
            self.assertIn(cidr + " 1;", nginx)
        geo = nginx.split("geo $lan_allowed {", 1)[1].split("}", 1)[0]
        self.assertEqual({line.strip().split()[0] for line in geo.splitlines() if line.strip()},
                         {"default", "127.0.0.1/32", *svc["spec"]["loadBalancerSourceRanges"]})
        self.assertIn("ssl_reject_handshake on;", nginx)
        self.assertIn("jellyfin.media.svc.cluster.local:8096", nginx)
        for host in set(APPS) - {"jellyfin"}:
            self.assertNotIn(name(host), nginx)
        self.assertNotIn("real_ip_header", nginx)

    def test_controller_configuration_and_exposure_guard(self):
        import runpy
        checks = runpy.run_path(str(ROOT / "scripts/ci/qualify_metallb_controller.py"))
        checks["check_configuration"]()
        for resource in (
            {"kind": "StatefulSet"},
            {"kind": "IPAddressPool"},
            {"kind": "L2Advertisement"},
            {"kind": "BGPPeer"},
            {"kind": "Service", "spec": {"type": "LoadBalancer"}},
            {"kind": "Service", "spec": {"ports": [{"nodePort": 32000}]}}
        ):
            with self.subTest(resource=resource), self.assertRaises(ValueError):
                checks["check_rendered"]([resource])

    def test_pool_crd_scope_contract_is_exact(self):
        import copy
        import runpy
        check = runpy.run_path(str(ROOT / "scripts/ci/qualify_metallb_controller.py"))["check_pool_crd_scopes"]
        crds = [{"kind": "CustomResourceDefinition",
                 "spec": {"group": "metallb.io", "names": {"kind": kind},
                          "scope": "Namespaced"}}
                for kind in ("IPAddressPool", "L2Advertisement")]
        check(crds)
        changed = copy.deepcopy(crds)
        changed[0]["spec"]["scope"] = "Cluster"
        for invalid in (changed, crds[:1], crds + [crds[0]]):
            with self.assertRaisesRegex(ValueError, "CRD scope contract"):
                check(invalid)

    def test_controller_self_pod_rbac_is_least_privilege(self):
        import copy
        import runpy
        checks = runpy.run_path(str(ROOT / "scripts/ci/qualify_metallb_controller.py"))
        rbac = docs(ROOT / "infra/metallb/controller/rbac.yaml")
        checks["check_supplemental_rbac"](rbac)
        rules = checks["bound_rules"](rbac)
        self.assertTrue(checks["allows"](rules, "metallb-system", "", "pods", "get"))
        self.assertFalse(checks["allows"](rules, "default", "", "pods", "get"))
        self.assertFalse(checks["allows"](rules, None, "", "pods", "get"))
        for verb in ("list", "watch", "create", "patch", "delete"):
            self.assertFalse(checks["allows"](rules, "metallb-system", "", "pods", verb))
        self.assertFalse(checks["allows"](rules, "metallb-system", "", "secrets", "get"))
        for mutation in ("verb", "subject", "namespace", "cluster-role", "missing"):
            changed = copy.deepcopy(rbac)
            if mutation == "verb":
                changed[0]["rules"][0]["verbs"].append("list")
            elif mutation == "subject":
                changed[1]["subjects"][0]["name"] = "default"
            elif mutation == "namespace":
                changed[0]["metadata"]["namespace"] = "default"
            elif mutation == "cluster-role":
                changed[0]["kind"] = "ClusterRole"
            else:
                changed.pop()
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                checks["check_supplemental_rbac"](changed)

    def test_controller_startup_rbac_fails_closed(self):
        import runpy
        checks = runpy.run_path(str(ROOT / "scripts/ci/qualify_metallb_controller.py"))
        rbac = docs(ROOT / "infra/metallb/controller/rbac.yaml")
        # CI runs this same check against the actual Helm render. Both the
        # supplemental Role and the chart's shared discovery grants are needed
        # for the staged rollback and active memberlist respectively.
        with self.assertRaisesRegex(ValueError, "shared pod-lister missing"):
            checks["check_startup_rbac"]([], rbac)
        with self.assertRaisesRegex(ValueError, "memberlist pod discovery missing"):
            checks["check_startup_rbac"](rbac, rbac)
        named = [(None, {"apiGroups": ["apiextensions.k8s.io"],
                         "resources": ["customresourcedefinitions"],
                         "verbs": ["patch"], "resourceNames": ["bgppeers.metallb.io"]})]
        self.assertTrue(checks["allows"](named, None, "apiextensions.k8s.io",
                        "customresourcedefinitions", "patch", "bgppeers.metallb.io"))
        self.assertFalse(checks["allows"](named, None, "apiextensions.k8s.io",
                         "customresourcedefinitions", "patch", "unrelated.example.com"))

    def test_metallb_guard_is_narrow_and_dependency_precedes_psa(self):
        import runpy
        checks = runpy.run_path(str(ROOT / "scripts/ci/qualify_metallb_controller.py"))
        policy, binding = checks["check_guard_configuration"]()
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])
        self.assertEqual(policy["spec"]["matchConditions"][0]["expression"],
                         "request.namespace == 'metallb-system'")
        self.assertIn("NET_RAW", str(policy["spec"]["validations"]))
        self.assertIn("daemon-set-controller", str(policy["spec"]["validations"]))
        namespace, = docs(ROOT / "infra/metallb/controller/namespace.yaml")
        labels = namespace["metadata"]["labels"]
        self.assertEqual(labels["pod-security.kubernetes.io/enforce"], "privileged")
        for level in ("audit", "warn"):
            self.assertEqual(labels[f"pod-security.kubernetes.io/{level}"], "restricted")
        controller, = docs(ROOT / "clusters/home/infrastructure/metallb-controller-kustomization.yaml")
        self.assertIn({"name": "kyverno-policies"}, controller["spec"]["dependsOn"])

    def test_native_metallb_speaker_pool_and_dedicated_lan_enrollment(self):
        _, release = docs(ROOT / "infra/metallb/controller/release.yaml")
        values = release["spec"]["values"]
        self.assertEqual(release["spec"]["chart"]["spec"]["version"], "0.16.1")
        self.assertEqual(values["loadBalancerClass"], "metallb.io/metallb")
        self.assertFalse(values["frrk8s"]["enabled"])
        self.assertFalse(values["speaker"]["frr"]["enabled"])
        self.assertTrue(values["speaker"]["enabled"])
        self.assertTrue(values["speaker"]["memberlist"]["enabled"])
        self.assertFalse(values["frrk8s"]["external"])
        self.assertTrue(values["crds"]["enabled"])
        controller, = docs(ROOT / "clusters/home/infrastructure/metallb-controller-kustomization.yaml")
        pool, = docs(ROOT / "infra/metallb/flux/pool-kustomization.yaml")
        proxy, = docs(ROOT / "infra/metallb/flux/kustomizations.yaml")
        self.assertEqual(controller["spec"]["path"], "./infra/metallb/controller")
        self.assertEqual(controller["metadata"]["name"], "metallb-controller")
        self.assertIn({"name": "metallb-controller"}, pool["spec"]["dependsOn"])
        self.assertIn({"name": "metallb-vlan60-pool"}, proxy["spec"]["dependsOn"])
        self.assertIn({"name": "media-private-certificates"}, proxy["spec"]["dependsOn"])
        home = (ROOT / "clusters/home/kustomization.yaml").read_text()
        self.assertIn("  - infrastructure/metallb-controller-kustomization.yaml", home)
        root, = docs(ROOT / "clusters/home/kustomization.yaml")
        self.assertEqual([p for p in root["resources"] if "metallb" in p],
                         ["infrastructure/metallb-controller-kustomization.yaml",
                          "../../infra/metallb/flux/pool-kustomization.yaml", "../../infra/metallb/flux"])
        pool_root, = docs(ROOT / "infra/metallb/pool/kustomization.yaml")
        self.assertEqual(pool_root["resources"], ["pool.yaml", "advertisement.yaml"])
        self.assertNotIn("infra/media-internal/lan", home)

    def test_metallb_admission_fixtures_are_structurally_consistent(self):
        import json
        import subprocess
        import sys
        import tempfile

        # Exercise the exact fixture generator used by the isolated cluster,
        # rather than a duplicate implementation of the mutations.
        script = (ROOT / "scripts/ci/qualify_metallb_runtime.sh").read_text()
        generator = script.split("<<'PY_SPEAKER'\n", 1)[1].split("\nPY_SPEAKER\n", 1)[0]
        context = {"privileged": False, "allowPrivilegeEscalation": False,
                   "capabilities": {"drop": ["ALL"], "add": ["NET_RAW"]}}
        ds = {"metadata": {"name": "metallb-speaker", "uid": "fixture-uid"},
              "spec": {"template": {"metadata": {"labels": {"app": "speaker"}},
                  "spec": {"containers": [{"name": "speaker", "securityContext": context}],
                           "volumes": [], "hostNetwork": True}}}}
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            (work / "speaker-ds.json").write_text(json.dumps(ds))
            subprocess.run([sys.executable, "-c", generator, temp], check=True)
            def fixture(name):
                return json.loads((work / (name + ".json")).read_text())
            def security(name):
                return fixture(name)["spec"]["containers"][0]["securityContext"]
            self.assertEqual(security("allowed-speaker"), context)
            self.assertIs(security("denied-privileged")["privileged"], True)
            self.assertIs(security("denied-privileged")["allowPrivilegeEscalation"], True)
            self.assertIs(security("denied-privilege-escalation")["privileged"], False)
            self.assertIs(security("denied-privilege-escalation")["allowPrivilegeEscalation"], True)
            self.assertEqual({p.stem for p in work.glob("denied-*.json")},
                             {"denied-privileged", "denied-privilege-escalation",
                              "denied-extra-cap", "denied-host-file", "denied-command",
                              "denied-host-pid"})

if __name__ == "__main__":
    unittest.main()
