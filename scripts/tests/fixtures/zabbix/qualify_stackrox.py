#!/usr/bin/env python3
"""Exercise native Zabbix 8.0 HTTP, preprocessing, history and events with synthetic Central."""
import copy
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
import uuid

FIXTURE = Path('/fixture')
HOSTNAME = 'stackrox.internal.cooked.beer'
TEST_URL = 'https://' + HOSTNAME + ':8443'
DEFINITIONS = '/v1/integrationhealth/vulndefinitions?component=SCANNER_V4'
SCANNER = '/v1/integrationhealth/imageintegrations'


def serve():
    token = (FIXTURE / 'token').read_text()
    report_token = (FIXTURE / 'report-token').read_text()

    class Central(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            now = datetime.now(timezone.utc)
            controls = json.loads((FIXTURE / 'controls.json').read_text())
            age = controls.get('definitions_age', 0)
            status = controls.get('scanner', 'UNINITIALIZED')
            assessment_age = controls.get('assessment_age', 0)
            assessment_time = controls.get('assessment_time') or (
                now - timedelta(seconds=assessment_age)).isoformat().replace('+00:00', 'Z')
            rows = [{'name': 'Test registry', 'type': 'IMAGE_INTEGRATION', 'status': 'UNHEALTHY',
                     'id': 'discard-registry-id', 'errorMessage': 'discard-registry-detail'}]
            if status is not None:
                rows.append({'name': 'Scanner V4', 'type': 'IMAGE_INTEGRATION', 'status': status,
                             'lastTimestamp': assessment_time, 'errorMessage': 'discard-scanner-detail'})
            payloads = {
                '/v1/ping': {'status': 'ok'},
                '/v1/metadata': {'version': '5.0.1', 'releaseBuild': True, 'detail': 'discard-build-detail',
                                 'licenseStatus': controls.get('license', 'VALID')},
                '/v1/database/status': {'databaseAvailable': controls.get('database', True)},
                DEFINITIONS: {'lastUpdatedTimestamp': (now - timedelta(seconds=age)).isoformat()
                              .replace('+00:00', 'Z')},
                SCANNER: {'integrationHealth': rows},
            }
            if self.path not in payloads:
                code, body = 404, '{}'
            elif self.path != '/v1/ping' and self.headers.get('Authorization') != 'Bearer ' + token:
                code, body = 401, '{}'
            else:
                code, body = controls.get('responses', {}).get(self.path, (200, json.dumps(payloads[self.path])))
            self.respond(code, body)

        def do_POST(self):
            size = int(self.headers.get('Content-Length', 0))
            if self.path != '/api/graphql' or not 0 < size <= 4096:
                self.respond(404, '{}')
                return
            query = json.loads(self.rfile.read(size))['query']
            response = json.loads((FIXTURE / 'controls.json').read_text())['reporting']
            source = ('sensor' if 'clusters(query:' in query else
                      'vulnerability' if 'imageCVECount(' in query else 'violation')
            code, data = response[source]
            if self.headers.get('Authorization') != 'Bearer ' + report_token:
                code = 403
            self.respond(code, json.dumps(data))

        def respond(self, code, body):
            body = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('0.0.0.0', 8443), Central)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(FIXTURE / 'tls.crt', FIXTURE / 'tls.key')
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


def docker(*args, data=None):
    result = subprocess.run(['docker', *args], input=data, text=True, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f'Disposable Docker {args[0]} failed: {result.stderr.strip()}')
    return result.stdout


