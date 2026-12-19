#!/usr/bin/env python3
"""Qualify native assurance ingestion on an isolated pinned Zabbix 8.0 server."""
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import uuid

from qualify_infrastructure import PINS, ROOT, wait

sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
import build_kyverno_assurance_profile as profile
import yaml

STAGE = ROOT / 'infra/kyverno/assurance-zabbix'
RULES = {key: {'createMissing': True, 'updateExisting': True}
         for key in ('template_groups', 'templates', 'items', 'triggers')}
UNKNOWN = '{"schemaVersion":1,"observedAt":0,"status":"unknown","counts":null}'


def docker(*args, data=None):
    return subprocess.run(['docker', *args], input=data, text=True, capture_output=True,
                          timeout=45, check=True).stdout.strip()


def qualify(containers, work, server, web, sender, outsider):
    token = None

    def api(method, params):
        request = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})
        config = ['url = "http://127.0.0.1:8080/api_jsonrpc.php"',
                  'header = "Content-Type: application/json-rpc"', 'data = ' + json.dumps(request)]
        if token:
            config.append('header = "Authorization: Bearer ' + token + '"')
        response = json.loads(docker('exec', '-i', web, 'curl', '-qfsS', '--max-time', '12',
                                     '--config', '-', data='\n'.join(config) + '\n'))
        if 'error' in response:
            raise RuntimeError(f'{method}: {response["error"]["data"]}')
        return response['result']

    def ready():
        try:
            return api('apiinfo.version', {}) == '8.0.0'
        except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError):
            return False

    wait(ready)
    token = api('user.login', {'username': 'Admin', 'password': 'zabbix'})
    admin, = api('user.get', {'filter': {'username': 'Admin'}})
    password = secrets.token_urlsafe(40)
    api('user.update', {'userid': admin['userid'], 'current_passwd': 'zabbix', 'passwd': password})
    token = None
    token = api('user.login', {'username': 'Admin', 'password': password})

    def import_profile(data):
        assert api('configuration.import', {'format': 'yaml', 'rules': RULES, 'source': data})

    export = profile.serialize(profile.build())
    import_profile(export)
    import_profile(export)
    template, = api('template.get', {'filter': {'host': profile.NAME}})
    group = api('hostgroup.create', {'name': 'Disposable assurance'})['groupids'][0]
    source = docker('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', sender)
    host = api('host.create', {'host': profile.HOST, 'groups': [{'groupid': group}],
                              'templates': [{'templateid': template['templateid']}], 'tls_accept': 2,
                              'tls_connect': 1, 'tls_psk_identity': (work / 'psk/identity').read_text().strip(),
                              'tls_psk': (work / 'psk/key').read_text().strip(),
                              'macros': [{'macro': profile.SOURCE, 'value': source}]})['hostids'][0]

    def items():
        return {item['key_']: item for item in api('item.get', {'hostids': [host], 'output': [
            'itemid', 'key_', 'lastclock', 'lastvalue', 'state', 'error', 'trapper_hosts', 'type']})}

    def problems():
        return {p['name']: p['eventid'] for p in api('problem.get', {
            'hostids': [host], 'recent': False, 'output': ['name', 'eventid']})}

    def expect(name):
        return wait(lambda: problems().get(name), timeout=12)

    def recovered(event):
        wait(lambda: event not in problems().values(), timeout=12)
        result, = api('event.get', {'eventids': [event], 'output': ['r_eventid']})
        assert int(result['r_eventid']), 'Expected a native recovery event'

    def server_time():
        return int(docker('exec', server, 'date', '+%s'))

    def payload(observed=None, **counts):
        values = dict.fromkeys(profile.COUNTS, 0) | counts
        status = 'failed' if any(v for k, v in values.items() if k != 'exceptionDue') else (
            'warning' if values['exceptionDue'] else 'ok')
        return json.dumps({'schemaVersion': 1, 'observedAt': server_time() if observed is None else observed,
                           'status': status, 'counts': values}, separators=(',', ':'))

    def send(value, *, client=sender, psk='psk', destination=server, expected='accepted_for_processing'):
        result = docker('exec', '-i', '-e', 'ASSURANCE_ZABBIX_SERVER=' + destination,
                        '-e', 'ASSURANCE_PSK_DIR=/fixture/' + psk, client, '/bin/sh', '-ec',
                        'cat > /run/assurance/snapshot; exec /bin/sh /repo/infra/kyverno/assurance-zabbix/send.sh',
                        data=value + '\n')
        assert json.loads(result) == {'assuranceDelivery': expected}, result

    def value(key, expected):
        try:
            return wait(lambda: items()[key]['lastvalue'] == str(expected), timeout=12)
        except RuntimeError as error:
            observed = items()[key]['lastvalue']
            raise AssertionError(f'{key}: wanted {expected}, got {observed} at {server_time()}') from error

    def history_count():
        return int(api('history.get', {'itemids': [items()[profile.SNAPSHOT]['itemid']], 'history': 4,
                                       'countOutput': True}))

    assert len(items()) == 9
    assert items()[profile.SNAPSHOT]['trapper_hosts'] == profile.SOURCE, items()[profile.SNAPSHOT]
    time.sleep(6)  # Native server cache refresh after linking and PSK provisioning.
    if server_time() % 3600 > 3540:
        wait(lambda: server_time() % 3600 < 30, timeout=65)
    warning = payload(exceptionDue=2)
    send(warning)
    value(profile.SNAPSHOT, warning)
    value(profile.KEY + 'counts.exceptionDue', 2)
    warning_problem = 'Kyverno assurance: ' + profile.COUNTS['exceptionDue']
    expect(warning_problem)
    docker('restart', server)
    wait(lambda: 'server #0 started' in docker('logs', '--since', '12s', server), timeout=15)
    send(warning)
    duplicate_event = expect(profile.UNAVAILABLE)
    assert warning_problem in problems()
    print('Exact native export: PSK ingest, dependency, review warning and same-slot replay passed.', flush=True)

    # Shorten only the replay slot and freshness windows for subsequent timed tests.
    fast = profile.build()
    fast_template, = fast['zabbix_export']['templates']
    fast_template['macros'][1]['value'] = '75'
    js = fast_template['items'][0]['preprocessing'][0]['parameters']
    js[0] = js[0].replace('3600', '60').replace('> 300', '> 20')
    for trigger in fast['zabbix_export']['triggers']:
        for key in ('expression', 'recovery_expression'):
            trigger[key] = (trigger[key].replace('3600', '60').replace('1h', '1m').replace('now/h', 'now/m'))
    ids = {key: entry['itemid'] for key, entry in items().items()}
    import_profile(profile.serialize(fast))
    assert ids == {key: entry['itemid'] for key, entry in items().items()}

    def next_slot():
        slot = server_time() // 60
        wait(lambda: server_time() // 60 > slot and server_time() % 60 >= 4, timeout=66)

    next_slot()
    failed = payload(**dict.fromkeys(profile.COUNTS, 1))
    send(failed)
    value(profile.SNAPSHOT, failed)
    recovered(duplicate_event)
    findings = {key: expect('Kyverno assurance: ' + label) for key, label in profile.COUNTS.items()}
    for key in profile.COUNTS:
        value(profile.KEY + 'counts.' + key, 1)
    before = history_count()
    send(payload(), psk='wrong', expected='failed')
    send(payload(), psk='absent', expected='missing_credentials')
    send(payload(), client=outsider, expected='failed')
    send(payload(), destination='127.0.0.1', expected='failed')
    plain = docker('exec', sender, 'sh', '-c',
                   f'zabbix_sender -z {server} -s {profile.HOST} -k {profile.SNAPSHOT} -o test >/dev/null 2>&1; printf "%s" "$?"')
    assert plain == '2', 'Plaintext sender should be rejected'
    assert history_count() == before

    invalid = [
        'junk',
        payload().replace('"schemaVersion":1', '"schemaVersion":1,"schemaVersion":1'),
        payload().replace('"exceptionExpired":0', '"unexpected":0'),
        payload().replace('"exceptionExpired":0', '"exceptionExpired":-1'),
        payload().replace('"exceptionExpired":0', '"exceptionExpired":true'),
        payload().replace('"exceptionExpired":0', '"exceptionExpired":1'),
        payload().replace('"exceptionExpired":0', '"exceptionExpired":100001'),
        payload(observed=int(time.time()) + 180),
        payload(observed=int(time.time()) - 180),
        UNKNOWN,
    ]
    for candidate in invalid:
        before = history_count()
        send(candidate)
        wait(lambda: history_count() == before + 1, timeout=12)
        value(profile.SNAPSHOT, UNKNOWN)
    gap = expect(profile.UNAVAILABLE)
    assert all(event in problems().values() for event in findings.values())
    # Later clean values in that slot are ambiguous and cannot clear anything.
    send(payload())
    assert gap == expect(profile.UNAVAILABLE)
    assert all(event in problems().values() for event in findings.values())
    print('Malformed, partial, stale, future, unknown, failed delivery and unauthorized sources passed.', flush=True)

    next_slot()
    partial = payload(policyInventory=1, exceptionInventory=1)
    send(partial)
    value(profile.SNAPSHOT, partial)
    recovered(gap)
    assert all(event in problems().values() for event in findings.values()), 'Inventory gaps hid existing findings'

    next_slot()
    good = payload()
    send(good)
    value(profile.SNAPSHOT, good)
    for event in findings.values():
        recovered(event)

    # Retain one observation over the UTC-slot rollover, then let it expire.
    wait(lambda: int(time.time()) // 60 > json.loads(good)['observedAt'] // 60, timeout=65)
    assert profile.UNAVAILABLE not in problems(), 'Fresh prior-slot evidence should survive rollover'
    stale = wait(lambda: problems().get(profile.UNAVAILABLE), timeout=55)
    send(good)
    value(profile.SNAPSHOT, UNKNOWN)
    assert stale == expect(profile.UNAVAILABLE)
    next_slot()
    warning = payload(exceptionDue=1)
    send(warning)
    value(profile.SNAPSHOT, warning)
    recovered(stale)
    expect(warning_problem)
    print('Native finding recovery, prerequisite evidence, freshness, silence and stale replay passed.', flush=True)
    print('Export SHA-256:', hashlib.sha256(export.encode()).hexdigest(), flush=True)
    print('Instantaneous native CPU/memory:', docker('stats', '--no-stream', '--format',
                                                    '{{.Name}} {{.CPUPerc}} {{.MemUsage}}', server, containers['db']),
          sep='\n', flush=True)


def main():
    patch = yaml.safe_load((STAGE / 'cronjob.yaml').read_text())
    image = next(c['image'] for c in patch['spec']['jobTemplate']['spec']['template']['spec']['containers']
                 if c['name'] == 'sender')
    prefix = 'zkya-' + uuid.uuid4().hex[:8]
    containers = {}
    with tempfile.TemporaryDirectory(prefix='zabbix-assurance-') as tmp:
        work = Path(tmp)
        work.chmod(0o755)
        identity = prefix + '-assurance'
        for name in ('psk', 'wrong'):
            psk = work / name
            psk.mkdir()
            (psk / 'identity').write_text(identity + '\n')
            (psk / 'key').write_text(secrets.token_hex(32) + '\n')
        docker('network', 'create', '--internal', prefix)

        def run(role, *args):
            name = prefix + '-' + role
            containers[role] = name
            docker('run', '-d', '--name', name, '--network', prefix, *args)
            return name

        try:
            db = run('db', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', '-e', 'POSTGRES_USER=zabbix',
                     '-e', 'POSTGRES_DB=zabbix', PINS['db'])
            wait(lambda: subprocess.run(['docker', 'exec', db, 'pg_isready', '-U', 'zabbix'],
                                        capture_output=True).returncode == 0)
            common = ['-e', 'DB_SERVER_HOST=' + db, '-e', 'POSTGRES_USER=zabbix',
                      '-e', 'POSTGRES_DB=zabbix', '-e', 'POSTGRES_PASSWORD=disposable-fixture-only']
            server = run('server', *common, '-e', 'ZBX_CACHEUPDATEFREQUENCY=5',
                         '-e', 'ZBX_ENABLEGLOBALSCRIPTS=0', '-e', 'TZ=UTC', PINS['server'])
            web = run('web', *common, '-e', 'ZBX_SERVER_HOST=' + server, PINS['web'])
            sender_args = ['--entrypoint', '/bin/sh', '--user', '65532:65532', '--read-only',
                           '--cap-drop', 'ALL', '--tmpfs', '/run/assurance:mode=1777', '-v', str(ROOT) + ':/repo:ro',
                           '-v', tmp + ':/fixture:ro', image, '-c', 'sleep 900']
            sender = run('sender', *sender_args)
            outsider = run('outsider', *sender_args)
            qualify(containers, work, server, web, sender, outsider)
        finally:
            for name in reversed(containers.values()):
                docker('rm', '-fv', name)
            docker('network', 'rm', prefix)


if __name__ == '__main__':
    main()
