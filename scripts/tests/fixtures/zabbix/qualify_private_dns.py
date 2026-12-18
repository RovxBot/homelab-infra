#!/usr/bin/env python3
"""Run the exact export and accelerated polling in an isolated native Zabbix 8.0 fixture."""
import argparse
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

from qualify_infrastructure import PINS, ROOT, wait

NAME = 'Homelab Platform - Private DNS'
PREFIX = 'platform.dns.'
WORK = Path('/fixture')
IDS = {key: f'00000000-0000-0000-0000-{i:012d}' for i, key in enumerate('abc', 1)}
RULES = {key: {'createMissing': True, 'updateExisting': True}
         for key in ('template_groups', 'host_groups', 'templates', 'items', 'discoveryRules', 'triggers', 'valueMaps', 'templateDashboards')}
RULES['templateLinkage'] = {'createMissing': True}


def sample(name, value, **labels):
    tags = ','.join(f'{key}={json.dumps(label)}' for key, label in labels.items())
    return f'{name}{{{tags}}} {value}' if tags else f'{name} {value}'


def ksm_samples(cfg):
    ns = {'namespace': 'internal-dns'}
    dep = {**ns, 'deployment': 'internal-dns'}
    sl = {**ns, 'endpointslice': 'internal-dns-fixture'}
    rows = [sample('kube_node_info', 1, node='fixture-node'),
            sample('kube_deployment_spec_replicas', 2, **dep),
            sample('kube_deployment_status_replicas_ready', len(cfg['cohort']), **dep),
            sample('kube_endpointslice_info', 1, **sl, addresstype='IPv4'),
            sample('kube_endpointslice_labels', 1, **sl, label_kubernetes_io_service_name='internal-dns')]
    for name, protocol, number in [('metrics', 'TCP', '9153'), ('dns-udp', 'UDP', '53'), ('dns-tcp', 'TCP', '53')]:
        rows.append(sample('kube_endpointslice_ports', 1, **sl, port_name=name, port_protocol=protocol, port_number=number))
    for replica in cfg['cohort']:
        rs = 'resolver-' + replica
        pod = 'internal-dns-' + replica
        tags = {**ns, 'uid': IDS[replica], 'pod': pod}
        ip = cfg['ips'][replica]
        node = 'fixture-' + replica
        rows.extend([
            sample('kube_replicaset_owner', 1, **ns, replicaset=rs, owner_kind='Deployment',
                   owner_name='internal-dns', owner_is_controller='true'),
            sample('kube_pod_info', 1, **tags, created_by_kind='ReplicaSet', created_by_name=rs,
                   pod_ip=ip, host_ip='10.20.20.1', host_network='false', node=node),
            sample('kube_pod_created', cfg['born'], **tags),
            sample('kube_pod_status_ready', 1, **tags, condition='true'),
        ])
        if cfg.get('missing_endpoint') != replica:
            rows.append(sample('kube_endpointslice_endpoints', 1, **sl, ready='true', serving='true',
                               terminating='false', targetref_kind='Pod', targetref_name=pod,
                               targetref_namespace='internal-dns', endpoint_nodename=node, address=ip))
    if cfg['ksm'] == 'duplicate':
        rows.append(rows[1])
    return rows


def dns_samples(cfg, replica):
    mode = cfg.get(replica, 'normal')
    started = cfg['started'].get(replica, cfg['born'] + 1)
    total = {'a': 8400, 'b': 8261, 'c': 10}[replica]
    rows = [sample('coredns_build_info', 1, version='1.15.0'),
            sample('process_start_time_seconds', started),
            sample('coredns_dns_requests_total', total, proto='udp', type='A'),
            sample('coredns_dns_responses_total', total - 2, rcode='NOERROR'),
            sample('coredns_dns_responses_total', 2, rcode='NXDOMAIN'),
            sample('coredns_forward_healthcheck_broken_total', cfg.get('broken', {}).get(replica, 0)),
            sample('coredns_forward_max_concurrent_rejects_total', 0),
            sample('coredns_panics_total', 0),
            sample('coredns_proxy_request_duration_seconds_count', total - 2, proxy_name='forward',
                   to='10.96.0.10:53', rcode='NOERROR'),
            sample('coredns_proxy_request_duration_seconds_sum', (total - 2) / 1000, proxy_name='forward',
                   to='10.96.0.10:53', rcode='NOERROR')]
    if mode == 'missing':
        rows = [row for row in rows if not row.startswith('coredns_panics_total')]
    elif mode == 'malformed':
        rows[-1] = 'coredns_panics_total invalid'
    elif mode == 'duplicate':
        rows.append(rows[2])
    return rows


