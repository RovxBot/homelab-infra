#!/usr/bin/env python3
"""Disposable kubelet projection qualification; never connects to production.

The runner creates a fresh user/mount/network namespace itself:
  python qualify_api_auth.py --tools <tools> --server-root <rootfs> \
    --frontend-root <rootfs> --postgres-root <rootfs> --report <sanitized.json>
Run again with --tls-only for native freshness/recovery, or add --transport-only
for the short status/TLS/process-exposure checks. Issuer/rotation and TLS suites
use the unchanged 1m/5m/3m native timing and take about 17 and 9 minutes.

Tools: checksum-verified Kubernetes 1.34.1 kube-apiserver/kubelet and etcd 3.6.4.
The temporary Python environment needs PyYAML, grpcio and cryptography. The minimal CRI stub deliberately
does not execute containers. The REAL kubelet volume manager projects/rotates
tokens for a Pending bound Pod; the native image client reads that volume in
bwrap. This is not a complete Kubernetes container-runtime/Talos canary.
"""
import argparse
import base64
from concurrent import futures
from contextlib import ExitStack
import datetime
import hashlib
import gzip
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import ssl
import sys
import re
import secrets
import traceback
import http.server
import threading
import signal


ROOT = Path(__file__).resolve().parents[4]
PINS = {'kube-apiserver': 'a170577ea20f8c37a522114a259c36ec4ed397482d8f282c265248dedf2216c3',
        'kubelet': '5a72c596c253ea0b0e5bcc6f29903fd41d1d542a7cadf3700c165a2a041a8d82'}


def wait_for(predicate, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(.2)
    raise RuntimeError('Disposable qualification timed out')


def command(argv, **kwargs):
    result = subprocess.run(argv, capture_output=True, timeout=60, **kwargs)
    if result.returncode:
        if '/usr/lib/zabbix/externalscripts/kube.get.livez' in argv:
            categories = [s for s in ['Permission denied', 'Operation not permitted',
                'Kubernetes API transport or credential file unavailable', 'No such file']
                if s.encode() in result.stdout + result.stderr]
            print('Check launch failed:', result.returncode, categories, flush=True)
        raise RuntimeError('Disposable command failed; output withheld')
    return result.stdout


def launch(stack, log, argv, env=None):
    process = subprocess.Popen(argv, stdout=log, stderr=log, env=env, start_new_session=True)
    def stop():
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
        # The shepherd may exit before native worker children. Reap only the
        # process group created by this launcher, including those descendants.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    stack.callback(stop)
    return process


def start_cri(stack, path):
    import grpc
    # Minimal protobuf wire responses; no requests or credentials are logged.
    def field(n, data):
        return bytes([n * 8 + 2, len(data)]) + data
    version = b''.join(field(n, s.encode()) for n, s in enumerate(
        ['0.1.0', 'disposable-no-containers', '0.1.0', 'v1'], 1))
    conditions = b''.join(field(1, field(1, n) + b'\x10\x01')
                          for n in [b'RuntimeReady', b'NetworkReady'])
    responses = {'Version': version, 'Status': field(1, conditions),
                 'RuntimeConfig': b'\x0a\x02\x08\x01',
                 'ListPodSandbox': b'', 'ListContainers': b'',
                 'ListContainerStats': b'', 'ListPodSandboxStats': b'',
                 'ImageFsInfo': b'', 'ListImages': b''}
    def reply(name):
        def handle(request, context):
            if name not in responses:
                context.abort(grpc.StatusCode.UNAVAILABLE, 'Fixture does not execute containers')
            return responses[name]
        return grpc.unary_unary_rpc_method_handler(handle,
            request_deserializer=lambda data: data, response_serializer=lambda data: data)
    service = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    methods = set(responses) | {'RunPodSandbox', 'PullImage', 'StopPodSandbox', 'RemovePodSandbox'}
    for name in ['RuntimeService', 'ImageService']:
        service.add_generic_rpc_handlers([grpc.method_handlers_generic_handler(
            'runtime.v1.' + name, {method: reply(method) for method in methods})])
    service.add_insecure_port('unix:' + str(path))
    service.start()
    stack.callback(lambda: service.stop(0).wait())


class API:
    def __init__(self, work):
        context = ssl.create_default_context(cafile=str(work / 'ca.crt'))
        context.load_cert_chain(work / 'admin.crt', work / 'admin.key')
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                  urllib.request.HTTPSHandler(context=context))

    def request(self, method, path, data=None):
        req = urllib.request.Request('https://127.0.0.1:443' + path,
            data=json.dumps(data).encode() if data is not None else None,
            method=method, headers={'Content-Type': 'application/json'})
        with self.opener.open(req, timeout=5) as response:
            raw = response.read()
        return json.loads(raw) if raw.startswith(b'{') else raw

    def ready(self):
        try:
            return self.request('GET', '/readyz').strip() == b'ok'
        except Exception:
            return False


