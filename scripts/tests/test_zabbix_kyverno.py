"""Contracts between the native Kyverno profile and its production sources."""
from pathlib import Path
import sys
import unittest
import uuid

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/zabbix'))
import build_kyverno_profile as profile


class KyvernoProfileTests(unittest.TestCase):
    def setUp(self):
        self.data = profile.build()['zabbix_export']
        self.template, = self.data['templates']
        self.rule, = self.template['discovery_rules']

    def test_additive_deterministic_native_export(self):
        generated = {'zabbix_export': self.data}
        self.assertEqual(profile.build(), generated)
        self.assertEqual(yaml.safe_load(profile.serialize(generated)), generated)
        self.assertEqual(self.data['version'], '8.0')
        self.assertEqual(self.template['template'], 'Homelab Security - Kyverno')
        for obj in [*self.data['template_groups'], self.template, *self.template['items'],
                    self.rule, *self.rule['item_prototypes'], *self.data['triggers']]:
            self.assertEqual(uuid.UUID(obj['uuid']).version, 4)
            if 'key' in obj:
                self.assertTrue(obj['key'].startswith(profile.PREFIX))
        self.assertNotIn('templates', self.template)
        self.assertNotIn('host_prototypes', self.rule)

    def test_sources_reuse_tls_ksm_and_only_scrape_pod_addresses(self):
        ksm = next(item for item in self.template['items'] if item['type'] == 'HTTP_AGENT')
        pod = next(item for item in self.rule['item_prototypes'] if item['type'] == 'HTTP_AGENT')
        self.assertEqual([ksm['verify_peer'], ksm['verify_host']], ['YES', 'YES'])
        self.assertEqual(pod['url'], 'http://{#IP}:8000/metrics')
        self.assertIn('{#UID},{#IP}', pod['key'])
        for item in (ksm, pod):
            self.assertEqual(item['delay'], '1m')
            self.assertEqual(item['follow_redirects'], 'NO')
            self.assertEqual(item['status_codes'], '200')
            self.assertEqual([s['type'] for s in item['preprocessing']],
                             ['JAVASCRIPT', 'PROMETHEUS_TO_JSON', 'JAVASCRIPT'])
            self.assertEqual(item['preprocessing'][1]['error_handler'], 'CUSTOM_ERROR')
            self.assertNotIn('headers', item)
        collectors = list(yaml.safe_load_all((ROOT / 'infra/zabbix/kubernetes/collectors.yaml').read_text()))[1]
        query_resources = set(ksm['query_fields'][0]['value'].split(','))
        self.assertEqual(query_resources, {'pods', 'replicasets', 'deployments', 'cronjobs'})
        self.assertLessEqual(query_resources, set(collectors['spec']['values']['collectors']))
        cilium = yaml.safe_load((ROOT / 'infra/cilium/helmrelease.yaml').read_text())
        pool = cilium['spec']['values']['ipam']['operator']['clusterPoolIPv4PodCIDRList']
        self.assertEqual(pool, ['10.245.0.0/16'])
        self.assertIn(r'^10\.245', ksm['preprocessing'][-1]['parameters'][0])
        kyverno = yaml.safe_load((ROOT / 'infra/kyverno/helmrelease.yaml').read_text())
        self.assertEqual(kyverno['metadata']['name'], 'kyverno')
        self.assertEqual(kyverno['metadata']['namespace'], 'kyverno')
        self.assertEqual(kyverno['spec']['chart']['spec']['version'], '3.10.0')
        self.assertEqual(kyverno['spec']['values']['admissionController']['replicas'],
                         int(profile.MACROS['MIN.REPLICAS'][0]))

    def test_topology_and_retention_bound_cardinality(self):
        self.assertEqual(self.rule['master_item']['key'], profile.STATE)
        self.assertEqual(self.rule['enabled_lifetime_type'], 'DISABLE_IMMEDIATELY')
        self.assertEqual(self.rule['lifetime'], '1d')
        self.assertEqual(len(self.rule['item_prototypes']), 17)
        self.assertEqual(len(self.template['items']), 11)
        self.assertEqual({p['lld_macro'] for p in self.rule['lld_macro_paths']},
                         {'{#UID}', '{#IP}', '{#POD}', '{#CREATED}'})
        for item in self.rule['item_prototypes']:
            self.assertIn(profile.LLD, item['key'])
            self.assertEqual(item['trends'], '0')
        self.assertFalse(any(p.get('error_handler') == 'CUSTOM_VALUE' for item in self.rule['item_prototypes']
                             for p in item.get('preprocessing', [])))

    def test_cronjob_durable_state_matches_assurance_manifest(self):
        documents = list(yaml.safe_load_all((ROOT / 'infra/kyverno/automation/policy-assurance.yaml').read_text()))
        cron, = [d for d in documents if d['kind'] == 'CronJob']
        self.assertEqual(cron['metadata']['namespace'], 'kyverno')
        self.assertEqual(cron['spec']['schedule'], '25 * * * *')
        self.assertEqual(cron['spec']['timeZone'], 'Etc/UTC')
        self.assertGreater(int(profile.MACROS['ASSURANCE.RUN.GRACE'][0]),
                           cron['spec']['jobTemplate']['spec']['activeDeadlineSeconds'])
        ksm = self.template['items'][0]
        self.assertIn(cron['metadata']['name'], ksm['preprocessing'][-1]['parameters'][0])
        self.assertIn('kube_cronjob_status_last_successful_time', str(ksm))
        self.assertNotIn('kube_job_status', str(self.data))

    def test_problems_require_fresh_evidence_for_recovery(self):
        source, coverage, assurance = self.data['triggers']
        for trigger in self.data['triggers']:
            self.assertEqual(trigger['recovery_mode'], 'RECOVERY_EXPRESSION')
            self.assertIn('lastclock(', trigger['recovery_expression'])
            self.assertIn(',#3)', trigger['recovery_expression'])
            self.assertIn('nodata(', trigger['expression'])
        for trigger in (coverage, assurance):
            self.assertIn(profile.recent(profile.STATE, profile.NAME), trigger['expression'])
            self.assertEqual(trigger['dependencies'], [{
                field: source[field] for field in ('name', 'expression', 'recovery_expression')
            }])
        self.assertIn('changecount(', coverage['recovery_expression'])
        self.assertIn('assurance.success', assurance['recovery_expression'])
        self.assertIn('assurance.scheduled', assurance['recovery_expression'])
        self.assertNotIn('denied', str(self.data['triggers']))
        self.assertNotIn('CHANGE_PER_SECOND', str(self.data))
        self.assertIn("interval: 'unknown'", str(self.rule))