def serve(role):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            cfg = json.loads((WORK / 'control.json').read_text())
            mode = cfg[role] if role == 'ksm' else cfg.get(role, 'normal')
            if mode == 'gap':
                self.send_error(503)
                return
            samples = ksm_samples(cfg) if role == 'ksm' else dns_samples(cfg, role)
            payload = ('\n'.join(samples) + '\n').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; version=0.0.4')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(('', 8443 if role == 'ksm' else 9153), Handler)
    if role == 'ksm':
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(WORK / 'tls.crt', WORK / 'tls.key')
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


def assert_until(fn, label, timeout=90):
    try:
        return wait(fn, timeout)
    except RuntimeError as error:
        raise AssertionError(label) from error


def native(ksm, web):
    url = f'http://{web}:8080/api_jsonrpc.php'
    token = None

    def api(method, params):
        headers = {'Content-Type': 'application/json-rpc'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        data = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode()
        with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=30) as response:
            body = json.load(response)
        if 'error' in body:
            raise RuntimeError(f'{method}: {body["error"]}')
        return body['result']

    def ready():
        try:
            return api('apiinfo.version', {}) == '8.0.0'
        except (OSError, RuntimeError):
            return False

    assert_until(ready, 'Zabbix 8.0.0 API readiness')
    token = api('user.login', {'username': 'Admin', 'password': 'zabbix'})
    admin, = api('user.get', {'filter': {'username': 'Admin'}})
    password = secrets.token_urlsafe(40)
    api('user.update', {'userid': admin['userid'], 'current_passwd': 'zabbix', 'passwd': password})
    token = None
    token = api('user.login', {'username': 'Admin', 'password': password})

    def import_data(fmt, source):
        assert api('configuration.import', {'format': fmt, 'source': source, 'rules': RULES})

    def template(name):
        return api('template.get', {'filter': {'host': name}})[0]['templateid']

    import_data('json', (WORK / 'baseline.json').read_text())
    import_data('yaml', (WORK / 'profile.yaml').read_text())
    import_data('yaml', (WORK / 'profile.yaml').read_text())
    base = template('Homelab Kubernetes Cluster state by HTTP')
    candidate = template(NAME)
    prototypes = api('itemprototype.get', {'templateids': [candidate], 'selectPreprocessing': 'extend'})
    assert len(prototypes) == 19, len(prototypes)
    http, = [prototype for prototype in prototypes if prototype['type'] == '19']
    assert http['delay'] == '1m' and http['url'] == 'http://{#IP}:9153/metrics'
    assert [p['type'] for p in http['preprocessing']] == ['21', '23', '21']
    print('Native YAML import, reimport and prototype inspection passed.', flush=True)

    group = api('hostgroup.create', {'name': 'Disposable Private DNS'})['groupids'][0]
    endpoint = f'https://{ksm}:8443/metrics'
    host = api('host.create', {'host': 'cooked-k8s', 'groups': [{'groupid': group}],
                              'templates': [{'templateid': base}],
                              'macros': [{'macro': '{$KUBE.STATE.METRICS.URL}', 'value': endpoint}]})['hostids'][0]

    def items():
        result = api('item.get', {'hostids': [host], 'output': [
            'itemid', 'key_', 'lastclock', 'lastvalue', 'state', 'error', 'status', 'value_type', 'url']})
        return {item['key_']: item for item in result}

    original = {k: item['itemid'] for k, item in items().items()}
    for method in ('discoveryrule', 'trigger'):
        id_key = 'itemid' if method == 'discoveryrule' else 'triggerid'
        records = api(method + '.get', {'hostids': [host], 'output': [id_key]})
        if records:
            api(method + '.update', [{id_key: record[id_key], 'status': 1} for record in records])
    master_id = original['kube.state.metrics']
    api('item.update', [{'itemid': identity, 'status': 1} for identity in original.values() if identity != master_id])
    api('item.update', {'itemid': master_id, 'delay': '5s'})
    seeded = assert_until(lambda: int(items()['kube.state.metrics']['lastclock']), 'TLS KSM baseline')
    (WORK / 'baseline-ready').touch()

    # Accelerate time only in the disposable copy; keep nodata above its native 30s minimum.
    data = json.loads((WORK / 'profile.json').read_text())
    entry = data['zabbix_export']['templates'][0]
    for monitored in entry['items'] + entry['discovery_rules'][0]['item_prototypes']:
        if monitored.get('delay') == '1m':
            monitored['delay'] = '5s'
    for macro in entry['macros']:
        override = {'FRESH': '9', 'STALE': '30s', 'VOTE.AGE': '9s'}.get(macro['macro'].removeprefix('{$PRIVATE.DNS.')[:-1])
        if override:
            macro['value'] = override
    import_data('json', json.dumps(data))
    api('host.update', {'hostid': host, 'templates': [{'templateid': base}, {'templateid': candidate}],
                        'macros': [{'macro': '{$KUBE.STATE.METRICS.URL}', 'value': endpoint},
                                   {'macro': '{$PRIVATE.DNS.KSM.URL}', 'value': endpoint}]})

    def pod(field, replica):
        cfg = json.loads((WORK / 'control.json').read_text())
        return PREFIX + f'pod.{field}[{IDS[replica]},{cfg["ips"][replica]}]'

    def value(key, expected):
        return assert_until(lambda: items().get(key, {}).get('lastvalue') == str(expected), (key, expected))

    def problems():
        return {problem['name']: problem['eventid'] for problem in api(
            'problem.get', {'hostids': [host], 'recent': False, 'output': ['name', 'eventid']})}

    def control(**changes):
        cfg = json.loads((WORK / 'control.json').read_text())
        cfg.update(changes)
        tmp = WORK / 'control.next'
        tmp.write_text(json.dumps(cfg))
        tmp.replace(WORK / 'control.json')

    def expect(text):
        return assert_until(lambda: next((v for k, v in problems().items() if text in k), None), text)

    def recover(event):
        assert_until(lambda: event not in problems().values(), 'Fresh problem recovery')
        problem, = api('event.get', {'eventids': [event], 'output': ['r_eventid']})
        assert int(problem['r_eventid'])

    value(PREFIX + 'coverage', 1)
    value(pod('requests', 'a'), 8400)
    value(pod('requests', 'b'), 8261)
    value(pod('responses.NXDOMAIN', 'a'), 2)
    value(pod('forward_failures', 'a'), -1)
    value(pod('interval', 'a'), 'unknown')
    assert not problems(), problems()
    current = items()
    assert {k: current[k]['itemid'] for k in original} == original
    assert api('history.get', {'history': 4, 'itemids': [master_id], 'time_till': seeded})
    extension = [i for k, i in current.items() if k.startswith(PREFIX) and i['status'] == '0']
    assert len(extension) == 47, len(extension)
    assert current[pod('snapshot', 'a')]['url'] != current[pod('snapshot', 'b')]['url']
    (WORK / 'profile-ready').touch()
    print('Independent resolver metrics, optional absence and retained baseline passed.', flush=True)

    # Fixed-label counter event, not a cumulative threshold or NXDOMAIN alarm.
    control(broken={'a': 1})
    event = expect('All upstreams unhealthy')
    value(pod('broken', 'a'), 1)
    recover(event)
    control(broken={'a': 0}, started={'a': int(time.time())})
    value(pod('broken', 'a'), 0)
    value(PREFIX + 'coverage', 1)
    assert not problems(), problems()

    for mode in ('missing', 'malformed', 'duplicate'):
        control(a=mode)
        assert_until(lambda: items()[pod('snapshot', 'a')]['state'] == '1', mode)
        control(a='normal')
        assert_until(lambda: items()[pod('snapshot', 'a')]['state'] == '0', mode + ' restored')

    control(a='gap')
    coverage = expect('replica or endpoint telemetry incomplete')
    value(PREFIX + 'coverage', 0)
    control(a='normal', started={'a': int(time.time())})
    value(pod('started', 'a'), json.loads((WORK / 'control.json').read_text())['started']['a'])
    assert coverage in problems().values()
    recover(coverage)

    control(missing_endpoint='a')
    coverage = expect('replica or endpoint telemetry incomplete')
    assert_until(lambda: items()[pod('snapshot', 'a')]['status'] == '1', 'Missing endpoint stopped polling')
    control(missing_endpoint=None, cohort=['b', 'c'], c='gap')
    value(PREFIX + 'count', 2)
    assert coverage in problems().values()
    control(c='normal')
    value(pod('requests', 'c'), 10)
    recover(coverage)
    assert items()[pod('requests', 'b')]['itemid'] == current[pod('requests', 'b')]['itemid']

    control(ksm='duplicate')
    assert_until(lambda: items()[PREFIX + 'inventory']['state'] == '1', 'Duplicate KSM state rejected')
    control(ksm='gap')
    source = expect('KSM discovery telemetry stale')
    control(ksm='normal')
    recover(source)
    assert not problems(), problems()
    print(json.dumps({'zabbix': '8.0.0', 'itemPrototypes': len(prototypes),
                      'activeProfileItemsAtTwoReplicas': len(extension),
                      'nativeCases': ['YAML import and reimport', 'two direct endpoints', 'optional absence',
                                      'fixed counter event/recovery', 'process replacement', 'malformed and duplicate samples',
                                      'scrape outage/recovery', 'missing endpoint and UID replacement',
                                      'KSM source stale and fresh recovery'],
                      'unresolvedProblems': problems()}, indent=2), flush=True)


