#!/usr/bin/env python3
"""Disposable native 8.0.0 usage qualification, loopback/private network only.

Reuses checksum-verified extracted image rootfs and the credential fixture's
namespace/process cleanup. HTTPS Metrics/inventory responses are synthetic;
this is not a Metrics Server/Talos canary. No production credentials are read.
"""
import argparse
from contextlib import ExitStack
import copy
import gzip
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import resource
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time

import qualify_api_auth as native
import usage_cases

ROOT = native.ROOT
sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
import build_usage_template as usage
import build_kubernetes_profile as inventory


def server_request(session, item):
    data = json.dumps({'request': 'item.test', 'sid': session,
                      'data': {'item': item, 'options': {'single': False, 'state': 0}}}).encode()
    with socket.create_connection(('127.0.0.1', 10051), timeout=10) as sock:
        sock.sendall(b'ZBXD\1' + struct.pack('<Q', len(data)) + data)
        def receive(n):
            result = b''
            while len(result) < n:
                part = sock.recv(n - len(result))
                if not part:
                    raise RuntimeError('Native protocol ended early')
                result += part
            return result
        header = receive(13)
        assert header[:5] == b'ZBXD\1'
        return json.loads(receive(struct.unpack('<Q', header[5:])[0]))


def run(args, work, stack, log):
    native.certificates(work)
    check = native.ImageCheck(args.server_root, work)
    native.command(['mount', '-o', 'remount,size=16m', str(check.scratch)])
    shutil.copyfile(Path(__file__).with_name('usage-snapshot.sh'), check.scripts / 'kube.metrics.snapshot')
    (check.scripts / 'kube.metrics.snapshot').chmod(0o555)
    credential = check.credential('credential', secrets.token_urlsafe(48), work / 'ca.crt')
    state = {'mode': 'healthy', 'requests': 0, 'snapshot': None}
    paths = {'/api/v1/nodes?limit=500': 'nodes', '/api/v1/pods?limit=500': 'pods',
             '/apis/apps/v1/replicasets?limit=500': 'replicasets', '/apis/batch/v1/jobs?limit=500': 'jobs',
             '/apis/metrics.k8s.io/v1beta1/nodes': 'nodeMetrics',
             '/apis/metrics.k8s.io/v1beta1/pods': 'podMetrics'}
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            state['requests'] += 1
            code = 200 if self.headers.get('Authorization') == 'Bearer ' + (credential / 'token').read_text() else 401
            if state['mode'] == 'http-error':
                code = 503
            if state['mode'] == 'redirect':
                code = 302
            if self.path == '/api/v1/nodes?limit=500':
                state['snapshot'] = usage_cases.scaled_snapshot() if state['mode'] == 'scaled' else usage_cases.snapshot()
                if state['mode'] == 'missing':
                    state['snapshot']['podMetrics']['items'][0]['containers'].pop()
                elif state['mode'] == 'terminal':
                    state['snapshot']['pods']['items'][0]['status']['phase'] = 'Succeeded'
                elif state['mode'] == 'replacement':
                    state['snapshot']['pods']['items'][0]['metadata']['uid'] = 'replacement-uid'
            body = (json.dumps(state['snapshot'][paths[self.path]]).encode()
                    if self.path in paths else b'ok')
            self.send_response(code)
            if code == 302:
                self.send_header('Location', 'https://redirect.invalid/')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(work / 'api.crt', work / 'api.key')
    server.socket = context.wrap_socket(server.socket, server_side=True)
    stack.callback(server.server_close)
    stack.callback(server.shutdown)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    z = native.NativeZabbix(args, work, stack, log, check, credential)
    def sql(query):
        return native.command(z.psql, input=query.encode()).decode().strip()
    def sizes():
        return json.loads(sql("SELECT json_build_object('databaseBytes',pg_database_size(current_database()),"
            "'numericHistoryBytes',pg_total_relation_size('history')+pg_total_relation_size('history_uint'),"
            "'numericRows',(SELECT count(*) FROM history)+(SELECT count(*) FROM history_uint));"))
    rules = {k: {'createMissing': True, 'updateExisting': True} for k in
             ['template_groups', 'host_groups', 'templates', 'items', 'discoveryRules', 'triggers', 'valueMaps', 'templateDashboards']}
    rules['templateLinkage'] = {'createMissing': True}
    def import_data(data):
        assert z.api('configuration.import', {'format': 'yaml', 'rules': rules, 'source': usage.serialize(data)})
    raw = gzip.decompress((ROOT / 'scripts/tests/fixtures/zabbix/template_kubernetes_cluster-8.0.0.yaml.gz').read_bytes())
    baseline, _ = inventory.build(raw)
    import_data(baseline)
    old_template = z.api('template.get', {'filter': {'host': inventory.NAMES['Kubernetes Cluster by HTTP']}})[0]['templateid']
    group = z.api('hostgroup.create', {'name': 'Disposable usage qualification'})['groupids'][0]
    host = z.api('host.create', {'host': 'Disposable usage qualification', 'groups': [{'groupid': group}],
                               'templates': [{'templateid': old_template}]})['hostids'][0]
    old_items = z.api('item.get', {'hostids': [host], 'output': ['itemid', 'key_']})
    for item in old_items:
        z.api('item.update', {'itemid': item['itemid'], 'status': 1})
    for rule in z.api('discoveryrule.get', {'hostids': [host], 'output': ['itemid']}):
        z.api('discoveryrule.update', {'itemid': rule['itemid'], 'status': 1})
    old_item = next(i for i in old_items if i['key_'] == 'kube.node.count')
    seed = int(time.time()) - 60
    native.command(z.psql, input=f"INSERT INTO history_uint(itemid,clock,value,ns) VALUES ({int(old_item['itemid'])},{seed},8,0);".encode())
    node_hosts = z.api('host.create', [{'host': 'cooked-k8s Node metal' + str(i) + '-uid',
                                     'groups': [{'groupid': group}]} for i in range(8)])['hostids']
    import_data(usage.build())
    template = z.api('template.get', {'filter': {'host': usage.NAME}})[0]['templateid']
    z.api('host.update', {'hostid': host, 'templates': [{'templateid': old_template}, {'templateid': template}]})
    import_data(usage.build())
    assert {i['key_']: i['itemid'] for i in old_items} == {i['key_']: i['itemid'] for i in
        z.api('item.get', {'hostids': [host], 'output': ['itemid', 'key_']}) if i['key_'] in {i['key_'] for i in old_items}}
    assert z.api('history.get', {'history': 3, 'itemids': [old_item['itemid']], 'time_from': seed})[0]['value'] == '8'
    assert len(z.api('host.get', {'hostids': node_hosts})) == 8
    # Accelerate only this disposable run; exported candidate remains 1m.
    master_id = z.api('item.get', {'hostids': [host], 'filter': {'key_': 'kube.metrics.snapshot'}})[0]['itemid']
    z.api('item.update', {'itemid': master_id, 'delay': '5s'})
    baseline_size, collection_start = sizes(), time.monotonic()
    z.start()
    def listening():
        with socket.socket() as probe:
            return probe.connect_ex(('127.0.0.1', 10051)) == 0
    native.wait_for(listening)
    script = Path(__file__).with_name('normalise_usage.js').read_text()
    cases = []
    preprocess_start = time.monotonic()
    for label, data, expected in usage_cases.cases():
        result = server_request(z.session, {'value': json.dumps(data), 'value_type': 4,
            'steps': [{'type': 21, 'params': script, 'error_handler': 0, 'error_handler_params': ''}]})
        assert result['response'] == 'success', list(result)
        processed = result['data']['preprocessing']
        if expected is None:
            assert 'error' in processed or 'error' in processed.get('steps', [{}])[-1], label
        else:
            usage_cases.verify(json.loads(processed['result']), expected)
        cases.append(label)
    print('Native Duktape semantic cases passed.', flush=True)
    preprocess_seconds = time.monotonic() - preprocess_start
    def items():
        return {i['key_']: i for i in z.api('item.get', {'hostids': [host],
            'output': ['itemid', 'key_', 'lastclock', 'lastvalue', 'status', 'state', 'error']})}
    def await_poll(since):
        native.wait_for(lambda: int(items()['kube.usage.observed']['lastclock']) > since, timeout=100)
        return items()
    current = await_poll(0)
    native.wait_for(lambda: 'kube.usage.container.cpu["web-a-uid/app"]' in items(), timeout=100)
    current = await_poll(int(current['kube.usage.observed']['lastclock']))
    assert float(current['kube.usage.cluster.cpu["nodes"]']['lastvalue']) == 10
    assert abs(float(current['kube.usage.workload.cpu["test/Deployment/web"]']['lastvalue']) - 0.6) < 1e-9
    tracked = current['kube.usage.pod.cpu["web-a-uid"]']
    before = int(current['kube.usage.observed']['lastclock'])
    state['mode'] = 'missing'
    current = await_poll(before)
    assert current['kube.usage.missing_containers']['lastvalue'] == '1'
    assert current['kube.usage.pod.complete["web-a-uid"]']['lastvalue'] == '0'
    assert current['kube.usage.pod.cpu["web-a-uid"]']['lastclock'] == tracked['lastclock']
    print('Native missing telemetry discarded; coverage incomplete.', flush=True)
    state['mode'] = 'terminal'
    current = await_poll(int(current['kube.usage.observed']['lastclock']))
    native.wait_for(lambda: items()['kube.usage.pod.cpu["web-a-uid"]']['status'] == '1', timeout=90)
    logical = current['kube.usage.workload.cpu["test/Deployment/web"]']['itemid']
    state['mode'] = 'replacement'
    current = await_poll(int(current['kube.usage.observed']['lastclock']))
    native.wait_for(lambda: 'kube.usage.pod.cpu["replacement-uid"]' in items(), timeout=90)
    assert items()['kube.usage.workload.cpu["test/Deployment/web"]']['itemid'] == logical
    assert items()['kube.usage.pod.cpu["web-a-uid"]']['itemid'] == tracked['itemid']
    print('Native discovery lifecycle and logical workload identity passed.', flush=True)
    state['mode'] = 'scaled'
    current = await_poll(int(current['kube.usage.observed']['lastclock']))
    current = await_poll(int(current['kube.usage.observed']['lastclock']))
    native.wait_for(lambda: len([i for k, i in items().items() if k.startswith('kube.usage.') and i['status'] == '0']) == 3365,
                    timeout=60)
    print('Native scaled cohort: 3365 numeric items active.', flush=True)
    # Measure the real six-request image client separately from native server CPU.
    state['mode'] = 'scaled'
    start, before_usage = time.monotonic(), resource.getrusage(resource.RUSAGE_CHILDREN)
    timer = ('import resource,subprocess,sys; '
             'r=subprocess.run(sys.argv[2:],capture_output=True,timeout=30); '
             'open(sys.argv[1],"w").write(str(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)); '
             'sys.stdout.buffer.write(r.stdout); sys.exit(r.returncode)')
    response = native.command([sys.executable, '-c', timer, str(work / 'client-rss')] +
        check.sandbox(credential) + ['--', '/usr/lib/zabbix/externalscripts/kube.metrics.snapshot'])
    after_usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    client = {'wallSeconds': round(time.monotonic() - start, 4),
              'cpuSeconds': round(after_usage.ru_utime + after_usage.ru_stime - before_usage.ru_utime - before_usage.ru_stime, 4),
              'responseBytes': len(response), 'requestsPerPoll': 6,
              'maximumProcessRSSKiB': int((work / 'client-rss').read_text()),
              'cpuScope': 'includes disposable bwrap/Python measurement launch overhead',
              'rssScope': 'maximum individual child, not aggregate process-tree peak or production'}
    json.loads(response)
    assert not list(check.scratch.iterdir())
    for mode in ('http-error', 'redirect'):
        state['mode'] = mode
        r = subprocess.run(check.sandbox(credential) + ['--', '/usr/lib/zabbix/externalscripts/kube.metrics.snapshot'],
                           capture_output=True, timeout=30)
        assert r.returncode != 0 and r.stdout.strip() == b'Kubernetes usage snapshot unavailable'
        assert not list(check.scratch.iterdir())
    state['mode'] = 'scaled'
    collected_size, collection_seconds = sizes(), time.monotonic() - collection_start
    # Native row/index storage, repeated in a disposable table for enough rows
    # to amortise page allocation. It is an estimate, not production growth.
    storage = {}
    for table in ('history', 'history_uint'):
        sql(f'CREATE TABLE probe_{table} (LIKE {table} INCLUDING ALL); '
            f'INSERT INTO probe_{table} (itemid,clock,ns,value) SELECT itemid,g,ns,value FROM '
            f'(SELECT DISTINCT ON (itemid) itemid,ns,value FROM {table} ORDER BY itemid,clock DESC) p '
            'CROSS JOIN generate_series(1,1000) g LIMIT 100000;')
        storage[table] = json.loads(sql(f"SELECT json_build_object('rows',count(*),'tableAndIndexBytes',"
            f"pg_total_relation_size('probe_{table}'),'meanRowBytes',avg(pg_column_size(p))) FROM probe_{table} p;"))
    live = items()
    active = [i for i in live.values() if i['status'] == '0' and i['key_'].startswith('kube.usage.')]
    rows = int(sql('SELECT (SELECT count(*) FROM history)+(SELECT count(*) FROM history_uint);'))
    result = {'scope': 'Synthetic API responses; native Zabbix 8.0.0/PostgreSQL 17.12 runtime; private loopback network',
        'nativeCases': cases, 'nativePreprocessingBatchWallSeconds': round(preprocess_seconds, 4),
        'timing': 'Only disposable master delay accelerated to 5s; no elapsed 5m/three-poll availability or retention claim',
        'identity': {'existingItemsRetained': len(old_items), 'nodeHostsRetained': 8,
            'seededHistoryRetained': True, 'usageReimport': True, 'logicalWorkloadItemRetained': True},
        'lifecycle': {'terminalPodDisabled': True, 'replacementUIDDiscovered': True,
            'oldPodHistoryRetained': True, 'elapsedDeletionRetention': 'not run'},
        'failure': {'missingUsageDiscarded': True, 'coverageZeroSaved': True,
            'httpErrorAndRedirectRejected': True, 'scratchRemoved': True},
        'client': client, 'cardinality': {'fixtureActiveNumericItems': len(active), 'fixtureNominalVPS': len(active)/60,
            'observedNativeNumericRows': rows,
            'scaledSyntheticCohort': {'nodes': 8, 'pods': 172, 'containers': 201, 'namespaces': 26, 'workloads': 101}},
        'storageProbe': storage,
        'nativeCollection': {'elapsedSeconds': round(collection_seconds, 2),
            'before': baseline_size, 'after': collected_size,
            'caveats': '5s disposable cadence; database includes native configuration/events; history growth includes index/page allocation'},
        'databaseBytes': int(sql('SELECT pg_database_size(current_database());'))}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('server', 'frontend', 'postgres'):
        parser.add_argument('--' + name + '-root', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not os.environ.get('ZABBIX_USAGE_ORIGIN_NETNS'):
        env = os.environ | {'ZABBIX_USAGE_ORIGIN_NETNS': os.readlink('/proc/self/ns/net')}
        result = subprocess.run(['unshare', '-Urnm', '--map-auto', '/bin/sh', '-ec',
            'mount --make-rprivate /; ip link set lo up; exec "$@"', 'fixture',
            sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
        raise SystemExit(result.returncode)
    assert os.readlink('/proc/self/ns/net') != os.environ['ZABBIX_USAGE_ORIGIN_NETNS']
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='zabbix-usage-') as directory:
        work = Path(directory)
        work.chmod(0o711)
        with ExitStack() as stack, (work / 'process.log').open('w') as log:
            stack.callback(lambda: subprocess.run(['umount', '-l', str(work / 'request')], capture_output=True))
            result = run(args, work, stack, log)
        args.report.write_text(json.dumps(result, indent=2) + '\n')
    print('Disposable native usage qualification passed; temporary data removed.')


if __name__ == '__main__':
    main()
