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

NAME = 'Homelab Security - Kyverno'
PREFIX = 'security.kyverno.'
WORK = Path('/fixture')
IDS = {key: f'00000000-0000-0000-0000-{i:012d}' for i, key in enumerate('abc', 1)}
RULES = {key: {'createMissing': True, 'updateExisting': True}
         for key in ('template_groups', 'host_groups', 'templates', 'items', 'discoveryRules', 'triggers', 'valueMaps', 'templateDashboards')}
RULES['templateLinkage'] = {'createMissing': True}


def sample(name, value, **labels):
    tags = ','.join(f'{key}={json.dumps(label)}' for key, label in labels.items())
    return f'{name}{{{tags}}} {value}' if tags else f'{name} {value}'


def ksm_samples(cfg):
    deployment = {'namespace': 'kyverno', 'deployment': 'kyverno-admission-controller'}
    cron = {'namespace': 'kyverno', 'cronjob': 'kyverno-policy-assurance'}
    rows = [
        sample('kube_node_info', 1, node='fixture-node'),
        sample('kube_deployment_spec_replicas', 2, **deployment),
        sample('kube_deployment_status_replicas_ready', len(cfg['cohort']), **deployment),
    ]
    for name in (*cfg['cohort'], 'other'):
        replica_set = 'admission-old' if name in 'ab' else 'admission-new' if name == 'c' else 'other'
        if name == 'b' and 'a' in cfg['cohort']:
            emit_owner = False
        else:
            emit_owner = True
        if emit_owner:
            rows.append(sample('kube_replicaset_owner', 1, namespace='kyverno', replicaset=replica_set,
                               owner_kind='Deployment', owner_is_controller='true',
                               owner_name=deployment['deployment'] if name != 'other' else 'different-controller'))
        tags = {'namespace': 'kyverno', 'uid': IDS.get(name, IDS['c']), 'pod': 'admission-' + name}
        if name == 'other':
            tags['uid'] = '00000000-0000-0000-0000-000000000099'
        rows.extend([
            sample('kube_pod_info', 1, **tags, created_by_kind='ReplicaSet', created_by_name=replica_set,
                   pod_ip=cfg['ips'].get(name, '10.10.10.9'), host_ip='10.20.20.1', host_network='false'),
            sample('kube_pod_created', cfg['born'], **tags),
            sample('kube_pod_status_ready', 1, **tags, condition='true'),
        ])
    if cfg['cron'] != 'missing':
        rows.extend([
            sample('kube_cronjob_info', 1, **cron, schedule='25 * * * *', timezone='Etc/UTC'),
            sample('kube_cronjob_created', cfg['born'] - 7200, **cron),
            sample('kube_cronjob_spec_suspend', int(cfg['cron'] == 'suspended'), **cron),
            sample('kube_cronjob_status_last_schedule_time', cfg['scheduled'], **cron),
            sample('kube_cronjob_status_last_successful_time', cfg['success'], **cron),
        ])
    if cfg['ksm'] == 'duplicate':
        rows.append(rows[1])
    return rows