def host():
    sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
    import build_private_dns_profile as profile
    import build_kubernetes_profile as inventory

    def command(*args):
        return subprocess.check_output(args, text=True, timeout=120).strip()

    prefix = 'zdns-' + uuid.uuid4().hex[:8]
    names = []
    with tempfile.TemporaryDirectory(prefix='zabbix-private-dns-') as directory:
        work = Path(directory)
        work.chmod(0o755)
        fixture = '/repo/scripts/tests/fixtures/zabbix/qualify_private_dns.py'
        (work / 'profile.yaml').write_text(profile.serialize(profile.build()))
        (work / 'profile.json').write_text(json.dumps(profile.build()))
        upstream = ROOT / 'scripts/tests/fixtures/zabbix/template_kubernetes_cluster-8.0.0.yaml.gz'
        (work / 'baseline.json').write_text(json.dumps(inventory.build(gzip.decompress(upstream.read_bytes()))[0]))
        ksm = prefix + '-ksm'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=' + ksm, '-addext', 'subjectAltName=DNS:' + ksm,
                        '-keyout', str(work / 'tls.key'), '-out', str(work / 'tls.crt')],
                       check=True, capture_output=True)
        subnet = f'10.245.{int(prefix[-2:], 16)}.0/24'
        command('docker', 'network', 'create', '--internal', '--subnet', subnet, prefix)

        def run(role, *args):
            name = prefix + '-' + role
            names.append(name)
            command('docker', 'run', '-d', '--name', name, '--network', prefix, *args)
            return name

        try:
            db = run('db', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', '-e', 'POSTGRES_USER=zabbix',
                     '-e', 'POSTGRES_DB=zabbix', PINS['db'])
            wait(lambda: subprocess.run(['docker', 'exec', db, 'pg_isready', '-U', 'zabbix'],
                                        capture_output=True).returncode == 0)
            common = ['-e', 'DB_SERVER_HOST=' + db, '-e', 'POSTGRES_USER=zabbix', '-e',
                      'POSTGRES_DB=zabbix', '-e', 'POSTGRES_PASSWORD=disposable-fixture-only']
            server = run('server', *common, '-e', 'ZBX_CACHEUPDATEFREQUENCY=5', '-e', 'ZBX_ENABLEGLOBALSCRIPTS=0',
                         '-v', str(work / 'tls.crt') + ':/var/lib/zabbix/ssl/ssl_ca/fixture.crt:ro', PINS['server'])
            web = run('web', *common, '-e', 'ZBX_SERVER_HOST=' + server, PINS['web'])
            mounts = ['-v', str(ROOT) + ':/repo:ro', '-v', directory + ':/fixture']
            ips = {}
            for role in ('ksm', 'a', 'b', 'c'):
                name = run(role, *mounts, PINS['fixture'], 'python', fixture, '--serve', role)
                if role != 'ksm':
                    ips[role] = command('docker', 'inspect', '-f',
                                        '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', name)
            now = int(time.time())
            (work / 'control.json').write_text(json.dumps({
                'ips': ips, 'cohort': ['a', 'b'], 'ksm': 'normal', 'born': now - 60,
                'started': {},
            }))
            process = subprocess.Popen(['docker', 'exec', ksm, 'python', fixture, '--native', ksm, web])
            collected = set()
            while process.poll() is None:
                for stage in ('baseline', 'profile'):
                    if stage not in collected and (work / (stage + '-ready')).exists():
                        print(stage + ' instantaneous native CPU/memory:', flush=True)
                        print(command('docker', 'stats', '--no-stream', '--format',
                                      '{{.Name}} {{.CPUPerc}} {{.MemUsage}}', server, db), flush=True)
                        collected.add(stage)
                time.sleep(1)
            if process.returncode:
                raise RuntimeError('Native DNS qualification failed')
        finally:
            for name in reversed(names):
                subprocess.run(['docker', 'rm', '-fv', name], capture_output=True, timeout=20)
            subprocess.run(['docker', 'network', 'rm', prefix], capture_output=True, timeout=20)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', choices=('ksm', 'a', 'b', 'c'))
    parser.add_argument('--native', nargs=2, metavar=('KSM', 'WEB'))
    args = parser.parse_args()
    if args.serve:
        serve(args.serve)
    elif args.native:
        native(*args.native)
    else:
        host()