def certificates(work):
    def openssl(*args):
        return command(['openssl', *args], cwd=work)
    openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'ca.key',
            '-out', 'ca.crt', '-days', '2', '-subj', '/CN=Disposable-API-CA',
            '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
    for name, subject in [('api', '/CN=kubernetes.default.svc'),
                           ('admin', '/CN=Disposable-API-Admin/O=system:masters')]:
        openssl('req', '-newkey', 'rsa:2048', '-nodes', '-keyout', name + '.key',
                '-out', name + '.csr', '-subj', subject)
        ext = work / (name + '.ext')
        ext.write_text('subjectAltName=DNS:kubernetes.default.svc,IP:127.0.0.1\n'
                       'basicConstraints=CA:FALSE\nsubjectKeyIdentifier=hash\n'
                       'authorityKeyIdentifier=keyid,issuer\n'
                       'extendedKeyUsage=serverAuth,clientAuth\n')
        openssl('x509', '-req', '-in', name + '.csr', '-CA', 'ca.crt', '-CAkey', 'ca.key',
                '-CAcreateserial', '-out', name + '.crt', '-days', '2', '-extfile', str(ext))
    openssl('genrsa', '-out', 'sa.key', '2048')


class ImageCheck:
    def __init__(self, root, work):
        self.root, self.work = root, work
        self.scripts = work / 'checks'
        self.scripts.mkdir(mode=0o755)
        self.scripts.chmod(0o755)
        for name in ['kube.get.livez', 'kube.get.readyz']:
            shutil.copyfile(ROOT / 'infra/zabbix/kubernetes/api-health.sh', self.scripts / name)
            (self.scripts / name).chmod(0o555)
        (work / 'hosts').write_text('127.0.0.1 localhost kubernetes.default.svc\n')
        (work / 'hosts').chmod(0o644)
        self.statuses = []
        self.scratch = work / 'request'
        self.scratch.mkdir(mode=0o700)
        command(['mount', '-t', 'tmpfs', '-o', 'size=1m', 'tmpfs', str(self.scratch)])
        os.chown(self.scratch, 1997, 1995)

    def sandbox(self, credential):
        return ['setpriv', '--reuid=1997', '--regid=1995', '--clear-groups',
            'bwrap', '--die-with-parent', '--unshare-user', '--ro-bind', str(self.root), '/', '--proc', '/proc', '--dev', '/dev',
            '--tmpfs', '/run', '--ro-bind', str(self.work / 'hosts'), '/etc/hosts',
            '--ro-bind', str(credential), '/var/run/zabbix-api',
            '--bind', str(self.scratch), '/var/run/zabbix-api-request',
            '--ro-bind', str(self.scripts), '/usr/lib/zabbix/externalscripts',
            '--uid', '1997', '--gid', '1995']

    def check(self, credential, expected, endpoint='livez', extra=()):
        raw = command(self.sandbox(credential) + ['--',
            '/usr/lib/zabbix/externalscripts/kube.get.' + endpoint, *extra]).decode().strip()
        if expected is None:
            assert raw == 'Kubernetes API transport or credential file unavailable'
        else:
            assert raw == 'HTTP/1.1 ' + str(expected)
        self.statuses.append({'endpoint': endpoint, 'expectedStatus': expected,
                              'result': 'verified'})

    def credential(self, name, token, ca):
        directory = self.work / name
        directory.mkdir(mode=0o755)
        directory.chmod(0o755)
        (directory / 'token').write_text(token)
        (directory / 'token').chmod(0o444)
        shutil.copyfile(ca, directory / 'ca.crt')
        (directory / 'ca.crt').chmod(0o444)
        return directory


