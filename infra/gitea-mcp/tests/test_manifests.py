from pathlib import Path
import subprocess
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "infra/gitea-mcp"
PROFILES = ("readonly", "development")
READ_TOOLS = {
    "get_me", "repo_read", "branch_read", "commit_read", "get_repository_tree",
    "get_file_contents", "get_dir_contents", "list_issues", "list_pull_requests",
    "pull_request_read",
}


def render(path):
    result = subprocess.run(
        ["kustomize", "build", "--load-restrictor", "LoadRestrictionsNone", path],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    return list(yaml.safe_load_all(result.stdout))


def resource(documents, kind, prefix=""):
    result, = (doc for doc in documents if doc["kind"] == kind
               and doc["metadata"]["name"].startswith(prefix))
    return result


def profile_config(documents):
    return resource(documents, "ConfigMap", "gitea-mcp-profile-")["data"]


class ManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = {name: render(MCP / name) for name in PROFILES}
        cls.foundation = render(MCP / "foundation")

    def test_reuses_public_pin_with_exact_profile_allowlists(self):
        public = resource(yaml.safe_load_all((ROOT / "apps/gitea/mcp.yaml").read_text()), "Deployment")
        public_image = public["spec"]["template"]["spec"]["containers"][0]["image"]
        for profile, docs in self.profiles.items():
            with self.subTest(profile=profile):
                config = profile_config(docs)
                self.assertEqual(config["GITEA_READONLY"], str(profile == "readonly").lower())
                expected = READ_TOOLS | ({"issue_write"} if profile == "development" else set())
                self.assertEqual(set(config["GITEA_TOOLS"].split(",")), expected)
                self.assertEqual(set(config), {"GITEA_READONLY", "GITEA_TOOLS", "MCP_HOST"})
                mcp, tls = resource(docs, "Deployment")["spec"]["template"]["spec"]["containers"]
                self.assertEqual(mcp["image"], public_image)
                self.assertRegex(tls["image"], r"^nginxinc/nginx-unprivileged:[^@]+@sha256:[a-f0-9]{64}$")
                self.assertEqual(mcp["args"], [
                    "-t", "http", "-b", "127.0.0.1", "-p", "8080", "-oauth",
                    "-oauth-public-url", "https://$(MCP_HOST)",
                ])
                self.assertEqual({var["name"] for var in mcp["env"]}, {
                    "GITEA_HOST", "GITEA_MCP_HEALTHCHECK_FILE",
                })
                self.assertNotIn("volumeMounts", mcp)
                self.assertEqual(mcp["envFrom"], [{
                    "configMapRef": {"name": resource(docs, "ConfigMap", "gitea-mcp-profile-")["metadata"]["name"]},
                }])

    def test_dormant_hardened_and_distinct(self):
        for profile, docs in self.profiles.items():
            with self.subTest(profile=profile):
                self.assertCountEqual([doc["kind"] for doc in docs], [
                    "Certificate", "ConfigMap", "ConfigMap", "Deployment", "Service", "ServiceAccount",
                ])
                deployment = resource(docs, "Deployment")["spec"]
                self.assertEqual(deployment["replicas"], 0)
                selector = {"app": "gitea-mcp-private", "mcp-profile": profile}
                self.assertEqual(deployment["selector"]["matchLabels"], selector)
                service = resource(docs, "Service")["spec"]
                self.assertEqual(service["type"], "ClusterIP")
                self.assertEqual(service["selector"], selector)
                self.assertEqual(service["ports"], [{"name": "https", "port": 443, "targetPort": "https"}])
                pod = deployment["template"]["spec"]
                account = resource(docs, "ServiceAccount")
                self.assertEqual(pod["serviceAccountName"], account["metadata"]["name"])
                self.assertEqual(pod["serviceAccountName"], f"gitea-mcp-private-{profile}")
                self.assertIs(account["automountServiceAccountToken"], False)
                self.assertIs(pod["automountServiceAccountToken"], False)
                self.assertIs(pod["enableServiceLinks"], False)
                self.assertIs(pod["securityContext"]["runAsNonRoot"], True)
                self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
                for container in pod["containers"]:
                    self.assertEqual(container["securityContext"], {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    })
                self.assertEqual({vol["name"] for vol in pod["volumes"]}, {"tmp", "proxy-config", "tls"})

    def test_exact_names_and_policy_paths(self):
        origin = resource(self.foundation, "CiliumNetworkPolicy", "gitea-")["spec"]
        connector = resource(self.foundation, "CiliumNetworkPolicy", "cloudflared-")["spec"]
        connector_identity = {
            "app": "cloudflared-mcp", "io.cilium.k8s.policy.serviceaccount": "cloudflared-mcp",
        }
        self.assertEqual(connector["endpointSelector"], {"matchLabels": connector_identity})
        self.assertEqual(origin["ingress"], [{
            "fromEndpoints": [{"matchLabels": {
                "k8s:io.kubernetes.pod.namespace": "cloudflared-mcp",
                **{f"k8s:{key}": value for key, value in connector_identity.items()},
            }}],
            "toPorts": [{"ports": [{"port": "8443", "protocol": "TCP"}]}],
        }])
        self.assertEqual(set(connector), {"endpointSelector", "egress"})
        self.assertEqual(len(connector["egress"]), 2)
        self.assertEqual(len(origin["egress"]), 2)
        backend = resource(self.profiles["readonly"], "Deployment")["spec"]["template"]["spec"]["containers"][0]
        gitea = next(env["value"] for env in backend["env"] if env["name"] == "GITEA_HOST").removeprefix("https://")
        self.assertEqual(origin["egress"][1], {
            "toFQDNs": [{"matchName": gitea}],
            "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}], "serverNames": [gitea]}],
        })
        for dns_rule, fqdn_list in [(origin["egress"][0], [gitea]), (
            connector["egress"][0], [
                f"gitea-mcp-private-{profile}.gitea-mcp-private.svc.cluster.local" for profile in PROFILES
            ],
        )]:
            self.assertEqual(dns_rule, {
                "toEndpoints": [{"matchLabels": {
                    "k8s:io.kubernetes.pod.namespace": "kube-system", "k8s:k8s-app": "kube-dns",
                }}],
                "toPorts": [{"ports": [{"port": "53", "protocol": "ANY"}],
                             "rules": {"dns": [{"matchName": host} for host in fqdn_list]}}],
            })
        accounts = [f"gitea-mcp-private-{profile}" for profile in PROFILES]
        account_selector = {"key": "io.cilium.k8s.policy.serviceaccount", "operator": "In", "values": accounts}
        self.assertEqual(origin["endpointSelector"], {
            "matchLabels": {"app": "gitea-mcp-private"}, "matchExpressions": [account_selector],
        })
        self.assertEqual(connector["egress"][1], {
            "toEndpoints": [{"matchLabels": {
                "k8s:io.kubernetes.pod.namespace": "gitea-mcp-private", "k8s:app": "gitea-mcp-private",
            }, "matchExpressions": [dict(account_selector, key="k8s:io.cilium.k8s.policy.serviceaccount")]}],
            "toPorts": [{"ports": [{"port": "8443", "protocol": "TCP"}]}],
        })

    def test_certificate_projects_single_host_and_rotating_key(self):
        issuer = resource(self.foundation, "Issuer")
        solver, = issuer["spec"]["acme"]["solvers"]
        self.assertEqual(solver["dns01"], {
            "cnameStrategy": "Follow",
            "cloudflare": {"apiTokenSecretRef": {"name": "gitea-mcp-private-dns01", "key": "api-token"}},
        })
        hosts = []
        for profile, docs in self.profiles.items():
            host = profile_config(docs)["MCP_HOST"]
            self.assertTrue(host.endswith(".example.invalid"))
            hosts.append(host)
            certificate = resource(docs, "Certificate")["spec"]
            self.assertEqual(certificate["dnsNames"], [host])
            self.assertEqual(certificate["issuerRef"]["name"], issuer["metadata"]["name"])
            self.assertEqual(certificate["privateKey"], {"rotationPolicy": "Always"})
            pod = resource(docs, "Deployment")["spec"]["template"]["spec"]
            tls, = (vol["secret"] for vol in pod["volumes"] if vol["name"] == "tls")
            self.assertEqual(tls["secretName"], certificate["secretName"])
            self.assertTrue(tls["secretName"].endswith(f"-{profile}"))
        self.assertCountEqual(solver["selector"]["dnsNames"], hosts)
