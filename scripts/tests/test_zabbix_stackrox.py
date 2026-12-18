"""Regression tests for the bounded StackRox health export and private path."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
STAGE = ROOT / 'infra/stackrox/monitoring/zabbix'
sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
import build_stackrox_profile as profile


class StackRoxProfileTest(unittest.TestCase):
    def test_export_is_additive_and_token_is_secret(self):
        export = yaml.safe_load(profile.serialize(profile.build()))['zabbix_export']
        self.assertEqual(export['version'], '8.0')
        self.assertNotIn('hosts', export)
        template, = export['templates']
        self.assertEqual(template['template'], 'Homelab Security - StackRox')
        self.assertNotIn('discovery_rules', template)
        self.assertNotIn('templates', template)
        macros = {m['macro']: m for m in template['macros']}
        self.assertEqual(macros['{$STACKROX.URL}']['value'], 'https://stackrox.internal.cooked.beer')
        self.assertEqual(macros['{$STACKROX.TOKEN}']['type'], 'SECRET_TEXT')
        self.assertNotIn('value', macros['{$STACKROX.TOKEN}'])
        masters = {i['key']: i for i in template['items'] if i['type'] == 'HTTP_AGENT'}
        self.assertEqual({i['url'] for i in masters.values()}, {
            '{$STACKROX.URL}/v1/ping',
            '{$STACKROX.URL}/v1/metadata',
            '{$STACKROX.URL}/v1/database/status',
            '{$STACKROX.URL}/v1/integrationhealth/vulndefinitions?component=SCANNER_V4',
            '{$STACKROX.URL}/v1/integrationhealth/imageintegrations',
        })
        for key, item in masters.items():
            self.assertEqual(item['verify_host'], 'YES')
            self.assertEqual(item['verify_peer'], 'YES')
            self.assertEqual(item['follow_redirects'], 'NO')
            self.assertEqual(item['status_codes'], '200')
            self.assertEqual(item['history'], '0')
            headers = {h['name']: h['value'] for h in item['headers']}
            self.assertEqual(headers.get('Authorization'),
                             None if key == 'stackrox.ping.http' else 'Bearer {$STACKROX.TOKEN}')
            first, second = item['preprocessing']
            self.assertEqual(first['type'], 'CHECK_NOT_SUPPORTED')
            self.assertEqual(first['error_handler_params'], '{}')
            self.assertEqual(second['type'], 'JAVASCRIPT')
        dependents = [i for i in template['items'] if i['type'] == 'DEPENDENT']
        self.assertEqual({i['key']: i['master_item']['key'] for i in dependents}, {
            **{profile.key(source): f'stackrox.{source}.http' for source in profile.ENDPOINTS},
            'stackrox.metadata.license': 'stackrox.metadata.http',
            'stackrox.scanner.assessment.sample': 'stackrox.scanner.http',
        })
        self.assertTrue(all(i['history'] == '7d' and i['trends'] == '0' for i in dependents))

    def test_projected_states_and_timestamps(self):
        now = '2026-12-14T10:00:00Z'
        recent = '2026-12-14T09:59:00.123456789Z'
        old = '2026-12-14T09:44:59Z'
        scanner = {'name': 'Scanner V4', 'type': 'IMAGE_INTEGRATION', 'status': 'HEALTHY',
                   'lastTimestamp': recent, 'id': 'synthetic-id', 'errorMessage': 'discard-me'}
        registry = scanner | {'name': 'Example registry', 'status': 'UNHEALTHY'}

        def integration(*rows):
            return {'integrationHealth': rows}

        cases = {
            'ping': [('{"status":"ok"}', 1), ('{"status":true}', 0), ('[]', 0)],
            'metadata': [
                (json.dumps({'version': '5.0.1', 'releaseBuild': True, 'licenseStatus': state,
                             'secret': 'discard-me'}),
                 json.dumps({'version': '5.0.1', 'license': code}, separators=(',', ':')))
                for state, code in (('VALID', 1), ('INVALID', 2), ('EXPIRED', 2), ('RESTARTING', 0),
                                    ('NONE', 0), ('FUTURE_ENUM', 0), (4, 0), (None, 0))
            ] + [
                ('{"version":"5.0.1","licenseStatus":"VALID"}', '{"version":"unavailable","license":1}'),
                (json.dumps({'version': '5.0.' + '1' * 100, 'releaseBuild': True}),
                 '{"version":"unavailable","license":0}'),
                ('not-json', '{"version":"unavailable","license":0}'),
            ],
            'database': [
                ('{"databaseAvailable":true}', 1), ('{"databaseAvailable":false}', 2),
                ('{"databaseAvailable":0}', 0), ('{}', 0),
            ],
            'definitions': [
                (json.dumps({'lastUpdatedTimestamp': timestamp}), expected)
                for timestamp, expected in ((recent, 1797242340), ('2026-12-14T10:01:00Z', 0),
                                            ('2026-02-30T09:59:00Z', 0), (None, 0))
            ],
            'scanner': [
                (json.dumps(value), expected)
                for value, expected in (
                    (integration(registry, scanner), 1797242340),
                    (integration(scanner | {'status': 'UNHEALTHY'}), profile.UNHEALTHY_OFFSET + 1797242340),
                    (integration(scanner | {'status': 'UNINITIALIZED', 'lastTimestamp': old}), 1),
                    (integration(scanner | {'lastTimestamp': old}), 0),
                    (integration(scanner | {'status': 'UNHEALTHY', 'lastTimestamp': old}), 0),
                    (integration(scanner | {'lastTimestamp': '2099-01-01T00:00:00Z'}), 0),
                    (integration(scanner | {'lastTimestamp': None}), 0),
                    (integration(scanner | {'status': 'UNKNOWN'}), 0),
                    (integration(scanner, scanner), 0),
                    (integration(registry), 0),
                    ({'integrationHealth': {}}, 0),
                )
            ],
        }
        for source, inputs in cases.items():
            with self.subTest(source=source):
                script = (f'Date.now = function () {{ return Date.parse("{now}"); }};\n'
                          f'const parse = function (value) {{ {profile.parser(source)} }};\n'
                          'const inputs = JSON.parse(require("fs").readFileSync(0, "utf8"));\n'
                          'process.stdout.write(JSON.stringify(inputs.map(parse)));')
                run = subprocess.run(['node', '-e', script], input=json.dumps([v for v, _ in inputs]),
                                     text=True, capture_output=True, check=True)
                self.assertEqual(json.loads(run.stdout), [expected for _, expected in inputs])

    def test_problems_require_explicit_recovery(self):
        triggers = {t['name'].removeprefix('StackRox: '): t for t in profile.triggers()}
        self.assertEqual(len(triggers), 12)
        for trigger in triggers.values():
            self.assertEqual(trigger['recovery_mode'], 'RECOVERY_EXPRESSION')
            self.assertIn('150s,"strict")=0', trigger['recovery_expression'])
        for name, wait, recovery in (
            ('Central unavailable', 300, 'stackrox.ping.available)=1'),
            ('Central database unavailable', 300, 'stackrox.database.status)=1'),
        ):
            self.assertIn(f'>={wait}', triggers[name]['expression'])
            self.assertIn(recovery, triggers[name]['recovery_expression'])
        scanner = triggers['Scanner V4 integration unhealthy']
        self.assertIn('>=600', scanner['expression'])
        self.assertIn(f'#11,"ge",{profile.UNHEALTHY_OFFSET})=11', scanner['expression'])
        self.assertIn(f'+{profile.UNHEALTHY_OFFSET}>max(', scanner['recovery_expression'])
        self.assertIn('stackrox.scanner.assessment.sample,960s)', scanner['recovery_expression'])
        self.assertIn('now()-last(', scanner['recovery_expression'])
        license_alarm = triggers['Central reports an invalid or expired license']
        self.assertIn('stackrox.metadata.license)=2', license_alarm['expression'])
        self.assertIn('stackrox.metadata.license)=1', license_alarm['recovery_expression'])
        self.assertIn('stackrox.metadata.license,15m,"strict")=1',
                      triggers['Central license status evidence unavailable']['expression'])
        for hours in (24, 48):
            trigger = triggers[f'Scanner V4 definitions at least {hours}h old']
            self.assertIn(f'>={hours * 3600}', trigger['expression'])
            self.assertIn('<86400', trigger['recovery_expression'])
            self.assertIn('stackrox.definitions.timestamp)>0', trigger['recovery_expression'])


class StackRoxConnectivityTest(unittest.TestCase):
    def test_ingress_rule_is_narrow_and_owned_in_place(self):
        operation, = yaml.safe_load((STAGE / 'central-ingress.patch.yaml').read_text())
        self.assertEqual((operation['op'], operation['path']), ('add', '/specs/-'))
        self.assertEqual(operation['value'], {
            'endpointSelector': {'matchLabels': {'app': 'central',
                                 'io.cilium.k8s.policy.serviceaccount': 'central'}},
            'ingress': [{'fromEndpoints': [{'matchLabels': {
                'io.kubernetes.pod.namespace': 'zabbix', 'app': 'zabbix-server',
                'io.cilium.k8s.policy.serviceaccount': 'zabbix-api-reader',
            }}], 'toPorts': [{'ports': [{'port': '8443', 'protocol': 'TCP'}]}]}],
        })
        for directory in ('infra/stackrox/foundation', 'infra/stackrox/flux', 'clusters/home',
                          'infra/zabbix', 'infra/zabbix-access'):
            for file in (ROOT / directory).rglob('kustomization.yaml'):
                text = file.read_text()
                for candidate in ('monitoring/zabbix', 'central-ingress.patch', 'coredns.patch',
                                  'policies/monitoring.yaml'):
                    self.assertNotIn(candidate, text, str(file))
        documents = list(yaml.safe_load_all((ROOT / 'infra/stackrox/foundation/network.yaml').read_text()))
        policy, = [doc for doc in documents if doc['metadata'] == {
            'name': 'stackrox', 'namespace': 'stackrox',
        }]
        matches = [spec for spec in policy['specs'] if 'zabbix' in yaml.safe_dump(spec)]
        self.assertEqual(matches, [operation['value']])
        self.assertEqual(sum('zabbix-api-reader' in yaml.safe_dump(doc) for doc in documents), 1)

    def test_private_dns_opt_in_preserves_search_and_startup_dependency(self):
        documents = list(yaml.safe_load_all((ROOT / 'infra/zabbix/server.yaml').read_text()))
        deployment, = [doc for doc in documents if doc['kind'] == 'Deployment']
        self.assertEqual(deployment['metadata']['name'], 'zabbix-server')
        pod = deployment['spec']['template']['spec']
        self.assertEqual(pod['serviceAccountName'], 'zabbix-api-reader')
        self.assertEqual(deployment['spec']['template']['metadata']['labels']['app'], 'zabbix-server')
        self.assertEqual(pod['dnsPolicy'], 'None')
        self.assertEqual(pod['dnsConfig'], {
            'nameservers': ['10.96.0.53'],
            'searches': ['zabbix.svc.cluster.local', 'svc.cluster.local', 'cluster.local'],
            'options': [{'name': 'ndots', 'value': '5'}],
        })
        self.assertNotIn('hostAliases', pod)
        self.assertFalse(pod.get('hostNetwork', False))
        flux = yaml.safe_load((ROOT / 'clusters/home/infrastructure/zabbix-kustomization.yaml').read_text())
        self.assertEqual(flux['metadata']['name'], 'zabbix')
        self.assertIn({'name': 'internal-dns'}, flux['spec']['dependsOn'])
        resolver = yaml.safe_load((ROOT / 'infra/internal-dns/foundation/networkpolicy.yaml').read_text())
        source = {'io.kubernetes.pod.namespace': 'zabbix', 'app': 'zabbix-server',
                  'io.cilium.k8s.policy.serviceaccount': 'zabbix-api-reader'}
        self.assertTrue(any(
            {'matchLabels': source} in ingress.get('fromEndpoints', [])
            and {'port': '53', 'protocol': 'UDP'} in ports['ports']
            and {'port': '53', 'protocol': 'TCP'} in ports['ports']
            for ingress in resolver['spec']['ingress'] for ports in ingress.get('toPorts', [])
        ))

    def test_dns_rewrite_changes_only_the_private_origin(self):
        name, namespace, baseline, candidate = yaml.safe_load((STAGE / 'coredns.patch.example.yaml').read_text())
        self.assertEqual((name['op'], name['path'], name['value']), ('test', '/metadata/name', 'coredns'))
        self.assertEqual((namespace['op'], namespace['path'], namespace['value']),
                         ('test', '/metadata/namespace', 'kube-system'))
        self.assertEqual((baseline['op'], baseline['path']), ('test', '/data/Corefile'))
        self.assertEqual((candidate['op'], candidate['path']), ('replace', '/data/Corefile'))
        rule = ('    rewrite stop name exact stackrox.internal.cooked.beer. '
                'central.stackrox.svc.cluster.local.\n')
        self.assertEqual(candidate['value'].count(rule), 1)
        self.assertEqual(candidate['value'].replace(rule, ''), baseline['value'])


if __name__ == '__main__':
    unittest.main()