def kyverno_samples(cfg, replica):
    mode = cfg.get(replica, 'normal')
    started = cfg['started'].get(replica, cfg['born'] + 1)
    rows = [sample('kyverno_info', 1, version='1.20.0'), sample('process_start_time_seconds', started)]
    total = {'a': 100, 'b': 70, 'c': 10}[replica]
    for allowed, value in [('true', total), ('false', 4 if replica == 'a' else 2)]:
        if mode == 'reset' and allowed == 'true':
            value = 1
        labels = {'request_allowed': allowed, 'request_webhook': 'validate', 'resource_kind': 'Pod',
                  'resource_namespace': 'synthetic', 'resource_request_operation': 'create'}
        if mode == 'changed' and allowed == 'true':
            labels['resource_namespace'] = 'changed'
        rows.append(sample('kyverno_admission_requests_total', value, **labels))
        rows.append(sample('kyverno_admission_review_duration_seconds_count', value, **labels))
        rows.append(sample('kyverno_admission_review_duration_seconds_sum', value / 100, **labels))
    for i in range(880 + int(mode == 'changed') - int(mode == 'removed')):
        outcome = 'error' if mode == 'errors' and i == 0 else 'fail' if i < 4 else 'pass'
        labels = {'result': outcome, 'execution_cause': 'admission_request', 'policy_background_mode': 'false',
                  'policy_name': f'synthetic-{i}', 'policy_namespace': '', 'policy_validation_mode': 'Enforce',
                  'resource_kind': 'Pod', 'resource_namespace': 'synthetic', 'resource_request_operation': 'create'}
        rows.append(sample('kyverno_validating_policy_results_total', 3, **labels))
        rows.append(sample('kyverno_validating_policy_execution_duration_seconds_count', 3, **labels))
        rows.append(sample('kyverno_validating_policy_execution_duration_seconds_sum', 0.003, **labels))
        for le in ('0.001', '0.005', '0.01', '0.05', '0.1', '1', '3', '5', '+Inf'):
            rows.append(sample('kyverno_validating_policy_execution_duration_seconds_bucket', 3, **labels, le=le))
    rows.append(sample('kyverno_breaker_total', 25, circuit_name='admission reports'))
    if replica == 'a':
        rows.append(sample('kyverno_events_dropped_total', 2))
        rows.append(sample('kyverno_breaker_drops_total', 1, circuit_name='admission reports'))
    if mode == 'missing':
        rows = [row for row in rows if not row.startswith('kyverno_admission_requests_total')]
    elif mode == 'malformed':
        rows[-1] = 'kyverno_events_dropped_total invalid'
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
            samples = ksm_samples(cfg) if role == 'ksm' else kyverno_samples(cfg, role)
            payload = ('\n'.join(samples) + '\n').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; version=0.0.4')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(('', 8443 if role == 'ksm' else 8000), Handler)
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
    assert len(prototypes) == 17, len(prototypes)
    http, = [prototype for prototype in prototypes if prototype['type'] == '19']
    assert http['delay'] == '1m' and http['url'] == 'http://{#IP}:8000/metrics'
    assert [p['type'] for p in http['preprocessing']] == ['21', '23', '21']
    print('Native YAML import, reimport and prototype inspection passed.', flush=True)

    group = api('hostgroup.create', {'name': 'Disposable Kyverno'})['groupids'][0]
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
        override = {'FRESH': '9', 'STALE': '30s', 'VOTE.AGE': '9s'}.get(macro['macro'].split('.', 1)[1][:-1])
        if override:
            macro['value'] = override
    import_data('json', json.dumps(data))
    api('host.update', {'hostid': host, 'templates': [{'templateid': base}, {'templateid': candidate}],
                        'macros': [{'macro': '{$KUBE.STATE.METRICS.URL}', 'value': endpoint},
                                   {'macro': '{$KYVERNO.KSM.URL}', 'value': endpoint}]})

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
    value(PREFIX + 'assurance.ok', 1)
    value(pod('denied', 'a'), 4)
    value(pod('denied', 'b'), 2)
    value(pod('events_dropped', 'a'), 2)
    value(pod('events_dropped', 'b'), -1)
    value(pod('report_checks', 'b'), 25)
    value(pod('report_drops', 'b'), -1)
    value(pod('report_drops', 'a'), 1)
    value(pod('outcomes.fail', 'a'), 12)
    value(pod('outcomes.error', 'a'), 0)
    assert not problems(), problems()
    current = items()
    assert {k: current[k]['itemid'] for k in original} == original
    assert api('history.get', {'history': 4, 'itemids': [master_id], 'time_till': seeded})
    extension = [i for k, i in current.items() if k.startswith(PREFIX) and i['status'] == '0']
    assert len(extension) == 45, len(extension)
    assert all(len(i['lastvalue']) < 2048 for i in extension)
    assert current[pod('snapshot', 'a')]['url'] != current[pod('snapshot', 'b')]['url']
    (WORK / 'profile-ready').touch()
    print('Two independent 880-series replicas, optional absence and baseline identities passed.', flush=True)

    for mode, field, expected in [('errors', 'outcomes.error', 3), ('reset', 'requests', 5),
                                  ('changed', 'outcomes.pass', 2631), ('removed', 'outcomes.pass', 2625)]:
        control(a=mode)
        value(pod(field, 'a'), expected)
        value(pod('interval', 'a'), 'unknown')
        assert not problems(), problems()
    for mode in ('missing', 'malformed', 'duplicate'):
        control(a=mode)
        bad = assert_until(lambda: (row if (row := items()[pod('snapshot', 'a')])['state'] == '1' else None), mode)
        if mode == 'malformed':
            assert bad['error'] == 'Malformed Prometheus sample', bad['error']
        control(a='normal')
        assert_until(lambda: items()[pod('snapshot', 'a')]['state'] == '0', mode + ' restored')

    control(a='gap')
    coverage = expect('replica telemetry incomplete')
    value(PREFIX + 'coverage', 0)
    assert coverage in problems().values()
    control(a='normal', started={'a': int(time.time())})
    value(pod('started', 'a'), json.loads((WORK / 'control.json').read_text())['started']['a'])
    assert coverage in problems().values()
    recover(coverage)

    print('Reset, series churn, malformed and missing metrics, gap and restart cases passed.', flush=True)
    control(cohort=['a', 'b', 'c'], c='gap')
    value(PREFIX + 'count', 3)
    coverage = expect('replica telemetry incomplete')
    control(cohort=['b', 'c'])
    assert_until(lambda: items()[pod('snapshot', 'a')]['status'] == '1', 'Old UID stopped polling')
    assert coverage in problems().values()
    control(c='normal')
    value(pod('denied', 'c'), 2)
    value(pod('interval', 'c'), 'unknown')
    assert coverage in problems().values()
    recover(coverage)
    assert items()[pod('requests', 'b')]['itemid'] == current[pod('requests', 'b')]['itemid']

    print('Rollout coverage persisted across an unreachable surge Pod and UID replacement.', flush=True)
    control(cron='suspended')
    assurance = expect('policy assurance missing')
    control(ksm='duplicate')
    assert_until(lambda: items()[PREFIX + 'inventory']['state'] == '1', 'Duplicate KSM gauge fails')
    control(ksm='gap', cron='normal', scheduled=int(time.time()) - 600, success=int(time.time()) - 3600)
    source = expect('KSM discovery')
    assert assurance in problems().values()
    assert not any('replica telemetry incomplete' in name for name in problems())
    control(ksm='normal')
    recover(source)
    value(PREFIX + 'assurance.ok', 0)
    assert assurance in problems().values()
    # Grace keeps a new run from opening a fresh problem, but an earlier
    # success must not recover the already-open event.
    control(scheduled=int(time.time()) - 30)
    value(PREFIX + 'assurance.ok', 1)
    time.sleep(16)
    assert assurance in problems().values()
    control(success=int(time.time()) - 1)
    value(PREFIX + 'assurance.success', json.loads((WORK / 'control.json').read_text())['success'])
    recover(assurance)
    assert not problems(), problems()
    report = {'zabbix': '8.0.0', 'itemPrototypes': len(prototypes), 'activeProfileItemsAtTwoReplicas': len(extension),
              'policySeriesPerReplica': 880, 'retainedBaselineItems': len(original),
              'nativeCases': ['YAML import and reimport', 'two independent replica URLs', 'rolling replacement',
                              'denial and evaluation error separation', 'counter reset', 'new and removed series',
                              'optional absence', 'invalid samples', 'scrape gap and process restart',
                              'source stale', 'assurance suspension and overdue schedule', 'fresh recovery'],
              'unresolvedProblems': problems()}
    print(json.dumps(report, indent=2), flush=True)


def host():
    sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
    import build_kyverno_profile as profile
    import build_kubernetes_profile as inventory

    def command(*args):
        return subprocess.check_output(args, text=True, timeout=120).strip()

    prefix = 'zky-' + uuid.uuid4().hex[:8]
    names = []
    with tempfile.TemporaryDirectory(prefix='zabbix-kyverno-') as directory:
        work = Path(directory)
        work.chmod(0o755)
        fixture = '/repo/scripts/tests/fixtures/zabbix/qualify_kyverno.py'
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
                'ips': ips, 'cohort': ['a', 'b'], 'ksm': 'normal', 'cron': 'normal', 'born': now - 60,
                'scheduled': now - 20, 'success': now - 10, 'started': {},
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
                raise RuntimeError('Native Kyverno qualification failed')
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
