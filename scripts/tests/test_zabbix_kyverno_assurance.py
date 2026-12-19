"""Exercise the staged assurance publisher, its overlay and the export contract."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
STAGE = ROOT / 'infra/kyverno/assurance-zabbix'
sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
import build_kyverno_assurance_profile as profile

spec = importlib.util.spec_from_file_location('publish', STAGE / 'publish.py')
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)


class AssurancePublisherTest(unittest.TestCase):
    def test_projection_keeps_only_the_schema(self):
        counts = dict.fromkeys(publish.COUNTS, 0) | {'exceptionDue': 2}
        snapshot = publish.envelope(json.dumps({'status': 'warning', **counts}), 0, 1768521600)
        self.assertEqual(snapshot, {'schemaVersion': 1, 'observedAt': 1768521600,
                                    'status': 'warning', 'counts': counts})
        self.assertEqual(set(profile.COUNTS), set(counts))
        self.assertLess(len(json.dumps(snapshot, separators=(',', ':'))), 512)

    def test_unrecognized_or_incomplete_results_do_not_supply_zeroes(self):
        clean = dict.fromkeys(publish.COUNTS, 0) | {'status': 'ok'}
        for case, code in ((clean | {'reason': 'sensitive synthetic marker'}, 0),
                           (clean | {'exceptionExpired': True}, 0),
                           (clean | {'exceptionExpired': -1}, 0),
                           (clean | {'exceptionExpired': 100001}, 0),
                           (clean, 1), ({'status': 'unknown'}, 1), ([], 0)):
            with self.subTest(case=case, code=code):
                snapshot = publish.envelope(json.dumps(case), code, 1768521600)
                self.assertEqual(snapshot['status'], 'unknown')
                self.assertIsNone(snapshot['counts'])

    def test_process_exit_and_evidence_survive_spool_failure(self):
        result = dict.fromkeys(publish.COUNTS, 0) | {'status': 'failed', 'exceptionExpired': 1}
        payload = json.dumps(result)
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            script = work / 'assurance.py'
            script.write_text(f'print({payload!r})\nraise SystemExit(1)\n')
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(publish.main(script, work / 'missing/snapshot'), 1)
            self.assertEqual(stdout.getvalue().splitlines(),
                             [payload, '{"assuranceExport":"unavailable"}'])
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(publish.main(script, work / 'snapshot'), 1)
            self.assertEqual(stdout.getvalue(), payload + '\n')
            self.assertEqual(json.loads((work / 'snapshot').read_text())['counts']['exceptionExpired'], 1)
            self.assertFalse((work / 'snapshot.pending').exists())

    def test_unknown_exit_remains_a_failure_with_no_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            script = work / 'assurance.py'
            report = '{"status":"unknown","phase":"policy_inventory"}'
            script.write_text(f'print({report!r})\nraise SystemExit(1)\n')
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(publish.main(script, work / 'snapshot'), 1)
            self.assertEqual(stdout.getvalue().strip(), report)
            self.assertIsNone(json.loads((work / 'snapshot').read_text())['counts'])


class AssuranceProfileTest(unittest.TestCase):
    def test_profile_is_additive_and_credentials_are_host_local(self):
        data = profile.build()['zabbix_export']
        template, = data['templates']
        self.assertEqual(template['template'], profile.NAME)
        self.assertNotIn('hosts', data)
        self.assertEqual(len(template['items']), 9)
        master, *dependents = template['items']
        self.assertEqual((master['type'], master['allowed_hosts']), ('TRAP', profile.SOURCE))
        self.assertTrue(all(item['master_item']['key'] == master['key'] for item in dependents))
        self.assertEqual(len(data['triggers']), 8)
        self.assertTrue(all(trigger['recovery_mode'] == 'RECOVERY_EXPRESSION' for trigger in data['triggers']))
        self.assertIn('127.0.0.1,::1', [macro['value'] for macro in template['macros']])
        sender = (STAGE / 'send.sh').read_text()
        self.assertIn(profile.HOST, sender)
        self.assertIn(master['key'], sender)

    def test_overlay_preserves_authority_and_limits_secret_mounts(self):
        source = yaml.safe_load((STAGE / 'kustomization.yaml').read_text())
        self.assertEqual(source['resources'], ['../automation', 'connectivity.yaml'])
        self.assertEqual(source['patches'], [{'path': 'cronjob.yaml'}])
        candidate = yaml.safe_load((STAGE / 'cronjob.yaml').read_text())
        self.assertEqual(candidate['metadata'], {'name': 'kyverno-policy-assurance', 'namespace': 'kyverno'})
        self.assertEqual(set(candidate['spec']), {'jobTemplate'})
        self.assertEqual(set(candidate['spec']['jobTemplate']['spec']), {'template'})
        pod = candidate['spec']['jobTemplate']['spec']['template']['spec']
        self.assertNotIn('serviceAccountName', pod)
        self.assertFalse(pod['automountServiceAccountToken'])
        collector, sender = pod['containers']
        self.assertEqual(collector['name'], 'assurance')
        self.assertEqual(sender['name'], 'sender')
        self.assertNotIn('image', collector)
        self.assertNotIn('assurance-sender', {volume['name'] for volume in collector['volumeMounts']})
        self.assertNotIn('assurance-api', {volume['name'] for volume in sender['volumeMounts']})
        self.assertTrue(all(volume['readOnly'] for volume in sender['volumeMounts']))
        credential = next(volume['secret'] for volume in pod['volumes'] if volume['name'] == 'assurance-sender')
        self.assertTrue(credential['optional'])
        production = yaml.safe_load((ROOT / 'infra/kyverno-policies/kustomization.yaml').read_text())
        self.assertNotIn('../kyverno/automation', production['resources'])
        self.assertIn('../kyverno/assurance-zabbix', production['resources'])
        self.assertIn('../../secrets/kyverno-policy-assurance-zabbix.enc.yaml', production['resources'])
        flux = yaml.safe_load((ROOT / 'clusters/home/infrastructure/kyverno-policies-kustomization.yaml').read_text())
        self.assertEqual(flux['spec']['decryption'], {'provider': 'sops', 'secretRef': {'name': 'sops-age'}})
        self.assertIn({'name': 'cilium'}, flux['spec']['dependsOn'])


if __name__ == '__main__':
    unittest.main()