def qualify(work, web, profile, wait, *, security_operations=False):
    changed_at = 0

    def control(**state):
        nonlocal changed_at
        changed_at = int(time.time())
        pending = work / 'controls.next'
        pending.write_text(json.dumps(state))
        pending.replace(work / 'controls.json')

    session = None

    def api(method, params):
        args = ['exec', '-i', web, 'curl', '-qfsS', '--max-time', '20',
                '-H', 'Content-Type: application/json-rpc', '--data-binary', '@-']
        if session:
            args.extend(['-H', 'Authorization: Bearer ' + session])
        args.append('http://127.0.0.1:8080/api_jsonrpc.php')
        message = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}
        response = json.loads(docker(*args, data=json.dumps(message)))
        if 'error' in response:
            # Import diagnostics can be shown. Secret values are sent only via usermacro.create.
            error = response['error'] if method == 'configuration.import' else response['error']['message']
            raise RuntimeError(f'{method}: {error}')
        return response['result']

    def ready():
        try:
            return api('apiinfo.version', {}) == '8.0.0'
        except (RuntimeError, ValueError):
            return False

    wait(ready)
    session = api('user.login', {'username': 'Admin', 'password': 'zabbix'})
    rules = {k: {'createMissing': True, 'updateExisting': True}
             for k in ('templates', 'items', 'triggers', 'valueMaps')}
    rules['template_groups'] = {'createMissing': True, 'updateExisting': False}

    def import_profile(export):
        assert api('configuration.import', {
            'format': 'yaml', 'source': profile.serialize(export), 'rules': rules,
        })

    def template(name):
        return api('template.get', {'filter': {'host': [name]}, 'output': ['templateid']})[0]['templateid']

    exact = profile.build()
    print('Exact export SHA-256 ' + hashlib.sha256(profile.serialize(exact).encode()).hexdigest(), flush=True)
    baseline = copy.deepcopy(exact)
    del baseline['zabbix_export']['triggers']
    baseline_uuid = profile.uid('stackrox-fixture-existing-group')
    baseline['zabbix_export']['template_groups'][0]['uuid'] = baseline_uuid
    baseline['zabbix_export']['templates'] = [{
        'uuid': profile.uid('stackrox-fixture-baseline'), 'template': 'Existing cluster template',
        'name': 'Existing cluster template', 'groups': [{'name': profile.GROUP}],
        'items': [{'uuid': profile.uid('stackrox-fixture-seed'), 'name': 'Existing workload value',
                   'key': 'fixture.workload', 'type': 'CALCULATED', 'params': '42',
                   'value_type': 'UNSIGNED', 'delay': '5s', 'history': '7d'}],
    }]
    import_profile(baseline)
    existing = template('Existing cluster template')
    group = api('hostgroup.create', {'name': 'Disposable StackRox fixture'})['groupids'][0]
    host = api('host.create', {'host': 'cooked-k8s', 'groups': [{'groupid': group}],
                               'templates': [{'templateid': existing}]})['hostids'][0]

    def item(key):
        return api('item.get', {'hostids': host, 'filter': {'key_': [key]},
                                'output': ['itemid', 'type', 'lastvalue', 'lastclock']})[0]

    def template_group():
        result, = api('templategroup.get', {'filter': {'name': [profile.GROUP]},
                                           'output': ['groupid', 'name', 'uuid']})
        return result

    shared = template_group()
    assert shared['uuid'] == baseline_uuid
    assert shared['uuid'] != exact['zabbix_export']['template_groups'][0]['uuid']
    seed = wait(lambda: (value := item('fixture.workload'))['lastvalue'] == '42' and value)
    def assert_baseline():
        assert template_group() == shared
        assert template('Existing cluster template') == existing
        assert item('fixture.workload')['itemid'] == seed['itemid']
        assert api('history.get', {'history': 3, 'itemids': [seed['itemid']],
                                   'time_till': int(seed['lastclock'])})

    import_profile(exact)
    assert_baseline()
    added = template(profile.TEMPLATE)
    api('usermacro.create', {'hostid': host, 'macro': profile.TOKEN, 'type': 1,
                             'value': (work / 'token').read_text()})
    api('usermacro.create', {'hostid': host, 'macro': profile.URL, 'value': TEST_URL})
    api('host.update', {'hostid': host, 'templates': [{'templateid': existing}, {'templateid': added}]})
    import_profile(exact)
    linked = api('host.get', {'hostids': [host], 'selectParentTemplates': ['templateid']})[0]
    assert {t['templateid'] for t in linked['parentTemplates']} == {existing, added}
    assert template(profile.TEMPLATE) == added
    assert_baseline()

    if security_operations:
        qualify_reporting(work, profile, wait, api, control, import_profile, item, exact, host, group)
        return

    fast = copy.deepcopy(exact)
    for check in fast['zabbix_export']['templates'][0]['items']:
        if check['type'] == 'HTTP_AGENT':
            check['delay'] = '5s'
    timings = {',5m': ',35s', ',7m': ',38s', ',12m': ',65s', ',15m': ',80s',
               'now-15m': 'now-80s', ',' + profile.FRESH: ',30s', '>=300': '>=25', '>=600': '>=50'}
    for trigger in fast['zabbix_export']['triggers']:
        for field in ('expression', 'recovery_expression'):
            expression = trigger[field]
            for before, after in timings.items():
                expression = expression.replace(before, after)
            trigger[field] = expression
    import_profile(fast)

    def values(**expected):
        for source, wanted in expected.items():
            def seen():
                sample = item(profile.key(source))
                return int(sample['lastclock']) > changed_at and sample['lastvalue'] == str(wanted)

            try:
                wait(seen, timeout=45)
            except RuntimeError as error:
                raise RuntimeError(f'Disposable item {source} did not reach expected value {wanted}') from error

    def problems():
        return {p['name'].removeprefix('StackRox: ') for p in
                api('problem.get', {'hostids': [host], 'recent': False, 'output': ['name']})}

    def alarm(*names):
        try:
            wait(lambda: set(names) <= problems(), timeout=125)
        except RuntimeError as error:
            raise RuntimeError(f'Expected open problems {names}, observed {sorted(problems())}') from error

    def retained(*names):
        assert set(names) <= problems(), (names, problems())

    def cleared(*names):
        wait(lambda: not (set(names) & problems()), timeout=60)

    uninitialized = 'Scanner V4 assessment uninitialized'
    scanner_bad = 'Scanner V4 integration unhealthy'
    database_bad = 'Central database unavailable'
    ping_bad = 'Central unavailable'
    defs_warning = 'Scanner V4 definitions at least 24h old'
    defs_high = 'Scanner V4 definitions at least 48h old'
    metadata_missing = 'Central metadata evidence unavailable'
    db_missing = 'Central database evidence unavailable'
    license_invalid = 'Central reports an invalid or expired license'
    license_missing = 'Central license status evidence unavailable'
    defs_missing = 'Scanner V4 definitions evidence unavailable'
    scanner_missing = 'Scanner V4 assessment evidence unavailable'

    values(ping=1, metadata='5.0.1', license=1, database=1, scanner=1, assessment=1)
    wait(lambda: int(item(profile.key('definitions'))['lastvalue'] or '0') > 0)
    alarm(uninitialized)
    assert problems() == {uninitialized}
    assert not api('history.get', {'history': 4, 'itemids': [
        item('stackrox.' + source + '.http')['itemid'] for source in profile.ENDPOINTS]})
    print('Additive import, verified TLS, bounded ingestion and uninitialized state passed.', flush=True)

    unhealthy_time = datetime.now(timezone.utc).replace(microsecond=0)
    unhealthy_timestamp = unhealthy_time.isoformat().replace('+00:00', 'Z')
    control(database=False, scanner='UNHEALTHY', assessment_time=unhealthy_timestamp,
            license='INVALID', definitions_age=25 * 3600,
            responses={'/v1/ping': (503, '{"status":"ok"}')})
    values(ping=0, database=2, scanner=2, license=2,
           assessment=profile.UNHEALTHY_OFFSET + int(unhealthy_time.timestamp()))
    alarm(defs_warning)
    assert defs_high not in problems()
    alarm(ping_bad, database_bad, scanner_bad, license_invalid)
    cleared(uninitialized)
    control(database=False, scanner='UNHEALTHY', assessment_time=unhealthy_timestamp,
            license='EXPIRED', definitions_age=49 * 3600)
    values(ping=1, database=2, scanner=2, license=2)
    alarm(defs_high)
    cleared(ping_bad)

    # Schedule the native HTTP masters away from the qualification window while
    # leaving the items and triggers enabled. The dependents receive no samples.
    masters = api('item.get', {'templateids': [added], 'filter': {'type': 19},
                               'output': ['itemid', 'delay']})
    assert len(masters) == len(profile.ENDPOINTS)
    next_hour = (datetime.now(timezone.utc) + timedelta(hours=2)).hour
    for master in masters:
        api('item.update', {'itemid': master['itemid'], 'delay': f'0;h{next_hour}m0s0'})
    sources = (*profile.ENDPOINTS, *profile.EXTRA_ITEMS)

    def sample_clocks():
        return {source: int(item(profile.key(source))['lastclock']) for source in sources}

    clocks = wait(lambda: (current := sample_clocks()) and time.time() - max(current.values()) > 12
                  and current)
    freshness = (ping_bad, metadata_missing, license_missing, db_missing, defs_missing, scanner_missing)
    alarm(*freshness)
    assert sample_clocks() == clocks
    gap = int(time.time()) - max(clocks.values())
    assert gap >= 80
    retained(database_bad, scanner_bad, defs_warning, defs_high, license_invalid)
    print(f'Native no-data gap of {gap}s across seven dependents opened six freshness problems '
          'and retained five confirmed problems.', flush=True)

    # Bodies that look successful must be ignored when the HTTP status is wrong.
    control(scanner='UNINITIALIZED', assessment_age=10000, responses={
        '/v1/metadata': (200, '<html>unexpected</html>'),
        '/v1/database/status': (403, '{"databaseAvailable":true}'),
        DEFINITIONS: (200, '{"lastUpdatedTimestamp":"2099-01-01T00:00:00Z"}'),
    })
    for master in masters:
        api('item.update', master)
    values(ping=1, metadata='unavailable', license=0, database=0, definitions=0, scanner=1)
    cleared(ping_bad, scanner_missing)
    alarm(uninitialized, metadata_missing, license_missing, db_missing, defs_missing)
    retained(database_bad, scanner_bad, defs_warning, defs_high)

    control(scanner='HEALTHY', assessment_age=901, license='FUTURE_ENUM', definitions_age=25 * 3600,
            responses={'/v1/database/status': (200, '{"databaseAvailable":"true"}')})
    values(database=0, scanner=0, license=0, metadata='5.0.1')
    cleared(defs_missing, metadata_missing)
    retained(uninitialized, scanner_bad, database_bad, defs_warning, defs_high)
    alarm(scanner_missing)
    retained(uninitialized, scanner_bad)
    control(scanner=None, license=None)
    values(scanner=0, database=1, license=0)
    cleared(database_bad, db_missing, defs_warning, defs_high)
    retained(scanner_bad, uninitialized, scanner_missing)
    for seconds in (-1, 0):
        observed = unhealthy_time + timedelta(seconds=seconds)
        control(scanner='HEALTHY', assessment_time=observed.isoformat().replace('+00:00', 'Z'),
                license='FUTURE_ENUM')
        values(scanner=3, assessment=int(observed.timestamp()), license=0)
        cleared(uninitialized, scanner_missing)
        retained(scanner_bad, license_invalid, license_missing)
    control(scanner='HEALTHY')
    values(scanner=3, license=1)
    cleared(scanner_bad, license_invalid, license_missing)
    assert problems() == set()
    print('Native HTTP errors, malformed and stale evidence, older and equal scanner timestamps, '
          'license states, and fresh positive recovery passed.', flush=True)

    # The same trusted server reached under a name missing from the certificate fails closed.
    macro = api('usermacro.get', {'hostids': [host], 'filter': {'macro': [profile.URL]}})[0]
    changed_at = int(time.time())
    api('usermacro.update', {'hostmacroid': macro['hostmacroid'], 'value': 'https://wrong-stackrox:8443'})
    values(ping=0, metadata='unavailable')
    changed_at = int(time.time())
    api('usermacro.update', {'hostmacroid': macro['hostmacroid'], 'value': TEST_URL})
    values(ping=1, metadata='5.0.1')
    print('TLS hostname rejection and verified recovery passed.', flush=True)


