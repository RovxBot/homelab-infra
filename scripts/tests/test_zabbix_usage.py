"""Usage semantics, permission boundaries and additive native import contracts."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_zabbix_access as access

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
sys.path.insert(0, str(ROOT / 'scripts/tests/fixtures/zabbix'))
import build_usage_template as usage
import usage_cases
import qualify_usage_sources as sources


class UsageContract(unittest.TestCase):
    def test_read_only_preflight_withholds_authentication_diagnostics(self):
        with patch.object(sources.subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 1, stdout=b'', stderr=b'disposable-sensitive-auth-material')) as run:
            with self.assertRaisesRegex(RuntimeError, '^Read-only Kubernetes preflight unavailable; diagnostics withheld$'):
                sources.preflight()
        self.assertEqual(run.call_args.args[0], ['kubectl', '--request-timeout=8s', 'get', '--raw', '/api/v1/nodes?limit=500'])

    def test_quantity_and_controller_inventory_preflight(self):
        self.assertEqual(sources.quantity('250000000n'), sources.quantity('250m'))
        self.assertEqual(sources.quantity('1Gi'), 1024 ** 3)
        self.assertEqual(sources.quantity('1e6'), 1000000)
        with self.assertRaises(ValueError):
            sources.quantity('-1')
        snapshot = usage_cases.snapshot()
        self.assertEqual(sources.workload_counts(snapshot['pods']['items'],
            snapshot['replicasets']['items'], snapshot['jobs']['items']), 2)

    def test_physical_quantities_and_failure_semantics(self):
        # CI's Node executes the exact preprocessing source. The disposable
        # runner repeats these cases in Zabbix's native Duktape engine.
        script = (ROOT / 'scripts/tests/fixtures/zabbix/normalise_usage.js').read_text()
        for name, value, expected in usage_cases.cases():
            with self.subTest(case=name):
                result = subprocess.run(['node', '-e',
                    'const fs=require("fs");const x=JSON.parse(fs.readFileSync(0,"utf8"));'
                    'try{process.stdout.write(new Function("value",x.script)(JSON.stringify(x.value)))}'
                    'catch(e){process.exitCode=1}'], input=json.dumps({'script': script, 'value': value}),
                    text=True, capture_output=True, timeout=10)
                if expected is None:
                    self.assertNotEqual(result.returncode, 0)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    usage_cases.verify(json.loads(result.stdout), expected)

    def test_additive_identity_retention_and_gaps(self):
        template = usage.build()['zabbix_export']['templates'][0]
        self.assertEqual(template['template'], usage.NAME)
        self.assertEqual(usage.build(), usage.build())
        self.assertEqual(template['items'][0]['history'], '0')
        for rule in template['discovery_rules']:
            self.assertEqual(rule['enabled_lifetime_type'], 'DISABLE_IMMEDIATELY')
            for item in rule['item_prototypes']:
                self.assertEqual(item['preprocessing'][0]['error_handler'], 'DISCARD_VALUE')
        widgets = template['dashboards'][0]['pages'][0]['widgets']
        self.assertTrue(all(any(f['name'] == 'ds.0.missingdatafunc' and f['value'] == '0'
                                for f in w['fields']) for w in widgets))


@unittest.skipUnless(any(os.environ.get(k) for k in access.NATIVE_FIXTURE_ENV),
                     'Opt-in: disposable native 8.0.0 fixture only')
class NativeUsageImport(unittest.TestCase):
    def call(self, method, params, token=None):
        return access.NativeAccessContract.call(self, method, params, token)

    def test_additive_template_import_and_reimport(self):
        self.url, username, password = access.native_fixture_config(os.environ)
        token = self.call('user.login', {'username': username, 'password': password})
        rules = {k: {'createMissing': True, 'updateExisting': True} for k in
                 ['template_groups', 'templates', 'items', 'discoveryRules', 'triggers', 'templateDashboards']}
        ids = []
        for _ in range(2):
            self.assertTrue(self.call('configuration.import', {'format': 'yaml', 'rules': rules,
                'source': usage.serialize(usage.build())}, token))
            template = self.call('template.get', {'filter': {'host': usage.NAME}, 'output': ['templateid'],
                                                'selectDashboards': 'extend'}, token)[0]
            self.assertEqual(len(template['dashboards']), 1)
            ids.append(self.call('item.get', {'hostids': [template['templateid']],
                'output': ['itemid', 'key_'], 'sortfield': 'key_'}, token))
        self.assertEqual(ids[0], ids[1])
