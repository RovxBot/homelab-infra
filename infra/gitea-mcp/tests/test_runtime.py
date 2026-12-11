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
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import (
    HTTPRedirectHandler, HTTPCookieProcessor, HTTPSHandler, Request, build_opener,
)

import yaml

from test_manifests import MCP, PROFILES, READ_TOOLS, ROOT, profile_config, render, resource


CALLBACK = "https://oauth-callbacks.cloudflareaccess.com/cdn-cgi/access/outbound-oauth-callback"
READ_SCOPE = "read:user read:repository read:issue"
DEV_SCOPE = "read:user read:repository write:issue"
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
        cls.deployments = {profile: render(MCP / profile) for profile in PROFILES}

        gitea = resource(yaml.safe_load_all((ROOT / "apps/gitea/helmrelease.yaml").read_text()), "HelmRelease")
        image = gitea["spec"]["values"]["image"]
        gitea_image = f"{image['registry']}/{image['repository']}:{image['tag']}-rootless@{image['digest']}"
        cls.issuer = "https://fixture-forge:3000"
        forge_tls = cls.folder / "forge-tls"
        certificate(forge_tls, "fixture-forge", 1, ",IP:127.0.0.1")
        cls.forge = cls.run_container(
            "forge", "--network", cls.network, "--network-alias", "fixture-forge",
            "-p", "127.0.0.1::3000", "-v", f"{forge_tls}:/fixture-tls:ro",
            "-e", "GITEA__database__DB_TYPE=sqlite3",
            "-e", "GITEA__security__INSTALL_LOCK=true",
            "-e", "GITEA__service__DISABLE_REGISTRATION=true",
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

        # Reserve the first account. All tokens below belong to non-admin users.
        cls.create_user("fixture-bootstrap")
        owner = cls.create_user("fixture-owner")
        outsider = cls.create_user("fixture-outsider")
        status, _, _ = cls.request("/api/v1/user/repos", credentials=owner,
                                   payload={"name": "sandbox", "private": True, "auto_init": True})
        if status != 201:
            raise AssertionError(f"fixture repository creation returned {status}")
        cls.tokens = {
            "readonly": cls.authorize(owner, READ_SCOPE),
            "development": cls.authorize(owner, DEV_SCOPE),
            "outsider": cls.authorize(outsider, DEV_SCOPE),
        }
        cls.endpoints = {
            profile: cls.start_origin(profile, docs, forge_tls / "tls.crt")
            for profile, docs in cls.deployments.items()
        }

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
    def authorize(cls, credentials, scope):
        status, _, body = cls.request("/api/v1/user", credentials=credentials)
        if status != 200 or json.loads(body)["is_admin"]:
            raise AssertionError("OAuth fixture user must be an authenticated non-admin")
        status, _, body = cls.request("/api/v1/user/applications/oauth2", credentials=credentials,
                                      payload={"name": scope, "redirect_uris": [CALLBACK],
                                               "confidential_client": True})
        if status != 201:
            raise AssertionError(f"fixture OAuth registration returned {status}")
        app = json.loads(body)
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
        return json.loads(body)["access_token"]

    @classmethod
    def start_origin(cls, profile, docs, forge_ca):
        config = profile_config(docs)
        host = config["MCP_HOST"]
        mcp, tls = resource(docs, "Deployment")["spec"]["template"]["spec"]["containers"]
        root = cls.folder / profile
        root.mkdir()
        config_path = root / "nginx.conf.template"
        config_path.write_text(resource(docs, "ConfigMap", "gitea-mcp-proxy-")["data"]["nginx.conf.template"])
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
            "-v", f"{config_path}:/etc/mcp-proxy/nginx.conf.template:ro",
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

    def rpc(self, profile, token, method, **params):
        status, _, body = self.origin_request(self.endpoints[profile], "/mcp", token, {
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
        })
        self.assertEqual(status, 200)
        if body.startswith("event:"):
            body = next(line[6:] for line in body.splitlines() if line.startswith("data: "))
        return json.loads(body)

    def test_tls_metadata_and_unauthenticated_requests(self):
        for profile, endpoint in self.endpoints.items():
            with self.subTest(profile=profile):
                host = endpoint[0]
                bare_status, _, bare_body = self.origin_request(endpoint, PROTECTED_RESOURCE_PATH.removesuffix("/mcp"))
                status, _, body = self.origin_request(endpoint, PROTECTED_RESOURCE_PATH)
                self.assertEqual((bare_status, status), (200, 200))
                metadata = json.loads(body)
                self.assertEqual(json.loads(bare_body), metadata)
                self.assertEqual(metadata["resource"], f"https://{host}/mcp")
                self.assertEqual(metadata["authorization_servers"], [self.issuer])
                self.assertEqual(metadata["bearer_methods_supported"], ["header"])
                prefix = "read" if profile == "readonly" else "write"
                self.assertEqual(set(metadata["scopes_supported"]), {
                    f"{prefix}:{scope}" for scope in (
                        "repository", "issue", "user", "organization", "notification", "package", "misc",
                    )
                })
                status, headers, _ = self.origin_request(endpoint, "/mcp")
                self.assertEqual(status, 401)
                self.assertIn(f'resource_metadata="https://{host}{PROTECTED_RESOURCE_PATH}"', headers)
                self.assertEqual(self.origin_request(endpoint, "/mcp", "invalid-fixture-token")[0], 401)
                self.assertEqual(self.origin_request(endpoint, "/healthz")[0], 404)
                self.assertEqual(self.origin_request(endpoint, "/livez")[0], 404)
                pod = resource(self.deployments[profile], "Deployment")["spec"]["template"]["spec"]
                tls = next(container for container in pod["containers"] if container["name"] == "tls")
                for probe in ("readinessProbe", "livenessProbe"):
                    command("docker", "exec", f"{self.prefix}-{profile}-tls", *tls[probe]["exec"]["command"])
                self.assertEqual(self.origin_request(endpoint, "/login/oauth/access_token")[0], 404)
                self.assertEqual(self.origin_request(endpoint, PROTECTED_RESOURCE_PATH, http_host="wrong.invalid")[0], 421)
                with self.assertRaisesRegex(AssertionError, "curl --silent failed with status 35"):
                    self.origin_request(endpoint, PROTECTED_RESOURCE_PATH, sni="wrong.invalid")

    def test_catalog_and_gitea_authorization(self):
        target = {"owner": "fixture-owner", "repo": "sandbox"}
        for profile in PROFILES:
            with self.subTest(profile=profile):
                token = self.tokens[profile]
                initialized = self.rpc(profile, token, "initialize", protocolVersion="2025-11-25",
                                       capabilities={}, clientInfo={"name": "fixture", "version": "1"})
                self.assertIn("serverInfo", initialized["result"])
                result = self.rpc(profile, token, "tools/list")["result"]
                tools = READ_TOOLS | ({"issue_write"} if profile == "development" else set())
                self.assertEqual({tool["name"] for tool in result["tools"]}, tools)
                who = self.rpc(profile, token, "tools/call", name="get_me", arguments={})
                self.assertIn("fixture-owner", json.dumps(who["result"]))
        write = {"method": "create", "title": "fixture issue", **target}
        self.assertIn("error", self.rpc("readonly", self.tokens["development"], "tools/call",
                                        name="issue_write", arguments=write))
        for key in ("readonly", "outsider"):
            result = self.rpc("development", self.tokens[key], "tools/call",
                              name="issue_write", arguments=write)
            self.assertIs(result["result"]["isError"], True)
        result = self.rpc("development", self.tokens["development"], "tools/call",
                          name="issue_write", arguments=write)
        self.assertFalse(result["result"].get("isError", False))
        write_path = "/api/v1/repos/fixture-owner/sandbox/contents/fixture.txt"
        status, _, _ = self.request(write_path, token=self.tokens["development"],
                                    payload={"content": "Zml4dHVyZQ==", "message": "fixture"})
        self.assertEqual(status, 403)

    def test_projected_keypair_rotation(self):
        endpoint = self.endpoints["readonly"]
        projection = endpoint[3]
        tls = resource(self.deployments["readonly"], "Deployment")["spec"]["template"]["spec"]["containers"][1]
        command("docker", "run", "--rm", "--network", "none", "--user", "0:0",
                "-v", f"{self.prefix}-readonly-tls:/keys", "--entrypoint", "/bin/sh",
                tls["image"], "-ec", "cd /keys && ln -s generation-2 ..next && mv -T ..next ..data")
        host, port, _, _ = endpoint
        context = ssl.create_default_context(cafile=projection / "generation-2" / "tls.crt")
        with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as connection:
            with context.wrap_socket(connection, server_hostname=host) as connection:
                self.assertEqual(connection.getpeercert()["serialNumber"], "02")
        result = self.rpc("readonly", self.tokens["readonly"], "tools/call", name="get_me", arguments={})
        self.assertIn("fixture-owner", json.dumps(result["result"]))