def qualify_reporting(work, profile, wait, api, control, import_profile, item, baseline, host, group):
    import build_security_operations_dashboard as dashboard
    import stackrox_security as reporting

    def source_snapshot(fixable=0, *, status=200, partial=False, coverage=True):
        now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
        counts = dict.fromkeys(reporting.VULNERABILITY, 0) | {
            'critical': fixable, 'criticalFixable': fixable, 'images': 1,
            'affectedImages': int(fixable > 0), 'affectedDeployments': int(fixable > 0),
            'rows': [{'id': 'private-fixture-image', 'scanTime': now if coverage else None}],
        }
        if partial:
            counts.pop('important')
        control(scanner='HEALTHY', reporting={
            'vulnerability': [status, {'data': counts}],
            'violation': [200, {'data': dict.fromkeys(reporting.VIOLATION, 0)}],
            'sensor': [200, {'data': {'clusters': [{'name': 'cooked-k8s', 'healthStatus': {
                'sensorHealthStatus': 'HEALTHY', 'lastContact': now,
            }}]}}],
        })

    source_snapshot(fixable=2)
    api('usermacro.create', {'hostid': host, 'macro': reporting.REPORT_TOKEN, 'type': 1,
                             'value': (work / 'report-token').read_text()})
    exact = profile.build(security_operations=True)
    import_profile(exact)

    def inherited_items():
        return api('item.get', {'hostids': [host], 'output': ['key_', 'itemid'], 'sortfield': 'key_'})

    imported = inherited_items()
    import_profile(exact)
    assert inherited_items() == imported
    assert item(profile.key('ping'))['itemid']

    fast = copy.deepcopy(exact)
    for check in fast['zabbix_export']['templates'][0]['items']:
        if check['type'] == 'HTTP_AGENT':
            check['delay'] = '5s'
    for trigger in fast['zabbix_export']['triggers'][len(baseline['zabbix_export']['triggers']):]:
        expressions = [trigger] + trigger.get('dependencies', [])
        for expression in expressions:
            for field in ('expression', 'recovery_expression'):
                for _, _, window in reporting.SOURCES.values():
                    expression[field] = expression[field].replace(f',{window}s', ',18s')
    import_profile(fast)
    assert inherited_items() == imported

    def sample(field, expected):
        wait(lambda: item(reporting.key('vulnerability', field))['lastvalue'] == str(expected))

    def events(name):
        return api('problem.get', {'hostids': [host], 'recent': False,
                                   'output': ['eventid', 'name'], 'search': {'name': [name]}})

    critical = 'Fixable critical workload CVEs active'
    unavailable = 'Workload vulnerability and scan reporting unavailable'
    coverage = 'Image scan coverage incomplete or stale'
    sample('criticalFixable', 2)
    opened = wait(lambda: events(critical))
    assert len(opened) == 1
    source_snapshot(fixable=3)
    sample('criticalFixable', 3)
    assert events(critical) == opened

    source_snapshot(status=403)
    sample('ok', 0)
    wait(lambda: events(unavailable))
    assert events(critical) == opened
    assert item(reporting.key('vulnerability', 'criticalFixable'))['lastvalue'] == '3'

    previous = int(item(reporting.key('vulnerability', 'ok'))['lastclock'])
    source_snapshot(partial=True)
    wait(lambda: int(item(reporting.key('vulnerability', 'ok'))['lastclock']) > previous)
    assert events(critical) == opened
    assert events(unavailable)

    source_snapshot(coverage=False)
    sample('criticalFixable', 0)
    wait(lambda: events(coverage) and not events(unavailable))
    assert events(critical) == opened

    source_snapshot()
    wait(lambda: not events(coverage) and not events(critical))
    assert api('event.get', {'eventids': [opened[0]['eventid']], 'output': ['r_eventid']})[0]['r_eventid'] != '0'
    print('Reporting import and reimport, HTTP 403, partial data, deduplication and fresh recovery passed.',
          flush=True)

    # Create disposable source items only for the profiles the reporting fixture
    # does not import. Dashboard fields still reference real native item IDs.
    assurance = api('host.create', {'host': dashboard.ASSURANCE_HOST, 'groups': [{'groupid': group}]})['hostids'][0]
    for host_id, keys in ((host, [key for _, key in dashboard.KUBE] + [dashboard.KYVERNO_COVERAGE]),
                          (assurance, [key for _, key in dashboard.ASSURANCE_ITEMS])):
        api('item.create', [{'hostid': host_id, 'key_': key, 'name': key,
                             'type': 2, 'value_type': 3} for key in keys])
    dashboard.CLUSTER_HOST_ID = host
    definition = dashboard.resolve(api)
    dashboard_id, = dashboard.install(api, definition, None)['dashboardids']
    assert dashboard.install(api, definition, dashboard_id)['dashboardids'] == [dashboard_id]
    readback, = api('dashboard.get', {'dashboardids': [dashboard_id], 'selectPages': 'extend'})
    assert [p['name'] for p in readback['pages']] == [p['name'] for p in definition['pages']]
    assert [len(p['widgets']) for p in readback['pages']] == [len(p['widgets']) for p in definition['pages']]
    print('Native dashboard creation, references, update and readback passed.', flush=True)


