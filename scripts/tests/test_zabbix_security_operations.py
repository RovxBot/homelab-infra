"""Exercise aggregate validation and the native dashboard contract."""
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.response import addinfourl

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
import build_security_operations_dashboard as dashboard
import build_stackrox_profile as profile
import stackrox_security as reporting


class StackRoxReportingTest(unittest.TestCase):
    def project(self, source, payloads):
        javascript = (
            'Date.now = function () { return Date.parse("2026-12-20T00:00:00Z"); };\n'
            f'const parse = function (value) {{ {reporting.parser(source, profile.TIMESTAMP)} }};\n'
            'const values = JSON.parse(require("fs").readFileSync(0, "utf8"));\n'
            'process.stdout.write(JSON.stringify(values.map(function (value) {\n'
            '    try { return JSON.parse(parse(value)); } catch (e) { return {ok: 0}; }\n'
            '})));'
        )
        data = [value if isinstance(value, str) else json.dumps(value) for value in payloads]
        result = subprocess.run(['node', '-e', javascript], input=json.dumps(data),
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def test_scan_coverage_accepts_empty_and_rejects_partial_or_duplicate_pages(self):
        counts = dict.fromkeys(reporting.VULNERABILITY, 0)
        one = {'id': 'private-image-id', 'scanTime': '2026-12-19T12:00:00.987654321Z'}
        old = {'id': 'old-image-id', 'scanTime': '2026-12-13T00:00:00Z'}
        missing = {'id': 'unscanned-image-id', 'scanTime': None}
        complete = counts | {'images': 3, 'rows': [one, old, missing]}
        empty, current, *invalid = self.project('vulnerability', [
            {'data': counts | {'rows': []}}, {'data': complete},
            {'data': complete | {'rows': [one, old]}},
            {'data': complete | {'rows': [one, old, one]}},
            {'data': complete | {'rows': [one, old, {'id': 'missing-field'}]}},
            {'data': complete | {'rows': [one, old, missing | {'scanTime': '2026-12-20T00:01:00Z'}]}},
            {'data': complete | {'images': reporting.IMAGE_LIMIT + 1}},
            {'data': complete | {'criticalFixable': 1}},
            {'data': complete | {'affectedImages': 4}},
            {'data': complete, 'errors': [{'message': 'secret private details'}]},
            'invalid json', ' ' * 131073,
        ])
        self.assertEqual(empty, counts | {'ok': 1, 'scanned': 0, 'unscanned': 0, 'stale': 0, 'scanComplete': 0})
        self.assertEqual(current, counts | {'ok': 1, 'images': 3, 'scanned': 2,
                                          'unscanned': 1, 'stale': 1, 'oldest': 1797120000, 'scanComplete': 0})
        self.assertTrue(all(row == {'ok': 0} for row in invalid))

    def test_violation_scope_and_severity(self):
        counts = dict.fromkeys(reporting.VIOLATION, 0)
        active = counts | {'deployCritical': 2, 'deployCriticalRecent': 1, 'runtimeHigh': 8}
        empty, valid, *invalid = self.project('violation', [
            {'data': counts}, {'data': active}, {'data': active | {'runtimeHighRecent': 9}},
            {'data': active | {'deployLow': False}}, {'data': active | {'deployLow': 1.5}},
            {'data': active | {'deployLow': -1}}, {'data': {}}, {'code': 7, 'message': 'permission denied'},
            {'data': active, 'errors': [{'message': 'permission denied'}]},
        ])
        self.assertEqual(empty, {'ok': 1} | counts)
        self.assertEqual(valid, {'ok': 1} | active)
        self.assertTrue(all(row == {'ok': 0} for row in invalid))
        vuln = json.loads(reporting.graphql_body('vulnerability'))['query']
        self.assertEqual(vuln.count('imageCVECount('), 4)
        self.assertEqual(vuln.count('+Fixable:true'), 2)
        self.assertIn('Severity:IMPORTANT_VULNERABILITY_SEVERITY+Fixable:true', vuln)
        self.assertIn('Vulnerability State:OBSERVED', vuln)
        self.assertIn('pagination: {limit: 250, offset: 0}) { id scanTime }', vuln)

    def test_violation_export_uses_day_filter_for_both_recent_counts(self):
        template, = profile.build(security_operations=True)['zabbix_export']['templates']
        master = next(item for item in template['items'] if item['key'] == 'stackrox.security.violation.snapshot')
        violations = json.loads(master['posts'])['query']
        self.assertEqual(violations.count('+Violation State:ACTIVE'), 10)
        self.assertEqual(violations.count('+Violation Time:'), 2)
        for alias, stage, severity in (
            ('deployCriticalRecent', 'DEPLOY', 'CRITICAL_SEVERITY'),
            ('runtimeHighRecent', 'RUNTIME', 'HIGH_SEVERITY,CRITICAL_SEVERITY'),
        ):
            with self.subTest(alias=alias):
                self.assertIn(
                    f'{alias}: violationCount(query: "Cluster:r/^cooked-k8s$+Violation State:ACTIVE'
                    f'+Lifecycle Stage:{stage}+Severity:{severity}+Violation Time:<1d")',
                    violations,
                )

    def test_sensor_validation(self):
        healthy = {'name': 'cooked-k8s', 'healthStatus': {
            'sensorHealthStatus': 'HEALTHY', 'lastContact': '2026-12-19T23:59:00Z',
            'private': 'unused topology',
        }}
        rows = [
            [healthy],
            [healthy | {'healthStatus': {'sensorHealthStatus': 'UNHEALTHY', 'lastContact': None}}],
            [], [healthy, healthy], [healthy | {'name': 'other'}],
            [healthy | {'healthStatus': {'sensorHealthStatus': 'HEALTHY', 'lastContact': None}}],
        ]
        valid, failed, *invalid = self.project('sensor', [{'data': {'clusters': rows}} for rows in rows])
        self.assertEqual(valid, {'ok': 1, 'state': 4, 'contact': 1797724740})
        self.assertEqual(failed, {'ok': 1, 'state': 2, 'contact': 0})
        self.assertTrue(all(row == {'ok': 0} for row in invalid))

    def test_additive_export_and_explicit_fresh_recovery(self):
        original = profile.build()['zabbix_export']
        augmented = profile.build(security_operations=True)['zabbix_export']
        self.assertEqual(augmented, profile.build(security_operations=True)['zabbix_export'])
        base, = original['templates']
        template, = augmented['templates']
        for attribute in ('items', 'valuemaps', 'macros'):
            self.assertEqual(template[attribute][:len(base[attribute])], base[attribute])
        self.assertEqual(augmented['triggers'][:len(original['triggers'])], original['triggers'])
        self.assertEqual(template['macros'][-1]['type'], 'SECRET_TEXT')
        self.assertNotIn('value', template['macros'][-1])
        for item in template['items'][len(base['items']):]:
            if item['type'] == 'HTTP_AGENT':
                self.assertEqual(item['status_codes'], '200')
                self.assertEqual(item['verify_peer'], 'YES')
                self.assertEqual(item['verify_host'], 'YES')
                self.assertEqual(item['follow_redirects'], 'NO')
                self.assertEqual(item['headers'][1]['value'], 'Bearer ' + reporting.REPORT_TOKEN)
                self.assertEqual(item['preprocessing'][0]['type'], 'CHECK_NOT_SUPPORTED')
                self.assertEqual(item['preprocessing'][1]['error_handler_params'], reporting.UNKNOWN)
            else:
                self.assertEqual(item['preprocessing'][0]['error_handler'], 'DISCARD_VALUE')
        new = augmented['triggers'][len(original['triggers']):]
        self.assertEqual(len(new), 8)
        for trigger in new:
            self.assertEqual(trigger['type'], 'SINGLE')
            self.assertEqual(trigger['recovery_mode'], 'RECOVERY_EXPRESSION')
            self.assertIn(',"strict")=0', trigger['recovery_expression'])
            self.assertIn(',"$.ok"))=1', trigger['recovery_expression'])
            self.assertIn(',#2,', trigger['recovery_expression'])
        fixable = next(t for t in new if 'Fixable critical' in t['name'])
        for condition in ('scanComplete', 'definitions.timestamp', 'sensor.snapshot'):
            self.assertIn(condition, fixable['recovery_expression'])


class DashboardTest(unittest.TestCase):
    def test_opted_in_loopback_ignores_proxy_and_rejects_redirects(self):
        url = 'http://127.0.0.1:8080/api_jsonrpc.php'
        headers = Message()
        headers['Location'] = 'http://zabbix.example/api_jsonrpc.php'
        result = addinfourl(BytesIO(b'{"id": 1, "result": []}'), Message(), url, 200)
        redirect = addinfourl(BytesIO(), headers, url, 303)
        result.msg = 'OK'
        redirect.msg = 'See Other'

        with (patch('urllib.request.getproxies', return_value={'http': 'http://proxy.example:3128'}),
              patch('urllib.request.HTTPHandler.http_open', autospec=True,
                    side_effect=[result, redirect]) as http_open):
            api = dashboard.api_client(url, 'test-token', allow_loopback_http=True)
            self.assertEqual(api('host.get', {}), [])
            request = http_open.call_args.args[1]
            self.assertEqual(request.host, '127.0.0.1:8080')
            self.assertFalse(request.has_proxy())
            self.assertEqual(request.get_header('Authorization'), 'Bearer test-token')
            with self.assertRaisesRegex(ValueError, 'transport or response failed'):
                api('host.get', {})
            self.assertEqual(http_open.call_count, 2)

    def test_http_rejection_before_opening_connection(self):
        cases = (
            ('127.0.0.1', False),
            ('localhost', True),
            ('127.0.0.2', True),
            ('127.1', True),
            ('[::1]', True),
            ('zabbix.example', True),
            ('127.0.0.1@zabbix.example', True),
            ('user@127.0.0.1', True),
        )
        with patch.object(dashboard, 'build_opener') as build_opener:
            for host, allow_loopback_http in cases:
                with self.subTest(host=host, allow_loopback_http=allow_loopback_http):
                    with self.assertRaisesRegex(ValueError, 'trusted HTTPS'):
                        dashboard.api_client(f'http://{host}/api_jsonrpc.php', 'test-token',
                                             allow_loopback_http=allow_loopback_http)
            build_opener.assert_not_called()

    def test_resolve_by_host_and_item_key(self):
        source = {item['key'] for item in profile.build(security_operations=True)['zabbix_export']['templates'][0]['items']}
        source |= {key for _, key in dashboard.KUBE}
        source |= {dashboard.KYVERNO_COVERAGE}
        assurance = {key for _, key in dashboard.ASSURANCE_ITEMS}
        found = {}

        def api(method, params):
            if method == 'host.get':
                return [{'hostid': '10821', 'host': dashboard.CLUSTER_HOST, 'name': 'Visible cluster'},
                        {'hostid': '2', 'host': dashboard.ASSURANCE_HOST, 'name': 'Assurance'}]
            host, = params['hostids']
            allowed = source if host == '10821' else assurance
            keys = params['filter']['key_']
            self.assertTrue(set(keys) <= allowed)
            rows = [{'itemid': str(len(found) + index + 1), 'key_': key} for index, key in enumerate(keys)]
            found.update({r['itemid']: r['key_'] for r in rows})
            return rows

        result = dashboard.resolve(api)
        self.assertEqual(result['private'], 1)
        self.assertEqual(len(result['pages']), 4)
        seen = set()
        for page in result['pages']:
            cells = set()
            for widget in page['widgets']:
                for x in range(widget['x'], widget['x'] + widget['width']):
                    for y in range(widget['y'], widget['y'] + widget['height']):
                        self.assertTrue(x < 72 and y < 64)
                        self.assertNotIn((x, y), cells)
                        cells.add((x, y))
                for field in widget['fields']:
                    if field['type'] == dashboard.ITEM:
                        seen.add(field['value'])
        self.assertEqual(seen, found.keys())
        self.assertIn('Visible cluster', json.dumps(result))
        self.assertNotIn('TOKEN', json.dumps(result))

    def test_create_and_explicit_idempotent_update(self):
        calls = []
        definition = {'name': dashboard.NAME, 'private': 1, 'pages': [{'name': 'Health'}]}

        def api(method, params):
            calls.append((method, params))
            if method == 'dashboard.get':
                return [{'dashboardid': '42', 'private': '1'}] if len(calls) > 1 else []
            return {'dashboardids': ['42']}

        self.assertEqual(dashboard.install(api, definition, None), {'dashboardids': ['42']})
        with self.assertRaises(ValueError):
            dashboard.install(api, definition, None)
        for _ in range(2):
            self.assertEqual(dashboard.install(api, definition, '42'), {'dashboardids': ['42']})
        self.assertEqual(calls[-1], calls[-3])
        self.assertNotIn('private', calls[-1][1])


if __name__ == '__main__':
    unittest.main()
