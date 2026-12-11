from pathlib import Path
import re
import subprocess
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "infra/gitea-mcp"
PROFILES = ("readonly", "development")
CERTIFICATES = MCP / "certificates"
NAMESPACE = "gitea-mcp-private"
READONLY_HOST = "gitea-mcp-readonly.internal.cooked.beer"
READ_TOOLS = {
    "get_me", "repo_read", "branch_read", "commit_read", "get_repository_tree",
    "get_file_contents", "get_dir_contents", "list_issues", "list_pull_requests",
    "pull_request_read",
}
FULL_TOOLS = READ_TOOLS | {
    "search_repos", "search_issues", "label_read", "label_write", "milestone_read", "milestone_write",
    "issue_read", "issue_write", "pull_request_write", "pull_request_review_write", "repo_write",
    "create_or_update_file", "delete_file", "branch_write", "tag_read", "tag_write", "commit_write",
    "release_read", "release_write", "actions_run_read", "actions_run_write",
}
FULL_SCOPE = "read:user write:repository write:issue write:organization"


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
        cls.policies = render(MCP / "readonly-policies")
        cls.foundation = render(MCP / "foundation")

    def test_reuses_public_pin_with_exact_profile_allowlists(self):
        public = resource(yaml.safe_load_all((ROOT / "apps/gitea/mcp.yaml").read_text()), "Deployment")
        public_image = public["spec"]["template"]["spec"]["containers"][0]["image"]
        for profile, docs in self.profiles.items():
            with self.subTest(profile=profile):
                config = profile_config(docs)
                self.assertEqual(config["GITEA_READONLY"], "false")
                expected = FULL_TOOLS if profile == "readonly" else READ_TOOLS | {"issue_write"}
                self.assertCountEqual(config["GITEA_TOOLS"].split(","), expected)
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
                self.assertIn({"name": "GITEA_HOST", "value": "https://git.cooked.beer"}, mcp["env"])
                self.assertNotIn("volumeMounts", mcp)
                self.assertEqual(mcp["envFrom"], [{
                    "configMapRef": {"name": resource(docs, "ConfigMap", "gitea-mcp-profile-")["metadata"]["name"]},
                }])

    def test_existing_origin_gates_full_access_with_a_private_oauth_app(self):
        docs = self.profiles["readonly"]
        tls = resource(docs, "Deployment")["spec"]["template"]["spec"]["containers"][1]
        settings = {entry["name"]: entry for entry in tls["env"]}
        self.assertEqual(settings["MCP_GITEA_SCOPES"]["value"], FULL_SCOPE)
        for field in ("OWNER_ID", "CLIENT_ID", "CLIENT_SECRET"):
            self.assertEqual(settings[f"MCP_GITEA_{field}"]["valueFrom"]["secretKeyRef"], {
                "name": "gitea-mcp-portal-owner", "key": field.lower().replace("_", "-"),
            })
        config = resource(docs, "ConfigMap", "gitea-mcp-proxy-")["data"]
        self.assertIn("js_content gate.authorize;", config["owner-gate-server.conf"])
        self.assertIn("proxy_set_body $mcp_validated_body;", config["owner-gate-server.conf"])
        self.assertIn("js_fetch_trusted_certificate", config["owner-gate-http.conf.template"])

    def test_profiles_are_hardened_and_distinct(self):
        self.assertEqual([doc["kind"] for doc in self.foundation], ["Issuer"])
        for profile, docs in self.profiles.items():
            with self.subTest(profile=profile):
                kinds = ["ConfigMap", "ConfigMap", "Deployment", "Service", "ServiceAccount"]
                if profile == "development":
                    kinds.append("Certificate")
                self.assertCountEqual([doc["kind"] for doc in docs], kinds)
                deployment = resource(docs, "Deployment")["spec"]
                self.assertEqual(deployment["replicas"], 1 if profile == "readonly" else 0)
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

    def test_tls_sidecar_probes_use_the_existing_loopback_listener(self):
        for profile, docs in self.profiles.items():
            with self.subTest(profile=profile):
                pod = resource(docs, "Deployment")["spec"]["template"]["spec"]
                tls = next(container for container in pod["containers"] if container["name"] == "tls")
                shell, flags, script = tls["readinessProbe"]["exec"]["command"]
                self.assertEqual((shell, flags), ("/bin/sh", "-ec"))
                self.assertEqual(script.splitlines(), [
                    "test -s /etc/mcp-tls/tls.crt && test -r /etc/mcp-tls/tls.key",
                    "wget -q -O /dev/null http://127.0.0.1:8081/healthz",
                ])
                self.assertEqual(tls["livenessProbe"]["exec"]["command"], [
                    "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8081/livez",
                ])
                config = resource(docs, "ConfigMap", "gitea-mcp-proxy-")["data"]["nginx.conf.template"]
                self.assertCountEqual(re.findall(r"(?m)^\s*listen ([^;]+);", config), [
                    "8443 ssl default_server", "8443 ssl", "127.0.0.1:8081",
                ])
                self.assertRegex(config, (
                    r'listen 127\.0\.0\.1:8081;\s+'
                    r'location = /livez \{\s+return 200 "ok\\n";\s+\}\s+'
                    r'location = /healthz \{\s+proxy_pass http://127\.0\.0\.1:8080;\s+\}'
                ))

    def test_exact_names_and_policy_paths(self):
        self.assertCountEqual([doc["kind"] for doc in self.policies], ["CiliumNetworkPolicy"] * 2)
        origin = resource(self.policies, "CiliumNetworkPolicy", "gitea-")["spec"]
        connector = resource(self.policies, "CiliumNetworkPolicy", "cloudflared-")["spec"]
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
        self.assertEqual(set(origin), {"endpointSelector", "ingress", "egress"})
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
                "gitea-mcp-private-readonly.gitea-mcp-private.svc.cluster.local",
            ],
        )]:
            self.assertEqual(dns_rule, {
                "toEndpoints": [{"matchLabels": {
                    "k8s:io.kubernetes.pod.namespace": "kube-system", "k8s:k8s-app": "kube-dns",
                }}],
                "toPorts": [{"ports": [{"port": "53", "protocol": "ANY"}],
                             "rules": {"dns": [{"matchName": host} for host in fqdn_list]}}],
            })
        readonly_identity = {
            "app": "gitea-mcp-private", "mcp-profile": "readonly",
            "io.cilium.k8s.policy.serviceaccount": "gitea-mcp-private-readonly",
        }
        self.assertEqual(origin["endpointSelector"], {"matchLabels": readonly_identity})
        self.assertEqual(connector["egress"][1], {
            "toEndpoints": [{"matchLabels": {
                "k8s:io.kubernetes.pod.namespace": "gitea-mcp-private",
                **{f"k8s:{key}": value for key, value in readonly_identity.items()},
            }}],
            "toPorts": [{"ports": [{"port": "8443", "protocol": "TCP"}]}],
        })

    def test_certificates_match_profile_host_and_tls_volume(self):
        for profile, docs in self.profiles.items():
            with self.subTest(profile=profile):
                if profile == "readonly":
                    issuer_docs = render(CERTIFICATES / "issuer")
                    certificate_docs = render(CERTIFICATES / "certificate")
                    host = READONLY_HOST
                    issuer_name = "gitea-mcp-private-acme"
                    credential = "gitea-mcp-private-dns01"
                else:
                    issuer_docs = self.foundation
                    certificate_docs = docs
                    host = "gitea-mcp-development.example.invalid"
                    issuer_name = "gitea-mcp-private-development-acme"
                    credential = "gitea-mcp-private-development-dns01"
                tls_name = f"gitea-mcp-private-tls-{profile}"
                self.assertEqual(profile_config(docs)["MCP_HOST"], host)
                issuer = resource(issuer_docs, "Issuer")
                self.assertEqual(issuer["metadata"]["name"], issuer_name)
                self.assertEqual(issuer["metadata"]["namespace"], NAMESPACE)
                self.assertEqual(issuer["spec"]["acme"], {
                    "server": "https://acme-v02.api.letsencrypt.org/directory",
                    "privateKeySecretRef": {"name": f"{issuer_name}-account"},
                    "solvers": [{
                        "selector": {"dnsNames": [host]},
                        "dns01": {"cnameStrategy": "Follow", "cloudflare": {
                            "apiTokenSecretRef": {"name": credential, "key": "api-token"},
                        }},
                    }],
                })
                certificate = resource(certificate_docs, "Certificate")
                self.assertEqual(certificate["metadata"]["name"], tls_name)
                self.assertEqual(certificate["metadata"]["namespace"], NAMESPACE)
                self.assertEqual(certificate["spec"], {
                    "secretName": tls_name,
                    "dnsNames": [host],
                    "issuerRef": {"name": issuer_name, "kind": "Issuer", "group": "cert-manager.io"},
                    "privateKey": {"rotationPolicy": "Always"},
                })
                pod = resource(docs, "Deployment")["spec"]["template"]["spec"]
                tls, = (vol["secret"] for vol in pod["volumes"] if vol["name"] == "tls")
                self.assertEqual(tls, {"secretName": tls_name, "defaultMode": 0o440})
                proxy = next(container for container in pod["containers"] if container["name"] == "tls")
                self.assertIn({"name": "tls", "mountPath": "/etc/mcp-tls", "readOnly": True}, proxy["volumeMounts"])

    def test_flux_certificate_issuance_phases_are_active_and_ordered(self):
        flux = render(ROOT / "clusters/home")
        dependencies = {
            "namespace": ["kyverno-policies"],
            "credentials": ["gitea-mcp-private-namespace"],
            "issuer": ["cert-manager", "gitea-mcp-private-credentials"],
            "certificate": ["gitea-mcp-private-issuer"],
        }
        for phase, prerequisites in dependencies.items():
            with self.subTest(phase=phase):
                owner = resource(flux, "Kustomization", f"gitea-mcp-private-{phase}")
                self.assertEqual(owner["metadata"]["namespace"], "flux-system")
                spec = owner["spec"]
                self.assertEqual(spec["path"], f"./infra/gitea-mcp/certificates/{phase}")
                self.assertCountEqual(spec["dependsOn"], [{"name": name} for name in prerequisites])
                self.assertIs(spec["wait"], True)
                self.assertIs(spec["prune"], True)
                self.assertIs(spec.get("suspend", False), False)
                if phase in ("issuer", "certificate"):
                    self.assertEqual(spec["healthCheckExprs"], [{
                        "apiVersion": "cert-manager.io/v1",
                        "kind": phase.title(),
                        "current": "status.conditions.exists(c, c.type == 'Ready' && "
                                   "c.status == 'True' && c.observedGeneration == metadata.generation)",
                    }])
                elif phase == "credentials":
                    self.assertEqual(spec["decryption"], {
                        "provider": "sops", "secretRef": {"name": "sops-age"},
                    })
                else:
                    self.assertEqual(spec["deletionPolicy"], "Orphan")

        namespace, = render(CERTIFICATES / "namespace")
        self.assertEqual(namespace["kind"], "Namespace")
        self.assertEqual(namespace["metadata"]["name"], NAMESPACE)
        for mode in ("enforce", "audit", "warn"):
            labels = namespace["metadata"]["labels"]
            self.assertEqual(labels[f"pod-security.kubernetes.io/{mode}"], "restricted")
            self.assertEqual(labels[f"pod-security.kubernetes.io/{mode}-version"], "latest")

    def test_existing_dns01_ciphertext_projects_to_a_separate_secret(self):
        source_path = ROOT / "secrets/kubernetes-mcp-pilot-cloudflare-dns01.enc.yaml"
        source = yaml.safe_load(source_path.read_text())
        credential, = render(CERTIFICATES / "credentials")
        self.assertEqual((credential["apiVersion"], credential["kind"], credential["type"]),
                         ("v1", "Secret", "Opaque"))
        self.assertEqual(credential["metadata"],
                         {"name": "gitea-mcp-private-dns01", "namespace": NAMESPACE})
        self.assertEqual(source["metadata"]["namespace"], "diagnostics-pilot")
        self.assertTrue(credential.get("sops", {}).get("age"), "Missing SOPS age envelope")
        self.assertTrue(credential["sops"] == source.get("sops"), "SOPS envelope changed during render")
        field, = (key for key in ("data", "stringData") if key in credential)
        self.assertEqual(set(credential[field]), {"api-token"})
        self.assertTrue(credential[field]["api-token"].startswith("ENC["), "Expected ciphertext")
        self.assertTrue(credential[field] == source.get(field), "Encrypted token changed during render")