class NativeZabbix:
    def __init__(self, args, work, stack, log, check, projection):
        self.stack, self.log = stack, log
        self.work = work / 'native'
        self.work.mkdir(mode=0o755)
        os.chown(self.work, 1997, 1995)
        passwd = work / 'passwd'
        passwd.write_text(Path('/etc/passwd').read_text() + '\nfixture:x:1997:1995:Fixture:/tmp:/bin/sh\n')
        passwd.chmod(0o644)
        self.check, self.projection = check, projection
        def sandbox(root):
            return ['setpriv', '--reuid=1997', '--regid=1995', '--clear-groups',
                'bwrap', '--die-with-parent', '--unshare-user', '--ro-bind', str(root), '/', '--proc', '/proc', '--dev', '/dev',
                '--bind', str(self.work), '/tmp', '--ro-bind', str(passwd), '/etc/passwd',
                '--uid', '1997', '--gid', '1995', '--']
        pg, web = sandbox(args.postgres_root), sandbox(args.frontend_root)
        pg_bin = '/usr/lib/postgresql/17/bin/'
        command(pg + [pg_bin + 'initdb', '-D', '/tmp/data', '-U', 'postgres', '--auth=trust'])
        launch(stack, log, pg + [pg_bin + 'postgres', '-D', '/tmp/data', '-h', '', '-k', '/tmp',
            '-c', 'log_min_error_statement=panic'])
        wait_for(lambda: subprocess.run(pg + [pg_bin + 'pg_isready', '-h', '/tmp', '-U', 'postgres'],
                                        capture_output=True).returncode == 0)
        command(pg + [pg_bin + 'createdb', '-h', '/tmp', '-U', 'postgres', 'zabbix'])
        self.psql = pg + [pg_bin + 'psql', '-h', '/tmp', '-U', 'postgres', '-d', 'zabbix',
                         '-qAt', '-v', 'ON_ERROR_STOP=1']
        schema = (args.server_root / 'usr/share/doc/zabbix-server-postgresql/postgresql/create.sql.gz').read_bytes()
        evidence = json.loads((ROOT / 'infra/zabbix/evidence/2026-11-29-rbac-correction.json').read_text())
        assert hashlib.sha256(schema).hexdigest() == evidence['nativeFixture']['schemaGzipSHA256']
        command(self.psql, input=gzip.decompress(schema))
        username, password = 'Disposable-API-Owner-' + secrets.token_hex(16), secrets.token_urlsafe(48)
        hashed = command(web + ['/usr/bin/php', '-r',
            "echo password_hash(getenv('DISPOSABLE_PASSWORD'), PASSWORD_BCRYPT);"],
            env=os.environ | {'DISPOSABLE_PASSWORD': password}).decode()
        assert re.fullmatch(r'\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}', hashed)
        command(self.psql, input=("UPDATE users SET username='" + username + "',passwd='" + hashed
                                 + "' WHERE userid=1;\n").encode())
        env = os.environ | {'DB_SERVER_TYPE': 'POSTGRESQL', 'DB_SERVER_HOST': '/tmp',
                             'DB_SERVER_DBNAME': 'zabbix', 'DB_SERVER_USER': 'postgres'}
        launch(stack, log, web + ['/usr/bin/php', '-S', '127.0.0.1:8080', '-t', '/usr/share/zabbix'], env=env)
        self.session = None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        wait_for(lambda: self.available())
        assert self.api('apiinfo.version', {}) == '8.0.0'
        self.session = self.api('user.login', {'username': username, 'password': password})
        config = ('DBHost=/tmp\nDBName=zabbix\nDBUser=postgres\nLogType=console\n'
            'PidFile=/tmp/server.pid\nSocketDir=/tmp\nListenIP=127.0.0.1\n'
            'ExternalScripts=/usr/lib/zabbix/externalscripts\n'
            'StartPollers=2\nStartHTTPAgentPollers=1\nStartPollersUnreachable=1\n'
            'CacheUpdateFrequency=1\nTimeout=10\nDebugLevel=2\n')
        (self.work / 'server.conf').write_text(config)
        (self.work / 'server.conf').chmod(0o644)
        self.server_argv = check.sandbox(projection)[:-4] + [
            '--bind', str(self.work), '/tmp', '--uid', '1997', '--gid', '1995', '--',
            '/usr/sbin/zabbix_server', '-f', '-c', '/tmp/server.conf']
        self.server = None

    def available(self):
        try:
            return self.api('apiinfo.version', {}) == '8.0.0'
        except Exception:
            return False

    def api(self, method, params):
        headers = {'Content-Type': 'application/json'}
        if self.session:
            headers['Authorization'] = 'Bearer ' + self.session
        req = urllib.request.Request('http://127.0.0.1:8080/api_jsonrpc.php',
            data=json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode(),
            headers=headers)
        with self.opener.open(req, timeout=10) as response:
            data = json.load(response)
        if 'error' in data:
            if method == 'configuration.import':
                # This request contains only the pinned credential-free export.
                print('Native import validation:', data['error'].get('data', '')[:500], flush=True)
            raise RuntimeError('Disposable native API error; response withheld')
        return data['result']

    def start(self):
        self.server = launch(self.stack, self.log, self.server_argv)

    def restart(self):
        self.stop_server()
        self.start()

    def stop_server(self):
        # Signal the native parent, not bwrap's shepherd process. Killing only
        # the shepherd can leave the old server running with its old mounts.
        if self.server.poll() is not None:
            raise RuntimeError('Disposable native server exited unexpectedly')
        native_pid = int((self.work / 'server.pid').read_text())
        os.kill(native_pid, signal.SIGTERM)
        self.server.wait(timeout=30)

    def use_credential(self, directory):
        self.stop_server()
        index = self.server_argv.index('/var/run/zabbix-api')
        self.server_argv[index - 1] = str(directory)
        self.start()

    def history(self, itemid):
        return self.api('history.get', {'history': 3, 'itemids': [itemid], 'output': 'extend',
                                       'sortfield': ['clock', 'ns'], 'sortorder': 'DESC'})

    def bootstrap(self):
        raw = gzip.decompress((ROOT / 'scripts/tests/fixtures/zabbix/template_kubernetes_cluster-8.0.0.yaml.gz').read_bytes())
        baseline_source = command(['git', '-C', str(ROOT), 'show',
            '8e44ba89cd0285c2f36ccf934b251362f248c2fc:scripts/zabbix/build_kubernetes_profile.py'])
        (self.work / 'baseline.py').write_bytes(baseline_source)
        def module(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            result = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(result)
            return result
        baseline = module('baseline_profile', self.work / 'baseline.py')
        current = module('current_profile', ROOT / 'scripts/zabbix/build_kubernetes_profile.py')
        self.rules = {k: {'createMissing': True, 'updateExisting': True} for k in
                      ['template_groups', 'host_groups', 'templates', 'items', 'discoveryRules', 'triggers', 'valueMaps']}
        self.rules['templateLinkage'] = {'createMissing': True}
        def import_profile(data):
            assert self.api('configuration.import', {'format': 'yaml', 'rules': self.rules,
                                                      'source': current.serialize(data)}) is True
        before, _ = baseline.build(raw)
        import_profile(before)
        templateid = self.api('template.get', {'filter': {'host': list(current.NAMES.values())[0]},
                                               'output': ['templateid']})[0]['templateid']
        group = self.api('hostgroup.create', {'name': 'Disposable API qualification'})['groupids'][0]
        host = self.api('host.create', {'host': 'Disposable API qualification',
            'groups': [{'groupid': group}], 'templates': [{'templateid': templateid}]})['hostids'][0]
        items = self.api('item.get', {'hostids': [host], 'output': ['itemid', 'key_', 'type']})
        self.items = {i['key_']: i for i in items if i['key_'] in ['kube.get.livez', 'kube.get.readyz']}
        self.api('item.update', [{'itemid': i['itemid'], 'status': 1} for i in items])
        self.api('discoveryrule.update', [{'itemid': d['itemid'], 'status': 1} for d in
            self.api('discoveryrule.get', {'hostids': [host], 'output': ['itemid']})])
        # Seeded history is ONLY a continuity fixture, not an HTTP-agent runtime
        # claim. No credential macro is stored, even in this disposable DB.
        seed_clock = int(time.time()) - 60
        for item in self.items.values():
            command(self.psql, input=(f"INSERT INTO history_uint(itemid,clock,value,ns) VALUES "
                f"({int(item['itemid'])},{seed_clock},200,0);\n").encode())
        self.seed_clock = seed_clock
        after, _ = current.build(raw)
        import_profile(after)
        import_profile(after)
        observed = self.api('item.get', {'hostids': [host], 'output': ['itemid', 'key_', 'type']})
        for item in observed:
            if item['key_'] in self.items:
                assert item['itemid'] == self.items[item['key_']]['itemid'] and item['type'] == '10'
                assert any(int(h['clock']) == seed_clock for h in self.history(item['itemid']))
        self.api('item.update', [{'itemid': i['itemid'], 'status': 0} for i in self.items.values()])
        self.triggers = self.api('trigger.get', {'hostids': [host], 'output': 'extend'})
        self.triggers = [t for t in self.triggers if 'HTTP check failed or stale' in t['description']]
        assert len(self.triggers) == 2
        self.start()
        self.healthy()
        return {'itemIds': {key: i['itemid'] for key, i in self.items.items()},
                'importAndReimport': 'verified', 'historyContinuity': 'seeded history retained; same item IDs'}

    def healthy(self, since=None):
        since = int(time.time()) if since is None else since
        for item in self.items.values():
            wait_for(lambda: (h := self.history(item['itemid'])) and int(h[0]['clock']) >= since
                     and h[0]['value'] == '200', timeout=90)

    def problems(self, expected, timeout=100):
        ids = [t['triggerid'] for t in self.triggers]
        try:
            return wait_for(lambda: (result if len(result := self.api('problem.get', {
                'objectids': ids, 'output': 'extend'})) == expected else False) if expected else
                not self.api('problem.get', {'objectids': ids, 'output': ['eventid']}), timeout=timeout)
        except RuntimeError:
            print('Native timeout diagnostics:', json.dumps({
                'items': self.api('item.get', {'itemids': [i['itemid'] for i in self.items.values()],
                    'output': ['itemid', 'key_', 'state', 'status', 'lastclock', 'lastvalue']}),
                'recentHistory': {k: self.history(i['itemid'])[:3] for k, i in self.items.items()},
                'events': self.events()}), flush=True)
            raise

    def events(self):
        return self.api('event.get', {'source': 0, 'object': 0,
            'objectids': [t['triggerid'] for t in self.triggers], 'output': ['eventid', 'clock', 'value', 'objectid'],
            'sortfield': ['clock', 'eventid'], 'sortorder': 'ASC'})


def qualify(args, work, stack, log):
    for name, expected in PINS.items():
        if hashlib.sha256((args.tools / name).read_bytes()).hexdigest() != expected:
            raise ValueError('Disposable binary checksum mismatch')
    certificates(work)
    launch(stack, log, [str(args.tools / 'etcd'), '--data-dir=' + str(work / 'etcd'),
        '--listen-client-urls=http://127.0.0.1:2379', '--advertise-client-urls=http://127.0.0.1:2379',
        '--listen-peer-urls=http://127.0.0.1:2380', '--initial-advertise-peer-urls=http://127.0.0.1:2380',
        '--initial-cluster=default=http://127.0.0.1:2380'])
    apiserver = launch(stack, log, [str(args.tools / 'kube-apiserver'), '--secure-port=443',
        '--bind-address=127.0.0.1', '--advertise-address=10.253.0.2', '--etcd-servers=http://127.0.0.1:2379',
        '--service-cluster-ip-range=10.252.0.0/24', '--authorization-mode=RBAC', '--anonymous-auth=false',
        '--client-ca-file=' + str(work / 'ca.crt'), '--tls-cert-file=' + str(work / 'api.crt'),
        '--tls-private-key-file=' + str(work / 'api.key'), '--service-account-issuer=https://disposable.invalid',
        '--api-audiences=https://disposable.invalid', '--service-account-key-file=' + str(work / 'sa.key'),
        '--service-account-signing-key-file=' + str(work / 'sa.key'),
        '--service-account-extend-token-expiration=false', '--service-account-max-token-expiration=1h'])
    api = API(work)
    wait_for(api.ready)
    print('Disposable API ready; no production connection.', flush=True)
    api.request('POST', '/api/v1/namespaces', {'apiVersion': 'v1', 'kind': 'Namespace',
        'metadata': {'name': 'zabbix'}})
    api.request('POST', '/api/v1/namespaces/zabbix/serviceaccounts', {'apiVersion': 'v1',
        'kind': 'ServiceAccount', 'metadata': {'name': 'zabbix-api-reader'}, 'automountServiceAccountToken': False})
    import yaml
    for doc in list(yaml.safe_load_all((ROOT / 'infra/zabbix/kubernetes/api-reader.yaml').read_text()))[1:]:
        path = '/apis/rbac.authorization.k8s.io/v1/' + (
            'clusterroles' if doc['kind'] == 'ClusterRole' else 'clusterrolebindings')
        api.request('POST', path, doc)
    api.request('POST', '/api/v1/namespaces/zabbix/configmaps', {'apiVersion': 'v1',
        'kind': 'ConfigMap', 'metadata': {'name': 'kube-root-ca.crt'},
        'data': {'ca.crt': (work / 'ca.crt').read_text()}})
    kubeconfig = {'apiVersion': 'v1', 'kind': 'Config', 'clusters': [{'name': 'fixture', 'cluster': {
        'server': 'https://127.0.0.1:443', 'certificate-authority': str(work / 'ca.crt')}}],
        'users': [{'name': 'fixture', 'user': {'client-certificate': str(work / 'admin.crt'),
                                               'client-key': str(work / 'admin.key')}}],
        'contexts': [{'name': 'fixture', 'context': {'cluster': 'fixture', 'user': 'fixture'}}],
        'current-context': 'fixture'}
    (work / 'kubeconfig').write_text(json.dumps(kubeconfig))
    start_cri(stack, work / 'cri.sock')
    kubelet_config = {'apiVersion': 'kubelet.config.k8s.io/v1beta1', 'kind': 'KubeletConfiguration',
        'address': '127.0.0.1', 'port': 10250, 'readOnlyPort': 0, 'enableServer': False,
        'failSwapOn': False, 'cgroupsPerQOS': False, 'enforceNodeAllocatable': [],
        'cgroupDriver': 'cgroupfs', 'containerRuntimeEndpoint': 'unix://' + str(work / 'cri.sock'),
        'podLogsDir': str(work / 'podlogs'), 'volumePluginDir': str(work / 'volumeplugins'),
        'resolvConf': '', 'featureGates': {'KubeletInUserNamespace': True},
        'volumeStatsAggPeriod': '0s', 'fileCheckFrequency': '1s', 'syncFrequency': '10s'}
    (work / 'kubelet.json').write_text(json.dumps(kubelet_config))
    launch(stack, log, [str(args.tools / 'kubelet'), '--config=' + str(work / 'kubelet.json'),
        '--kubeconfig=' + str(work / 'kubeconfig'), '--root-dir=' + str(work / 'kubelet'),
        '--cert-dir=' + str(work / 'kubelet/pki'),
        '--hostname-override=disposable-node', '--node-ip=10.253.0.2', '--v=0'])
    def node_ready():
        try:
            return api.request('GET', '/api/v1/nodes/disposable-node')
        except Exception:
            return False
    wait_for(node_ready)
    print('Actual kubelet registered; container execution deliberately unavailable.', flush=True)
    server = next(d for d in yaml.safe_load_all((ROOT / 'infra/zabbix/server.yaml').read_text())
                  if d['kind'] == 'Deployment')
    projection = next(v for v in server['spec']['template']['spec']['volumes'] if v['name'] == 'api-credential')
    pod = {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': 'server-fixture'}, 'spec': {
        'nodeName': 'disposable-node', 'serviceAccountName': 'zabbix-api-reader',
        'automountServiceAccountToken': False,
        'securityContext': server['spec']['template']['spec']['securityContext'],
        'containers': [{'name': 'unstarted',
            'image': 'disposable.invalid/unstarted', 'volumeMounts': [{'name': 'api-credential',
                'mountPath': '/var/run/zabbix-api', 'readOnly': True}]}], 'volumes': [projection]}}
    pod = api.request('POST', '/api/v1/namespaces/zabbix/pods', pod)
    token_path = (work / 'kubelet/pods' / pod['metadata']['uid'] /
                  'volumes/kubernetes.io~projected/api-credential/token')
    wait_for(token_path.exists)
    print('Actual kubelet projected Pod-bound credential.', flush=True)
    first = token_path.read_text()
    claims = json.loads(base64.urlsafe_b64decode(first.split('.')[1] + '=='))
    assert claims['exp'] - claims['iat'] == 600
    check = ImageCheck(args.server_root, work)
    # Bind as a container runtime would: the unprivileged image process cannot
    # traverse kubelet's private parent directories, but can read its own mount.
    projection_dir = work / 'live-credential'
    projection_dir.mkdir()
    command(['mount', '--bind', str(token_path.parent), str(projection_dir)])
    check.check(projection_dir, 200)
    check.check(projection_dir, 200, 'readyz')
    native = NativeZabbix(args, work, stack, log, check, projection_dir)
    native_report = native.bootstrap()
    print('Native 8.0.0 import/reimport and existing item IDs/history verified.', flush=True)
    def token(audience=None):
        request = {'apiVersion': 'authentication.k8s.io/v1', 'kind': 'TokenRequest', 'spec': {
            'audiences': [audience or 'https://disposable.invalid'], 'expirationSeconds': 600,
            'boundObjectRef': {'apiVersion': 'v1', 'kind': 'Pod', 'name': pod['metadata']['name'],
                               'uid': pod['metadata']['uid']}}}
        return api.request('POST', '/api/v1/namespaces/zabbix/serviceaccounts/zabbix-api-reader/token', request)['status']['token']
    wrong_audience = check.credential('wrong-audience', token('https://wrong.invalid'), work / 'ca.crt')
    check.check(wrong_audience, 401)
    frozen = check.credential('frozen-first', first, work / 'ca.crt')
    # Ongoing 1m native sampling across kubelet rotation. No macro update or
    # Zabbix reload/restart occurs until after this observation.
    wait_for(lambda: token_path.read_text() != first, timeout=650)
    rotated_at = time.time()
    assert token_path.is_symlink()
    print('Actual kubelet atomic rotation observed.', flush=True)
    check.check(projection_dir, 200)
    wait_for(lambda: time.time() > claims['exp'] + 65, timeout=210)
    check.check(frozen, 401)
    check.check(projection_dir, 200)
    native.healthy()
    assert not native.api('problem.get', {'objectids': [t['triggerid'] for t in native.triggers]})
    native_report['rotationWithoutRestart'] = 'verified; old credential expired, fresh 200 sampling continued'
    native.restart()
    native.healthy()
    native_report['serverProcessRecreation'] = 'verified with the same actual kubelet projection'
    # Failure/recovery with real expired tokens, plus the unchanged 1m/3m
    # recovery contract. Deliberately freeze a credential only in this fixture.
    native.use_credential(frozen)
    problems = native.problems(2)
    native.use_credential(projection_dir)
    recovery_start = int(time.time())
    for item in native.items.values():
        wait_for(lambda: len([h for h in native.history(item['itemid'])
            if int(h['clock']) >= recovery_start and h['value'] == '200']) >= 2, timeout=150)
    assert len(native.api('problem.get', {'objectids': [t['triggerid'] for t in native.triggers]})) == 2
    native.problems(0, timeout=160)
    native_report['expiryProblemRecovery'] = {'result': 'verified; remained open after two resumed polls',
                                            'events': native.events()}
    # Real Pod deletion revokes bound tokens after Kubernetes' deletion leeway.
    revoked = check.credential('revoked', token_path.read_text(), work / 'ca.crt')
    api.request('DELETE', '/api/v1/namespaces/zabbix/pods/server-fixture',
                {'apiVersion': 'v1', 'kind': 'DeleteOptions', 'gracePeriodSeconds': 0})
    deleted_at = time.time()
    wait_for(lambda: time.time() > deleted_at + 65, timeout=70)
    check.check(revoked, 401)
    pod['metadata'] = {'name': 'server-fixture'}
    pod.pop('status', None)
    pod = api.request('POST', '/api/v1/namespaces/zabbix/pods', pod)
    new_projection = (work / 'kubelet/pods' / pod['metadata']['uid'] /
                       'volumes/kubernetes.io~projected/api-credential')
    wait_for(lambda: (new_projection / 'token').exists(), timeout=90)
    recreated = work / 'recreated-credential'
    recreated.mkdir()
    command(['mount', '--bind', str(new_projection), str(recreated)])
    check.check(recreated, 200)
    native.use_credential(recreated)
    native.healthy()
    native_report['podRecreation'] = 'new Pod UID/credential; old token 401, fresh token 200'
    assert not list(check.scratch.iterdir())
    return {'kubeletRotation': 'verified', 'requestedAndActualTTLSeconds': 600,
            'rotationAfterSeconds': round(rotated_at - claims['iat']),
            'oldTokenElapsedExpiry': '401 after actual exp plus issuer leeway',
            'wrongAudience': '401', 'podDeletionRevocation': '401',
            'standardClient': 'existing image GNU Wget 1.25.0; temporary regular config in memory volume',
            'directChecks': check.statuses, 'nativeZabbix': native_report,
            'containerRuntime': 'disposable CRI stub; no containers executed',
            'podExecution': 'Pending; native image clients run with bwrap outside the Pod'}


