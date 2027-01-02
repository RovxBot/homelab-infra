"""Preserve native Gatus detection, recovery and probe connectivity."""
from pathlib import Path
import unittest

import yaml
from scripts.ci.image_reference import release_tag


ROOT = Path(__file__).resolve().parents[2]


class GatusAlertConfigTests(unittest.TestCase):
    def test_segmentation_keeps_probe_targets_and_host_ingress(self):
        spec = yaml.safe_load((ROOT / 'infra/observability/policies/gatus.yaml').read_text())['spec']
        self.assertEqual(spec['endpointSelector']['matchLabels'], {
            'app.kubernetes.io/instance': 'gatus', 'app.kubernetes.io/name': 'gatus',
        })
        self.assertEqual(spec['ingress'], [{
            'fromEntities': ['host'],
            'toPorts': [{'ports': [{'port': '8080', 'protocol': 'TCP'}]}],
        }])
        peers = {
            (tuple(sorted(peer['matchLabels'].items())), port['port'])
            for rule in spec['egress'] for peer in rule.get('toEndpoints', [])
            for group in rule['toPorts'] for port in group['ports'] if port['protocol'] == 'TCP'
        }
        namespace = 'io.kubernetes.pod.namespace'
        for ns, app, port in (('homepage', 'homepage-assets', '8080'),
                              ('longhorn-system', 'longhorn-ui', '8000'),
                              ('koito', 'koito', '4110'),
                              ('wotlk', 'wotlk-worldserver', '7878')):
            self.assertIn((tuple(sorted({namespace: ns, 'app': app}.items())), port), peers)
        webhook = {
            namespace: 'cert-manager', 'app.kubernetes.io/component': 'webhook',
            'app.kubernetes.io/instance': 'cert-manager', 'app.kubernetes.io/name': 'webhook',
        }
        self.assertIn((tuple(sorted(webhook.items())), '10250'), peers)
        node_rules = [rule for rule in spec['egress'] if 'toEntities' in rule]
        self.assertEqual(node_rules, [{
            'toEntities': ['host', 'remote-node'],
            'toPorts': [{'ports': [{'port': port, 'protocol': 'TCP'} for port in ('3724', '8085', '8095', '8123')]}],
        }])
        external = [rule for rule in spec['egress'] if 'toCIDR' in rule]
        self.assertEqual(len(external), 2)
        self.assertIn('168.138.2.24/32', external[0]['toCIDR'])
        for rule in external:
            self.assertEqual(rule['toPorts'], [{'ports': [{'port': '443', 'protocol': 'TCP'}]}])
            self.assertNotIn('0.0.0.0/0', rule['toCIDR'])

    def test_only_cluster_health_overrides_recovery_and_preserves_detection(self):
        release = yaml.safe_load((ROOT / 'infra/observability/gatus-helmrelease.yaml').read_text())
        values = release['spec']['values']
        # Native GitHub alert/recovery behavior was qualified on 5.34.0.
        release_tag(values['image']['tag'], minimum=(5, 34, 0), release_line=(5,))
        self.assertRegex(values['image']['sha'], r'^[a-f0-9]{64}$')
        config = values['config']
        defaults = config['alerting']['github']['default-alert']
        self.assertEqual(defaults['failure-threshold'], 3)
        self.assertEqual(defaults['success-threshold'], 2)
        self.assertIs(defaults['send-on-resolved'], True)
        for endpoint in config['endpoints']:
            with self.subTest(endpoint=endpoint['name']):
                if endpoint['name'] == 'cluster-health' and endpoint['group'] == 'cluster':
                    self.assertEqual(endpoint['interval'], '1m')
                    self.assertEqual(endpoint['conditions'], ['[STATUS] == 200', '[BODY].status == healthy'])
                    self.assertEqual(endpoint['alerts'], [{'type': 'github', 'failure-threshold': 3,
                                                         'success-threshold': 20, 'send-on-resolved': True}])
                elif endpoint['name'] in (
                    'security-collector-process', 'security-collector-sources',
                    'kyverno-policy-assurance', 'memos', 'birdnet-go',
                ):
                    self.assertEqual(endpoint['alerts'], [])
                else:
                    self.assertEqual(endpoint['alerts'], [{'type': 'github'}])
        self.assertEqual(config['storage'], {'type': 'sqlite', 'path': '/data/data.db'})

    def test_kyverno_controller_health_endpoint(self):
        release = yaml.safe_load((ROOT / 'infra/observability/gatus-helmrelease.yaml').read_text())
        endpoint, = [ep for ep in release['spec']['values']['config']['endpoints'] if ep['name'] == 'kyverno-controller-health']
        self.assertEqual(endpoint, {'name':'kyverno-controller-health','group':'cluster',
            'url':'http://pod-report.homepage.svc.cluster.local:80/security-reporting-health.json',
            'interval':'1m','conditions':['[STATUS] == 200','[BODY].kyvernoControllers == healthy'],
            'alerts':[{'type':'github'}]})

    def test_kyverno_assurance_has_independent_health_condition(self):
        release = yaml.safe_load((ROOT / 'infra/observability/gatus-helmrelease.yaml').read_text())
        endpoint, = [ep for ep in release['spec']['values']['config']['endpoints'] if ep['name'] == 'kyverno-policy-assurance']
        self.assertEqual(endpoint, {'name':'kyverno-policy-assurance','group':'cluster',
            'url':'http://pod-report.homepage.svc.cluster.local:80/security-reporting-health.json',
            'interval':'1m','conditions':['[STATUS] == 200','[BODY].kyvernoAssurance == healthy'],
            'alerts':[]})

    def test_retired_endpoints_absent(self):
        release = yaml.safe_load((ROOT / 'infra/observability/gatus-helmrelease.yaml').read_text())
        endpoints = {f"alert(gatus): {ep['group']}/{ep['name']}" for ep in release['spec']['values']['config']['endpoints']}
        retired = {'alert(gatus): cluster/' + name for name in (
            'security-receiver-transport', 'kubescape-assessments', 'security-reporting',
            'security-cve-reporting', 'security-receiver-capacity', 'security-policy-reporting')}
        self.assertFalse(retired & endpoints)

if __name__ == '__main__':
    unittest.main()
