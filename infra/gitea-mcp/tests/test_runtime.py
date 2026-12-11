"""Disposable SQLite/OAuth and TLS fixtures using the pinned Gitea and MCP images."""

import base64
import hashlib
import html
from http.cookiejar import CookieJar
import json
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import (
    HTTPRedirectHandler, HTTPCookieProcessor, HTTPSHandler, Request, build_opener,
)

import yaml

from test_manifests import FULL_SCOPE, FULL_TOOLS, MCP, ROOT, profile_config, render, resource


CALLBACK = "https://oauth-callbacks.cloudflareaccess.com/cdn-cgi/access/outbound-oauth-callback"
READ_SCOPE = "read:user read:repository read:issue"
PROFILE = "readonly"  # The deployed origin keeps its existing resource names.
PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource/mcp"


def command(*args, input_text=None):
    result = subprocess.run(args, input=input_text, text=True, capture_output=True, timeout=180)
    if result.returncode:
        raise AssertionError(f"{args[0]} {args[1]} failed with status {result.returncode}")
    return result.stdout.strip()


def certificate(folder, host, serial, extra_san=""):
    folder.mkdir()
    command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}{extra_san}",
            "-set_serial", str(serial), "-keyout", str(folder / "tls.key"),
            "-out", str(folder / "tls.crt"))
    # The only keys on this filesystem are short-lived fixture keys.
    (folder / "tls.key").chmod(0o644)


class FixtureRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, new_url):
        if urlsplit(request.full_url).netloc != urlsplit(new_url).netloc:
            return None
        return super().redirect_request(request, fp, code, msg, headers, new_url)


class RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="gitea-mcp-test-")
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        cls.prefix = "gitea-mcp-test-" + secrets.token_hex(4)
        cls.network = command("docker", "network", "create", cls.prefix)
        cls.addClassCleanup(command, "docker", "network", "rm", cls.network)
        cls.documents = render(MCP / PROFILE)

        gitea = resource(yaml.safe_load_all((ROOT / "apps/gitea/helmrelease.yaml").read_text()), "HelmRelease")
        values = gitea["spec"]["values"]
        image = values["image"]
        auth_env = []
        for section in ("service", "oauth2_client", "session"):
            for key, value in values["gitea"]["config"][section].items():
                if isinstance(value, bool):
                    value = json.dumps(value)
                auth_env.extend(("-e", f"GITEA__{section}__{key}={value}"))
        gitea_image = f"{image['registry']}/{image['repository']}:{image['tag']}-rootless@{image['digest']}"
        cls.issuer = "https://fixture-forge:3000"
        forge_tls = cls.folder / "forge-tls"
        certificate(forge_tls, "fixture-forge", 1, ",IP:127.0.0.1")
        cls.forge = cls.run_container(
            "forge", "--network", cls.network, "--network-alias", "fixture-forge",
            "-p", "127.0.0.1::3000", "-v", f"{forge_tls}:/fixture-tls:ro",
            "-e", "GITEA__database__DB_TYPE=sqlite3",
            "-e", "GITEA__security__INSTALL_LOCK=true",
            *auth_env,
            "-e", "SSL_CERT_FILE=/fixture-tls/tls.crt",
            "-e", "GITEA__actions__ENABLED=false",
            "-e", f"GITEA__server__ROOT_URL={cls.issuer}/",
            "-e", "GITEA__server__PROTOCOL=https",
            "-e", "GITEA__server__CERT_FILE=/fixture-tls/tls.crt",
            "-e", "GITEA__server__KEY_FILE=/fixture-tls/tls.key",
            gitea_image,
        )
        cls.forge_url = "https://" + command("docker", "port", cls.forge, "3000/tcp")
        cls.context = ssl.create_default_context(cafile=forge_tls / "tls.crt")
        for _ in range(45):
            try:
                if cls.request("/api/healthz")[0] == 200:
                    break
            except (URLError, ConnectionError):
                pass
            time.sleep(1)
        else:
            raise AssertionError("disposable Gitea fixture did not become ready")

        entra, = (source for source in values["gitea"]["oauth"] if source["name"] == "entra")
        # Use local OIDC discovery and fixture credentials so Entra availability
        # does not affect the test. The login-source settings match the release.
        command("docker", "exec", cls.forge, "gitea", "admin", "auth", "add-oauth",
                "--name", entra["name"], "--provider", entra["provider"],
                "--key", "fixture-entra-client", "--secret", secrets.token_urlsafe(24),
                "--auto-discover-url", cls.issuer + "/.well-known/openid-configuration",
                "--scopes", entra["scopes"], "--group-claim-name", entra["groupClaimName"],
                "--admin-group", entra["adminGroup"])
        status, _, login = cls.request("/explore/repos")
        if status != 200 or "/user/oauth2/entra" not in login:
            raise AssertionError("fixture Gitea browsing did not require sign-in with the Entra OIDC source")

        # Reserve the first account. All tokens below belong to non-admin users.
        cls.create_user("fixture-bootstrap")
        owner = cls.create_user("fixture-owner")
        outsider = cls.create_user("fixture-outsider")
        status, _, _ = cls.request("/api/v1/user/repos", credentials=owner,
                                   payload={"name": "sandbox", "private": True, "auto_init": True})
        if status != 201:
            raise AssertionError(f"fixture repository creation returned {status}")
        status, _, body = cls.request("/api/v1/user", credentials=owner)
        if status != 200:
            raise AssertionError("fixture owner account could not be resolved")
        cls.owner_id = str(json.loads(body)["id"])
        status, _, _ = cls.request("/api/v1/user/repos", credentials=outsider,
                                   payload={"name": "private", "private": True, "auto_init": True})
        if status != 201:
            raise AssertionError("fixture outsider repository could not be created")
        cls.owner_credentials = owner
        cls.app = cls.register_app(owner, "portal")
        cls.owner_grant = cls.authorize(owner, FULL_SCOPE, cls.app)
        cls.outsider_grant = cls.authorize(outsider, FULL_SCOPE, cls.app)
        cls.wrong_app = cls.authorize(owner, FULL_SCOPE, cls.register_app(owner, "other"))
        cls.endpoint = cls.start_origin(PROFILE, cls.documents, forge_tls / "tls.crt")

    @classmethod
    def run_container(cls, name, *args):
        name = f"{cls.prefix}-{name}"
        command("docker", "run", "-d", "--name", name, *args)
        cls.addClassCleanup(command, "docker", "rm", "-fv", name)
        return name

    @classmethod
    def create_user(cls, user):
        password = secrets.token_urlsafe(24)
        command("docker", "exec", cls.forge, "gitea", "admin", "user", "create",
                "--username", user, "--password", password, "--email", f"{user}@example.invalid",
                "--must-change-password=false")
        return user, password

    @classmethod
    def request(cls, path, credentials=None, token=None, payload=None, form=None, browser=None):
        headers = {"Origin": cls.forge_url, "Sec-Fetch-Site": "same-origin"}
        if credentials:
            encoded = base64.b64encode(":".join(credentials).encode()).decode()
            headers["Authorization"] = f"Basic {encoded}"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode()
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urlencode(form).encode()
        opener = browser or build_opener(HTTPSHandler(context=cls.context), FixtureRedirects())
        request = Request(cls.forge_url + path, data, headers)
        try:
            response = opener.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.code, response.headers, response.read().decode()

    @classmethod
    def register_app(cls, credentials, name):
        status, _, body = cls.request("/api/v1/user", credentials=credentials)
        if status != 200 or json.loads(body)["is_admin"]:
            raise AssertionError("OAuth fixture user must be an authenticated non-admin")
        status, _, body = cls.request("/api/v1/user/applications/oauth2", credentials=credentials,
                                      payload={"name": name, "redirect_uris": [CALLBACK],
                                               "confidential_client": True})
        if status != 201:
            raise AssertionError(f"fixture OAuth registration returned {status}")
        return json.loads(body)

    @classmethod
    def authorize(cls, credentials, scope, app):
        verifier = secrets.token_urlsafe(40)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(24)
        browser = build_opener(HTTPSHandler(context=cls.context), HTTPCookieProcessor(CookieJar()),
                               FixtureRedirects())
        cls.request("/user/login", browser=browser)
        cls.request("/user/login", form={"user_name": credentials[0], "password": credentials[1]},
                    browser=browser)
        status, _, consent = cls.request("/login/oauth/authorize?" + urlencode({
            "client_id": app["client_id"], "redirect_uri": CALLBACK, "response_type": "code",
            "scope": scope, "state": state, "code_challenge_method": "S256", "code_challenge": challenge,
        }), browser=browser)
        fields = {key: html.unescape(value) for key, value in re.findall(
            r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"', consent,
        )}
        if status != 200 or set(fields.get("scope", "").split()) != set(scope.split()):
            raise AssertionError("Gitea consent did not show the exact requested scopes")
        status, headers, _ = cls.request("/login/oauth/grant", form={**fields, "granted": "true"}, browser=browser)
        target = urlsplit(headers.get("Location", ""))
        query = parse_qs(target.query)
        if status != 303 or target._replace(query="").geturl() != CALLBACK or query.get("state") != [state]:
            raise AssertionError(f"OAuth consent produced an unexpected callback ({status})")
        if "code" not in query:
            raise AssertionError("Gitea did not issue an authorization code")
        status, _, body = cls.request("/login/oauth/access_token", form={
            "grant_type": "authorization_code", "code": query["code"][0], "code_verifier": verifier,
            "redirect_uri": CALLBACK, "client_id": app["client_id"], "client_secret": app["client_secret"],
        })
        if status != 200:
            raise AssertionError(f"OAuth token exchange returned {status}")
        return json.loads(body)

    @classmethod
    def start_origin(cls, profile, docs, forge_ca):
        config = profile_config(docs)
        host = config["MCP_HOST"]
        mcp, tls = resource(docs, "Deployment")["spec"]["template"]["spec"]["containers"]
        root = cls.folder / profile
        root.mkdir()
        proxy_config = root / "proxy"
        proxy_config.mkdir()
        for name, content in resource(docs, "ConfigMap", "gitea-mcp-proxy-")["data"].items():
            (proxy_config / name).write_text(content)
        projection = root / "projection"
        projection.mkdir()
        for serial in (1, 2):
            certificate(projection / f"generation-{serial}", host, serial)
        (projection / "..data").symlink_to("generation-1")
        for file in ("tls.crt", "tls.key"):
            (projection / file).symlink_to(f"..data/{file}")
        ca = root / "ca.pem"
        ca.write_bytes(b"".join((projection / f"generation-{serial}" / "tls.crt").read_bytes()
                                for serial in (1, 2)))
        volume = command("docker", "volume", "create", f"{cls.prefix}-{profile}-tls")
        cls.addClassCleanup(command, "docker", "volume", "rm", volume)
        command("docker", "run", "--rm", "--network", "none", "--user", "0:0",
                "-v", f"{projection}:/source:ro", "-v", f"{volume}:/keys",
                "--entrypoint", "/bin/sh", tls["image"], "-ec", "cp -a /source/. /keys/")
        restrictions = ["--user", "65532:65532", "--cap-drop=ALL",
                        "--security-opt=no-new-privileges", "--read-only"]
        server = cls.run_container(
            f"{profile}-mcp", "--network", cls.network, "-p", "127.0.0.1::8443", *restrictions,
            "-e", f"GITEA_HOST={cls.issuer}", "-e", "GITEA_MCP_HEALTHCHECK_FILE=",
            "-e", "GITEA_CA_CERT=/forge-ca.crt", "-v", f"{forge_ca}:/forge-ca.crt:ro",
            "-e", f"GITEA_READONLY={config['GITEA_READONLY']}",
            "-e", f"GITEA_TOOLS={config['GITEA_TOOLS']}",
            mcp["image"], *mcp["command"],
            *(arg.replace("$(MCP_HOST)", host) for arg in mcp["args"]),
        )
        cls.run_container(
            f"{profile}-tls", "--network", f"container:{server}", *restrictions,
            "--tmpfs", "/tmp:mode=1777,size=16m", "-e", f"MCP_HOST={host}",
            "-e", f"MCP_GITEA_ISSUER={cls.issuer}", "-e", "MCP_DNS_RESOLVER=127.0.0.11",
            "-e", f"MCP_GITEA_SCOPES={FULL_SCOPE}", "-e", f"MCP_GITEA_OWNER_ID={cls.owner_id}",
            "-e", f"MCP_GITEA_CLIENT_ID={cls.app['client_id']}",
            "-e", f"MCP_GITEA_CLIENT_SECRET={cls.app['client_secret']}",
            "-e", "MCP_GITEA_CA=/forge-ca.crt", "-v", f"{forge_ca}:/forge-ca.crt:ro",
            "-v", f"{proxy_config}:/etc/mcp-proxy:ro",
            "-v", f"{volume}:/etc/mcp-tls:ro", "--entrypoint", tls["command"][0],
            tls["image"], *tls["command"][1:], *tls["args"],
        )
        port = command("docker", "port", server, "8443/tcp").rsplit(":", 1)[1]
        for _ in range(20):
            try:
                endpoint = (host, port, ca, projection)
                if cls.origin_request(endpoint, PROTECTED_RESOURCE_PATH)[0] == 200:
                    return endpoint
            except AssertionError:
                pass
            time.sleep(0.5)
        raise AssertionError(f"{profile} TLS origin did not become ready")

    @staticmethod
    def origin_request(endpoint, path, token=None, rpc=None, http_host=None, sni=None):
        host, port, ca, _ = endpoint
        sni = sni or host
        headers = [f"Host: {http_host or host}", "Accept: application/json, text/event-stream"]
        if token:
            headers.append(f"Authorization: Bearer {token}")
        args = ["--json", json.dumps(rpc)] if rpc else []
        response = command(
            "curl", "--silent", "--noproxy", "*", "--max-time", "6", "--cacert", str(ca),
            "--connect-to", f"{sni}:443:127.0.0.1:{port}", "--include", "--header", "@-",
            *args, f"https://{sni}{path}", input_text="\n".join(headers) + "\n",
        )
        head, _, body = response.partition("\n\n")
        return int(head.split()[1]), head.lower(), body

    def rpc(self, token, method, **params):
        status, _, body = self.origin_request(self.endpoint, "/mcp", token, {
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
        })
        self.assertEqual(status, 200)
        if body.startswith("event:"):
            body = next(line[6:] for line in body.splitlines() if line.startswith("data: "))
        return json.loads(body)

    def test_tls_metadata_and_unauthenticated_requests(self):
        endpoint = self.endpoint
        host = endpoint[0]
        bare_status, _, bare_body = self.origin_request(endpoint, PROTECTED_RESOURCE_PATH.removesuffix("/mcp"))
        status, _, body = self.origin_request(endpoint, PROTECTED_RESOURCE_PATH)
        self.assertEqual((bare_status, status), (200, 200))
        metadata = json.loads(body)
        self.assertEqual(json.loads(bare_body), metadata)
        self.assertEqual(metadata["resource"], f"https://{host}/mcp")
        self.assertEqual(metadata["authorization_servers"], [self.issuer])
        self.assertEqual(metadata["bearer_methods_supported"], ["header"])
        self.assertEqual(set(metadata["scopes_supported"]), set(FULL_SCOPE.split()))
        status, headers, _ = self.origin_request(endpoint, "/mcp")
        self.assertEqual(status, 401)
        self.assertIn(f'resource_metadata="https://{host}{PROTECTED_RESOURCE_PATH}"', headers)
        self.assertIn(f'scope="{FULL_SCOPE}"', headers)
        for token in ("invalid-fixture-token", self.owner_grant["refresh_token"], self.wrong_app["access_token"]):
            self.assertEqual(self.origin_request(endpoint, "/mcp", token)[0], 401)
        self.assertEqual(self.origin_request(endpoint, "/mcp", self.outsider_grant["access_token"])[0], 403)
        for path in ("/healthz", "/livez", "/login/oauth/access_token", "/login/oauth/introspect"):
            self.assertEqual(self.origin_request(endpoint, path)[0], 404)
        pod = resource(self.documents, "Deployment")["spec"]["template"]["spec"]
        tls = next(container for container in pod["containers"] if container["name"] == "tls")
        for probe in ("readinessProbe", "livenessProbe"):
            command("docker", "exec", f"{self.prefix}-{PROFILE}-tls", *tls[probe]["exec"]["command"])
        self.assertEqual(self.origin_request(endpoint, PROTECTED_RESOURCE_PATH, http_host="wrong.invalid")[0], 421)
        with self.assertRaisesRegex(AssertionError, "curl --silent failed with status 35"):
            self.origin_request(endpoint, PROTECTED_RESOURCE_PATH, sni="wrong.invalid")

    def test_json_introspection_authenticates_client_and_returns_exact_grant(self):
        token = self.owner_grant["access_token"]
        credentials = tuple(quote(self.app[key], safe="") for key in ("client_id", "client_secret"))
        status, _, body = self.request("/login/oauth/introspect", credentials=credentials,
                                       payload={"token": token})
        self.assertEqual(status, 200)
        grant = json.loads(body)
        self.assertIs(grant["active"], True)
        self.assertEqual(grant["sub"], self.owner_id)
        self.assertEqual(grant["iss"], self.issuer)
        self.assertEqual(grant["aud"], [self.app["client_id"]])
        self.assertCountEqual(grant["scope"].split(), FULL_SCOPE.split())

        status, headers, _ = self.request("/login/oauth/introspect",
                                          credentials=(credentials[0], "wrong-fixture-secret"),
                                          payload={"token": token})
        self.assertEqual(status, 401)
        self.assertEqual(headers["WWW-Authenticate"], 'Basic realm="Gitea OAuth2"')

    def test_tampered_access_token_is_inactive_and_origin_returns_challenge(self):
        header, payload, signature = self.owner_grant["access_token"].split(".")
        first = "A" if signature[0] != "A" else "B"
        tampered = ".".join((header, payload, first + signature[1:]))
        credentials = tuple(quote(self.app[key], safe="") for key in ("client_id", "client_secret"))
        status, _, body = self.request("/login/oauth/introspect", credentials=credentials,
                                       payload={"token": tampered})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"active": False})

        status, headers, body = self.origin_request(self.endpoint, "/mcp", tampered)
        self.assertEqual(status, 401)
        self.assertIn('error="invalid_token"', headers)
        self.assertEqual(json.loads(body), {"error": "authorization_required"})

    def test_catalog_and_gitea_authorization(self):
        token = self.owner_grant["access_token"]
        target = {"owner": "fixture-owner", "repo": "sandbox"}
        initialized = self.rpc(token, "initialize", protocolVersion="2025-11-25",
                               capabilities={}, clientInfo={"name": "fixture", "version": "1"})
        self.assertIn("serverInfo", initialized["result"])
        result = self.rpc(token, "tools/list")["result"]
        self.assertEqual({tool["name"] for tool in result["tools"]}, FULL_TOOLS)
        who = self.rpc(token, "tools/call", name="get_me", arguments={})
        self.assertIn("fixture-owner", json.dumps(who["result"]))
        write = {"method": "create", "title": "fixture issue", **target}
        result = self.rpc(token, "tools/call", name="issue_write", arguments=write)
        self.assertFalse(result["result"].get("isError", False), result)
        write.update(owner="fixture-outsider", repo="private")
        result = self.rpc(token, "tools/call", name="issue_write", arguments=write)
        self.assertIs(result["result"]["isError"], True)

        for tool, arguments in (
            ("issue_read", {"method": "download_attachment", "output_path": "/dev/shm/attachment"}),
            ("release_read", {"method": "download_asset"}),
            ("actions_run_read", {"method": "download_job_log"}),
            ("actions_run_read", {"method": "download_artifact"}),
            ("repo_write", {"method": "delete_branch_protection"}),
            ("pull_request_write", {"method": "merge", "force_merge": True}),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                status, _, body = self.origin_request(self.endpoint, "/mcp", token, {
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": tool, "arguments": {**target, **arguments}},
                })
                self.assertEqual(status, 403)
                self.assertEqual(json.loads(body), {"error": "operation_outside_mcp_policy"})

    def test_wrong_scope_denied_and_can_be_reauthorized(self):
        narrow = self.authorize(self.owner_credentials, READ_SCOPE, self.app)
        try:
            self.assertEqual(self.origin_request(self.endpoint, "/mcp", narrow["access_token"])[0], 403)
        finally:
            refreshed = self.authorize(self.owner_credentials, FULL_SCOPE, self.app)
            self.owner_grant.update(refreshed)

    def test_projected_keypair_rotation(self):
        endpoint = self.endpoint
        projection = endpoint[3]
        tls = resource(self.documents, "Deployment")["spec"]["template"]["spec"]["containers"][1]
        command("docker", "run", "--rm", "--network", "none", "--user", "0:0",
                "-v", f"{self.prefix}-readonly-tls:/keys", "--entrypoint", "/bin/sh",
                tls["image"], "-ec", "cd /keys && ln -s generation-2 ..next && mv -T ..next ..data")
        host, port, _, _ = endpoint
        context = ssl.create_default_context(cafile=projection / "generation-2" / "tls.crt")
        with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as connection:
            with context.wrap_socket(connection, server_hostname=host) as connection:
                self.assertEqual(connection.getpeercert()["serialNumber"], "02")
        result = self.rpc(self.owner_grant["access_token"], "tools/call", name="get_me", arguments={})
        self.assertIn("fixture-owner", json.dumps(result["result"]))
