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
            self.assertEqual(spec["ingress"], [{"fromEndpoints": [{"matchLabels": {
                "io.kubernetes.pod.namespace": "media", "app": "media-private-https",
                "io.cilium.k8s.policy.serviceaccount": "media-private-https"}}],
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

if __name__ == "__main__":
    unittest.main()