def main(*, security_operations=False):
    from qualify_infrastructure import PINS, ROOT, wait

    sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
    import build_stackrox_profile as profile

    prefix = 'zsr-' + uuid.uuid4().hex[:8]
    containers = []
    with tempfile.TemporaryDirectory(prefix='zabbix-stackrox-') as tmp:
        work = Path(tmp)
        work.chmod(0o755)
        (work / 'controls.json').write_text('{}')
        (work / 'token').touch(mode=0o600)
        (work / 'token').write_text(secrets.token_urlsafe(32))
        (work / 'report-token').touch(mode=0o600)
        (work / 'report-token').write_text(secrets.token_urlsafe(32))
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=' + HOSTNAME, '-addext', 'subjectAltName=DNS:' + HOSTNAME,
                        '-keyout', work / 'tls.key', '-out', work / 'tls.crt'],
                       check=True, capture_output=True)
        docker('network', 'create', '--internal', prefix)

        def run(role, *args):
            name = prefix + '-' + role
            docker('run', '-d', '--name', name, '--network', prefix, *args)
            containers.append(name)
            return name

        try:
            db = run('db', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', '-e', 'POSTGRES_USER=zabbix', PINS['db'])
            wait(lambda: subprocess.run(['docker', 'exec', db, 'pg_isready', '-U', 'zabbix'],
                                        capture_output=True).returncode == 0)
            common = ['-e', 'DB_SERVER_HOST=' + db, '-e', 'POSTGRES_USER=zabbix',
                      '-e', 'POSTGRES_DB=zabbix', '-e', 'POSTGRES_PASSWORD=disposable-fixture-only']
            server = run('server', *common, '-e', 'ZBX_CACHEUPDATEFREQUENCY=5', '-e', 'ZBX_ENABLEGLOBALSCRIPTS=0',
                         '-v', tmp + '/tls.crt:/etc/ssl/certs/ca-certificates.crt:ro', PINS['server'])
            web = run('web', *common, '-e', 'ZBX_SERVER_HOST=' + server, PINS['web'])
            run('central', '--network-alias', HOSTNAME, '--network-alias', 'wrong-stackrox',
                '-v', tmp + ':/fixture:ro', '-v', str(Path(__file__).resolve()) + ':/fixture.py:ro',
                PINS['fixture'], 'python', '/fixture.py', '--serve')
            qualify(work, web, profile, wait, security_operations=security_operations)
        finally:
            for name in reversed(containers):
                docker('rm', '-fv', name)
            docker('network', 'rm', prefix)
    print('Disposable containers, volumes, network and credentials removed.', flush=True)


if __name__ == '__main__':
    if sys.argv[1:] == ['--serve']:
        serve()
    elif sys.argv[1:] in ([], ['--security-operations']):
        main(security_operations=bool(sys.argv[1:]))
    else:
        sys.exit('Expected optional --security-operations')