def qualify_tls(args, work, stack, log):
    certificates(work)
    check = ImageCheck(args.server_root, work)
    credential = check.credential('credential', secrets.token_urlsafe(48), work / 'ca.crt')
    state = {'code': 200, 'requests': 0, 'hold': None, 'enforceAuth': False}
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            state['requests'] += 1
            if state['hold']:
                state['hold'].wait(timeout=2)
            code = state['code']
            if state['enforceAuth'] and self.headers.get('Authorization') != 'Bearer ' + (credential / 'token').read_text():
                code = 401
            self.send_response(code)
            if state['code'] == 302:
                self.send_header('Location', 'https://redirect.invalid/livez')
            # Deliberate secret reflection: the wrapper must never export it.
            self.send_header('X-Fixture-Echo', self.headers.get('Authorization', ''))
            self.send_header('Content-Length', '2')
            self.end_headers()
            self.wfile.write(b'ok')
    class Server(http.server.ThreadingHTTPServer):
        allow_reuse_address = True
        def handle_error(self, *args):
            pass  # TLS negative clients deliberately disconnect during handshake.
    active = [None]
    def stop():
        if active[0]:
            active[0].shutdown()
            active[0].server_close()
            active[0] = None
    stack.callback(stop)
    def start(cert='api'):
        stop()
        server = Server(('127.0.0.1', 443), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(work / (cert + '.crt'), work / (cert + '.key'))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        active[0] = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
    start()
    for status in [200, 204, 302, 307, 401, 403, 418, 500, 503, 599]:
        state['code'] = status
        before = state['requests']
        check.check(credential, status)
        assert state['requests'] == before + 1
    state['code'] = 200
    # Same CA, wrong SAN; independent wrong trust anchor and elapsed cert expiry.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    ca = x509.load_pem_x509_certificate((work / 'ca.crt').read_bytes())
    ca_key = serialization.load_pem_private_key((work / 'ca.key').read_bytes(), password=None)
    for name, dns in [('wrong-san', 'wrong.invalid'), ('expired', 'kubernetes.default.svc')]:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.datetime.now(datetime.timezone.utc)
        after = now + datetime.timedelta(days=2 if name == 'wrong-san' else -1)
        cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, dns)]))
            .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=2)).not_valid_after(after)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
        (work / (name + '.crt')).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (work / (name + '.key')).write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        start(name)
        check.check(credential, None)
    start()
    command(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
        '-keyout', str(work / 'unrelated.key'), '-out', str(work / 'unrelated.crt'),
        '-days', '2', '-subj', '/CN=Unrelated-CA', '-addext', 'keyUsage=critical,keyCertSign,cRLSign'])
    wrong_ca = check.credential('wrong-ca', (credential / 'token').read_text(), work / 'unrelated.crt')
    check.check(wrong_ca, None)
    # Observe the live shell/Wget process tree while its request is blocked.
    state['hold'] = threading.Event()
    before = state['requests']
    process = subprocess.Popen(check.sandbox(credential) + ['--',
        '/usr/lib/zabbix/externalscripts/kube.get.livez'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        wait_for(lambda: state['requests'] > before, timeout=2)
        token_bytes = (credential / 'token').read_bytes()
        pending, visited = [process.pid], []
        while pending:
            pid = pending.pop()
            visited.append(pid)
            proc = Path('/proc') / str(pid)
            for filename in ['cmdline', 'environ']:
                assert token_bytes not in (proc / filename).read_bytes()
            pending.extend(map(int, (proc / 'task' / str(pid) / 'children').read_text().split()))
        requests = list(check.scratch.iterdir())
        assert len(requests) == 1 and requests[0].stat().st_mode & 0o777 == 0o600
        state['hold'].set()
        out, err = process.communicate(timeout=5)
        assert process.returncode == 0 and out == b'HTTP/1.1 200\n' and not err
        assert not list(check.scratch.iterdir())
    finally:
        state['hold'].set()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        state['hold'] = None
    transport_report = {'wrongCA': 'verified rejection', 'wrongSAN': 'verified rejection',
        'expiredCertificate': 'verified rejection', 'redirects': 'verified not followed',
        'reflectedAuthorization': 'only normalized statuses left the helper; raw header not retained',
        'processExposure': {'result': 'credential absent from observed argv/environment',
                            'processesObserved': len(visited)},
        'requestFile': 'tmpfs; mode 0600 while in use; removed on completion',
        'directChecks': check.statuses}
    if args.transport_only:
        return transport_report
    native = NativeZabbix(args, work, stack, log, check, credential)
    native_report = native.bootstrap()
    if args.switch_only:
        state['enforceAuth'] = True
        denied = check.credential('denied', secrets.token_urlsafe(48), work / 'ca.crt')
        check.check(denied, 401)
        native.use_credential(denied)
        native.problems(2)
        return transport_report | {'nativeZabbix': native_report, 'switchEvents': native.events()}
    if args.recreate_only:
        native.restart()
        since = int(time.time())
        native.healthy(since)
        native_report['freshAfterRestart'] = {key: native.history(item['itemid'])[0]
            for key, item in native.items.items()}
        return transport_report | {'nativeZabbix': native_report,
            'scope': 'fresh native polls after server process recreation; controlled TLS endpoint'}
    print('Native TLS/status fixture healthy; beginning unchanged five-minute freshness window.', flush=True)
    last_good = {i['itemid']: native.history(i['itemid'])[0]['clock'] for i in native.items.values()}
    start('wrong-san')
    time.sleep(8)
    # Direct TLS failure must never become a saved zero or success status.
    check.check(credential, None)
    native.problems(2, timeout=390)
    for item in native.items.values():
        assert native.history(item['itemid'])[0]['clock'] == last_good[item['itemid']]
    start()
    recovery_start = int(time.time())
    for item in native.items.values():
        wait_for(lambda: len([h for h in native.history(item['itemid'])
            if int(h['clock']) >= recovery_start and h['value'] == '200']) >= 2, timeout=150)
    assert len(native.api('problem.get', {'objectids': [t['triggerid'] for t in native.triggers]})) == 2
    native.problems(0, timeout=160)
    assert not list(check.scratch.iterdir())
    native_report['tlsFreshnessRecovery'] = {'result': 'verified; no saved values during TLS failure; '
        'remained open after two resumed polls', 'events': native.events()}
    return transport_report | {
        'scope': 'controlled HTTPS responses; authentication statuses simulated in this TLS-only fixture',
        'nativeZabbix': native_report}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tools', type=Path, required=True)
    parser.add_argument('--server-root', type=Path, required=True)
    parser.add_argument('--frontend-root', type=Path, required=True)
    parser.add_argument('--postgres-root', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--tls-only', action='store_true')
    parser.add_argument('--transport-only', action='store_true')
    parser.add_argument('--recreate-only', action='store_true')
    parser.add_argument('--switch-only', action='store_true')
    args = parser.parse_args()
    if not os.environ.get('ZABBIX_FIXTURE_HOST_NETNS'):
        env = os.environ | {'ZABBIX_FIXTURE_HOST_NETNS': os.readlink('/proc/self/ns/net')}
        result = subprocess.run(['unshare', '-Urnm', '--map-auto', '/bin/sh', '-ec',
            'mount --make-rprivate /; mount -t tmpfs tmpfs /var/lib; '
            'mount -t tmpfs tmpfs /var/log; ip link set lo up; '
            'ip addr add 10.253.0.2/32 dev lo; exec "$@"', 'fixture',
            sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
        raise SystemExit(result.returncode)
    # Isolate network BEFORE running; refuse the originating network namespace.
    if os.readlink('/proc/self/ns/net') == os.environ['ZABBIX_FIXTURE_HOST_NETNS']:
        parser.exit(1, 'Requires a disposable network namespace.\n')
    os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(prefix='zabbix-projected-') as directory:
            work = Path(directory)
            work.chmod(0o711)
            try:
                with ExitStack() as stack:
                    with (work / 'process.log').open('w') as log:
                        report = (qualify_tls if args.tls_only else qualify)(args, work, stack, log)
            finally:
                # Kubelet leaves projected tmpfs mounts behind when terminated.
                # Unmount ONLY this run's paths, inside its private mount ns.
                mounts = [line.split()[4] for line in Path('/proc/self/mountinfo').read_text().splitlines()]
                for mount in sorted(mounts, key=len, reverse=True):
                    if mount.startswith(directory + '/'):
                        subprocess.run(['umount', '-l', mount], capture_output=True)
            args.report.write_text(json.dumps(report, indent=2) + '\n')
    except Exception as error:
        frames = ', '.join(f'{f.name}:{f.lineno}' for f in traceback.extract_tb(error.__traceback__)[-3:])
        parser.exit(1, f'Disposable API credential qualification failed at {frames} '
                       f'({type(error).__name__}); response/subprocess details withheld.\n')


if __name__ == '__main__':
    main()
