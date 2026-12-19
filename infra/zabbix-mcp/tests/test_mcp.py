"""Run the rendered MCP configuration against pinned binaries and a disposable API."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

import yaml


REPO = Path(__file__).resolve().parents[3]
MCP = REPO / 'infra/zabbix-mcp'
ORIGIN = 'zabbix-mcp.internal.cooked.beer'
API = 'zabbix-mcp-api.zabbix.svc.cluster.local'
READ_TOOLS = {
    'hostgroup_get': 'hostgroup.get',
    'host_get': 'host.get',
    'problem_get': 'problem.get',
    'template_get': 'template.get',
    'item_get': 'item.get',
    'lld_get': 'discoveryrule.get',
    'history_get': 'history.get',
    'trigger_get': 'trigger.get',
}
READS = set(READ_TOOLS.values())


def render(path):
    manifest = subprocess.check_output(
        ['kustomize', 'build', '--load-restrictor', 'LoadRestrictionsNone', str(REPO / path)],
        text=True,
    )
    return list(yaml.safe_load_all(manifest))


def resource(documents, kind, name):
    item, = (doc for doc in documents if doc['kind'] == kind and doc['metadata']['name'] == name)
    return item


class ManifestTests(unittest.TestCase):
    def test_explicit_read_only_allowlist(self):
        rules = [line.strip() for line in (MCP / 'zabbix_mcp_server.conf').read_text().splitlines()
                 if line.startswith(('AllowTool', 'DenyTool'))]
        self.assertEqual(rules, [f'AllowTool={name}' for name in READ_TOOLS] + ['DenyTool=*'])

    def test_exact_network_paths(self):
        policies = render('infra/zabbix-mcp/policies')
        ingress = resource(policies, 'CiliumNetworkPolicy', 'zabbix-mcp')['spec']
        connector = resource(policies, 'CiliumNetworkPolicy', 'cloudflared-mcp-zabbix-egress')['spec']
        frontend = resource(render('infra/zabbix-mcp/certificates/api'),
                            'CiliumNetworkPolicy', 'zabbix-frontend-mcp-api')['spec']
        for policy, name, app, account, port in [
            (ingress['ingress'], 'cloudflared-mcp', 'cloudflared-mcp', 'cloudflared-mcp', '8443'),
            (connector['egress'][1:], 'zabbix', 'zabbix-mcp', 'zabbix-mcp', '8443'),
            (ingress['egress'][1:], 'zabbix', 'zabbix-frontend', 'default', '8444'),
            (frontend['ingress'][:1], 'zabbix', 'zabbix-mcp', 'zabbix-mcp', '8444'),
        ]:
            rule, = policy
            self.assertEqual(rule.get('fromEndpoints', rule.get('toEndpoints')), [{'matchLabels': {
                'k8s:io.kubernetes.pod.namespace': name,
                'k8s:app': app,
                'k8s:io.cilium.k8s.policy.serviceaccount': account,
            }}])
            self.assertEqual(rule['toPorts'], [{'ports': [{'port': port, 'protocol': 'TCP'}]}])
        self.assertEqual(frontend['ingress'][1:], [{
            'fromEntities': ['host'], 'toPorts': [{'ports': [{'port': '2001', 'protocol': 'TCP'}]}],
        }])
        target = 'zabbix-mcp.zabbix.svc.cluster.local'
        for policy, fqdn in [(connector, target), (ingress, API)]:
            dns = policy['egress'][0]
            self.assertEqual(dns['toPorts'], [{
                'ports': [{'port': '53', 'protocol': 'ANY'}],
                'rules': {'dns': [{'matchName': fqdn}]},
            }])
            self.assertEqual(dns['toEndpoints'], [{'matchLabels': {
                'k8s:io.kubernetes.pod.namespace': 'kube-system',
                'k8s:k8s-app': 'kube-dns',
                'k8s:io.cilium.k8s.policy.serviceaccount': 'coredns',
            }}])
        self.assertIn(f'rewrite stop name exact {ORIGIN}. {target}.',
                      (REPO / 'infra/cloudflared-mcp/Corefile').read_text())

    def test_private_services_and_secret_projections(self):
        docs = render('infra/zabbix-mcp')
        api = render('infra/zabbix-access')
        for objects, name in [(docs, 'zabbix-mcp'), (api, 'zabbix-mcp-api')]:
            service = resource(objects, 'Service', name)['spec']
            self.assertEqual(service['type'], 'ClusterIP')
            self.assertEqual(len(service['ports']), 1)
            self.assertEqual(service['ports'][0]['port'], 443)
        namespace = resource(render('infra/zabbix/namespace'), 'Namespace', 'zabbix')
        self.assertEqual(namespace['metadata']['labels']['pod-security.kubernetes.io/enforce'], 'restricted')
        self.assertEqual(namespace['metadata']['annotations']['kustomize.toolkit.fluxcd.io/prune'], 'disabled')
        sa = resource(docs, 'ServiceAccount', 'zabbix-mcp')
        self.assertIs(sa['automountServiceAccountToken'], False)
        pod = resource(docs, 'Deployment', 'zabbix-mcp')['spec']['template']['spec']
        self.assertEqual(pod['serviceAccountName'], 'zabbix-mcp')
        self.assertIs(pod['automountServiceAccountToken'], False)
        self.assertIs(pod['securityContext']['runAsNonRoot'], True)
        self.assertEqual(pod['securityContext']['seccompProfile']['type'], 'RuntimeDefault')
        self.assertEqual({v['name']: v['secret']['secretName'] for v in pod['volumes'] if 'secret' in v},
                         {'api-ca': 'zabbix-mcp-api-root', 'origin-tls': 'zabbix-mcp-origin-tls'})
        authority, = (v['secret'] for v in pod['volumes'] if v['name'] == 'api-ca')
        self.assertEqual(authority['items'], [{'key': 'tls.crt', 'path': 'ca.crt'}])
        for container in pod['containers']:
            security = container['securityContext']
            self.assertGreater(security['runAsUser'], 0)
            self.assertIs(security['allowPrivilegeEscalation'], False)
            self.assertIs(security['readOnlyRootFilesystem'], True)
            self.assertEqual(security['capabilities'], {'drop': ['ALL']})
            self.assertRegex(container['image'], r'@sha256:[a-f0-9]{64}$')
        self.assertFalse({'Role', 'RoleBinding', 'ClusterRole', 'ClusterRoleBinding', 'Ingress'} &
                         {doc['kind'] for doc in docs})


def openssl(*args):
    subprocess.run(['openssl', *map(str, args)], check=True, capture_output=True)


def issue_cert(root, target, host, serial):
    target.mkdir()
    key, cert = target / 'tls.key', target / 'tls.crt'
    csr = target / 'request.csr'
    extensions = target / 'extensions'
    san = f'IP:{host}' if host == '127.0.0.1' else f'DNS:{host}'
    extensions.write_text(
        f'subjectAltName={san}\nextendedKeyUsage=serverAuth\n'
        'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n'
        'subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n'
    )
    openssl('req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', f'/CN={host}',
            '-keyout', key, '-out', csr)
    openssl('x509', '-req', '-in', csr, '-CA', root / 'ca.crt', '-CAkey', root / 'ca.key',
            '-set_serial', serial, '-days', 1, '-extfile', extensions, '-out', cert)
    key.chmod(0o644)  # Synthetic test fixture only.


class FixtureAPI(ThreadingHTTPServer):
    def __init__(self, tls):
        super().__init__(('127.0.0.1', 0), FixtureHandler)
        self.calls = []
        self.token = secrets.token_hex(32)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(tls / 'tls.crt', tls / 'tls.key')
        self.socket = context.wrap_socket(self.socket, server_side=True)


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        method = request['method']
        authenticated = self.headers.get('Authorization') == f'Bearer {self.server.token}'
        self.server.calls.append((self.path, method, authenticated))
        response = {'jsonrpc': '2.0', 'id': request['id']}
        if method == 'apiinfo.version':
            response['result'] = '8.0.0'
        elif not authenticated:
            response['error'] = {'code': -32602, 'message': 'Invalid params.', 'data': 'Not authorized.'}
        elif method not in READS:
            response['error'] = {'code': -32602, 'message': 'Invalid params.', 'data': 'No permissions.'}
        elif method == 'host.get':
            response['result'] = [{'hostid': '1', 'host': 'disposable-host'}]
        elif method == 'history.get':
            response['result'] = [{'itemid': '1', 'clock': str(int(time.time()) - 30),
                                   'ns': '0', 'value': '42'}]
        else:
            response['result'] = []
        body = json.dumps(response).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def launch(container, root, folder, mounts):
    security = container['securityContext']
    command = [*container['command'], *container['args']]
    command[2] = command[2].replace('/etc/zabbix-mcp/', '/tmp/config/')
    for host, target in mounts:
        host.chmod(0o755 if host.is_dir() else 0o644)
    if root:
        args = ['bwrap', '--die-with-parent', '--ro-bind', root, '/', '--proc', '/proc',
                '--dev', '/dev', '--tmpfs', '/tmp']
        for host, target in mounts:
            args += ['--ro-bind', str(host), target]
        args += ['--setenv', 'SSL_CERT_FILE', '/tmp/fixture-ca/ca.crt', '--', *command]
    else:
        args = [
            'docker', 'run', '--rm', '--name', f'zabbix-mcp-test-{secrets.token_hex(6)}',
            '--network', 'host', '--read-only', '--tmpfs', '/tmp:rw,mode=1777',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
            '--user', f"{security['runAsUser']}:{security['runAsGroup']}",
            '--env', 'SSL_CERT_FILE=/tmp/fixture-ca/ca.crt',
        ]
        for host, target in mounts:
            args += ['--volume', f'{host}:{target}:ro']
        args += ['--entrypoint', command[0], container['image'], *command[1:]]
    log = (folder / f"{container['name']}.log").open('w')
    process = subprocess.Popen(args, stdout=log, stderr=log)
    log.close()
    return process


class OriginConnection(http.client.HTTPSConnection):
    # Connect only to the disposable loopback listener, with production SNI.
    def connect(self):
        raw = socket.create_connection(('127.0.0.1', self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix='zabbix-mcp-test-')
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        folder = cls.folder
        openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', 1,
                '-subj', '/CN=Disposable MCP CA', '-keyout', folder / 'ca.key', '-out', folder / 'ca.crt',
                '-addext', 'basicConstraints=critical,CA:TRUE',
                '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
                '-addext', 'subjectKeyIdentifier=hash')
        tls, api_tls = folder / 'tls', folder / 'api-tls'
        issue_cert(folder, tls, ORIGIN, 1)
        issue_cert(folder, api_tls, '127.0.0.1', 2)
        cls.api = FixtureAPI(api_tls)
        cls.addClassCleanup(cls.api.server_close)
        cls.addClassCleanup(cls.api.shutdown)
        threading.Thread(target=cls.api.serve_forever, daemon=True).start()
        cls.context = ssl.create_default_context(cafile=folder / 'ca.crt')
        cls.token = cls.api.token

        ca = folder / 'ca'
        ca.mkdir()
        (ca / 'ca.crt').write_bytes((folder / 'ca.crt').read_bytes())
        config = folder / 'config'
        config.mkdir()
        deployment = resource(render(MCP), 'Deployment', 'zabbix-mcp')
        native, proxy = deployment['spec']['template']['spec']['containers']
        native_config = (MCP / 'zabbix_mcp_server.conf').read_text()
        native_config = native_config.replace(API, f'127.0.0.1:{cls.api.server_port}')
        # The ephemeral ports avoid interacting with any existing local services.
        with socket.socket() as first, socket.socket() as second:
            # The native config accepts ports only through 32767.
            for candidate in range(18080, 18180):
                try:
                    first.bind(('127.0.0.1', candidate))
                except OSError:
                    continue
                break
            else:
                raise RuntimeError('No disposable native port is available')
            second.bind(('127.0.0.1', 0))
            native_port, cls.port = first.getsockname()[1], second.getsockname()[1]
        (config / 'zabbix_mcp_server.conf').write_text(native_config.replace(
            'ListenPort=8080', f'ListenPort={native_port}'))
        proxy_config = (MCP / 'nginx.conf').read_text()
        proxy_config = proxy_config.replace('listen 8443 ssl;', f'listen 127.0.0.1:{cls.port} ssl;')
        proxy_config = proxy_config.replace('127.0.0.1:8080', f'127.0.0.1:{native_port}')
        proxy_config = proxy_config.replace('/etc/zabbix-mcp-origin-tls', '/tmp/origin-tls')
        (config / 'nginx.conf').write_text(proxy_config)
        mounts = [(config, '/tmp/config'), (ca, '/tmp/fixture-ca')]

        for container, variable, extra in [
            (native, 'ZABBIX_MCP_TEST_ROOT', []),
            (proxy, 'ZABBIX_MCP_PROXY_TEST_ROOT', [(tls, '/tmp/origin-tls')]),
        ]:
            process = launch(container, os.getenv(variable), folder, mounts + extra)
            cls.addClassCleanup(cls.stop, process)

        for _ in range(80):
            try:
                if cls.request('tools/list')[0] == 401:
                    break
            except OSError:
                pass
            time.sleep(0.25)
        else:
            raise AssertionError('disposable pinned MCP origin did not become ready')

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    @classmethod
    def request(cls, method, params=None, token=None, path='/mcp', host=ORIGIN, sni=ORIGIN):
        connection = OriginConnection(sni, cls.port, context=cls.context, timeout=3)
        headers = {'Host': host, 'Content-Type': 'application/json',
                   'Accept': 'application/json, text/event-stream'}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        try:
            payload = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}}
            connection.request('POST', path, json.dumps(payload), headers)
            response = connection.getresponse()
            body = response.read()
            return response.status, json.loads(body) if body.startswith(b'{') else None
        finally:
            connection.close()

    def test_authentication_catalog_and_read_scope(self):
        self.assertEqual(self.request('tools/list')[0], 401)
        start = len(self.api.calls)
        status, payload = self.request('initialize', {'protocolVersion': '2025-11-25',
            'capabilities': {}, 'clientInfo': {'name': 'fixture', 'version': '1'}}, self.token)
        self.assertEqual(status, 200)
        self.assertEqual(payload['result']['serverInfo']['version'], '8.0.0')
        status, payload = self.request('tools/list', token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual({tool['name'] for tool in payload['result']['tools']}, set(READ_TOOLS))
        now = int(time.time())
        for name, method in sorted(READ_TOOLS.items()):
            arguments = {'limit': 1}
            if name == 'history_get':
                arguments.update(itemids=['1'], time_from=now - 300, time_till=now,
                                 type='unsigned')
            params = {'name': name, 'arguments': arguments}
            status, payload = self.request('tools/call', params, self.token)
            self.assertEqual(status, 200)
            self.assertFalse(payload['result'].get('isError'), method)
            if method == 'host.get':
                result = json.loads(payload['result']['content'][0]['text'])
                self.assertEqual(result['results'][0]['host'], 'disposable-host')
            if method == 'history.get':
                result = json.loads(payload['result']['content'][0]['text'])
                self.assertEqual(result['results'][0]['value'], '42')
        self.assertEqual({m for path, m, auth in self.api.calls[start:] if auth and path == '/api_jsonrpc.php'},
                         READS)
        _, payload = self.request('tools/call', {'name': 'host_get', 'arguments': {}}, 'invalid')
        self.assertTrue(payload['result']['isError'])
        self.assertIn(('/api_jsonrpc.php', 'host.get', False), self.api.calls[start:])

    def test_denied_writes_and_origin_paths(self):
        calls = len(self.api.calls)
        for name in ('problem_acknowledge', 'maintenance_create', 'maintenance_update',
                     'maintenance_delete', 'macro_get', 'interface_get', 'dashboard_get',
                     'dashboard_create', 'trend_get', 'item_create', 'trigger_update'):
            _, payload = self.request('tools/call', {'name': name, 'arguments': {}}, self.token)
            self.assertTrue('error' in payload or payload.get('result', {}).get('isError'))
        self.assertEqual(len(self.api.calls), calls)
        self.assertEqual(self.request('tools/list', token=self.token, host='other.invalid')[0], 421)
        for path in ('/api_jsonrpc.php', '/mcp?other=1', '/mcp/', '/x/../mcp'):
            self.assertEqual(self.request('tools/list', token=self.token, path=path)[0], 404)
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.request('tools/list', token=self.token, sni='other.invalid')

    def test_origin_serves_renewed_leaf_without_restart(self):
        rotated = self.folder / 'replacement'
        issue_cert(self.folder, rotated, ORIGIN, 3)
        for filename in ('tls.crt', 'tls.key'):
            (rotated / filename).replace(self.folder / 'tls' / filename)
        connection = OriginConnection(ORIGIN, self.port, context=self.context, timeout=3)
        try:
            connection.connect()
            with connection.sock:
                self.assertEqual(int(connection.sock.getpeercert()['serialNumber'], 16), 3)
            self.assertEqual(self.request('tools/list', token=self.token)[0], 200)
        finally:
            connection.close()
