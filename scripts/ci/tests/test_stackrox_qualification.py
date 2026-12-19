"""Regression checks on the StackRox delivery inputs, without a cluster."""
from pathlib import Path
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
from check_production_graph import validate_cilium_policy_order
from kyverno_gate import render_kustomization


class StackRoxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stages = render_kustomization(ROOT, 'infra/stackrox/flux')
        cls.entries = [(ks, render_kustomization(ROOT, ks['spec']['path'])) for ks in stages]
        cls.objects = [doc for _, docs in cls.entries for doc in docs]
        cls.central = next(d for d in cls.objects if d['kind'] == 'Central')
        cls.secured = next(d for d in cls.objects if d['kind'] == 'SecuredCluster')
        cls.release = next(d['spec'] for d in cls.objects if d['kind'] == 'HelmRelease')

    def test_enrolled_delivery(self):
        root = ROOT / 'clusters/home'
        enrolled = yaml.safe_load((root / 'kustomization.yaml').read_text())['resources']
        self.assertEqual([r for r in enrolled if 'stackrox' in r],
                         ['../../infra/stackrox/flux/foundation.yaml',
                          '../../infra/stackrox/flux/operator.yaml',
                          '../../infra/stackrox/flux/certificates.yaml',
                          '../../infra/stackrox/flux/central.yaml',
                          '../../infra/stackrox/flux/secured-cluster.yaml'])
        for path in root.rglob('*.yaml'):
            if path != root / 'kustomization.yaml':
                self.assertNotIn('stackrox', path.read_text().lower(), str(path))
        foundation = next(docs for ks, docs in self.entries
                          if ks['metadata']['name'] == 'stackrox-foundation')
        namespaces = {d['metadata']['name']: d['metadata']['labels']
                      for d in foundation if d['kind'] == 'Namespace'}
        self.assertEqual(set(namespaces), {'stackrox', 'stackrox-operator'})
        prefix = 'pod-security.kubernetes.io/'
        for name, enforcement in [('stackrox', 'privileged'), ('stackrox-operator', 'restricted')]:
            self.assertEqual({k.removeprefix(prefix): v for k, v in namespaces[name].items()
                              if k.startswith(prefix)}, {
                'enforce': enforcement, 'audit': 'restricted', 'warn': 'restricted',
                'enforce-version': 'latest', 'audit-version': 'latest', 'warn-version': 'latest',
            })
        self.assertEqual({d['metadata']['name'] for d in foundation if d['kind'] == 'PolicyException'},
                         {'stackrox-readiness'})
        self.assertEqual({d['kind'] for d in foundation},
                         {'Namespace', 'NamespacedValidatingPolicy', 'PolicyException', 'CiliumNetworkPolicy'})
        enrollment_docs = next(docs for ks, docs in self.entries
                               if ks['metadata']['name'] == 'stackrox-secured-cluster')
        self.assertCountEqual([d['kind'] for d in enrollment_docs if d['kind'] != 'Secret'],
                              ['PolicyException', 'SecuredCluster'])
        secrets = [d for ks, docs in self.entries if ks['metadata']['name'] != 'stackrox-secured-cluster'
                   for d in docs if d['kind'] == 'Secret']
        self.assertCountEqual([(d['metadata']['namespace'], d['metadata']['name']) for d in secrets],
                              [('stackrox', 'stackrox-dns01'), ('stackrox', 'stackrox-admin')])
        for secret in secrets:
            key = {'stackrox-dns01': 'api-token', 'stackrox-admin': 'password'}[secret['metadata']['name']]
            self.assertEqual(set(secret.get('data', {})), {key})
            self.assertFalse(secret.get('stringData'))
            self.assertTrue(secret['data'][key].startswith('ENC[AES256_GCM,'),
                            'Credential must be SOPS encrypted')
            self.assertTrue(secret.get('sops', {}).get('age'), 'SOPS age metadata required')
        certificate_docs = next(docs for ks, docs in self.entries
                                if ks['metadata']['name'] == 'stackrox-certificates')
        self.assertEqual({d['kind'] for d in certificate_docs}, {'Secret', 'Issuer', 'Certificate'})
        central_docs = next(docs for ks, docs in self.entries
                            if ks['metadata']['name'] == 'stackrox-central')
        self.assertEqual({d['kind'] for d in central_docs}, {'Secret', 'Central'})
        self.assertEqual(validate_cilium_policy_order(self.entries), [])
        stages = {ks['metadata']['name']: ks['spec'] for ks, _ in self.entries}
        self.assertEqual(stages['stackrox-operator']['dependsOn'], [{'name': 'stackrox-foundation'}])
        self.assertEqual(stages['stackrox-secured-cluster']['dependsOn'], [{'name': 'stackrox-central'}])
        self.assertEqual({d['name'] for d in stages['stackrox-central']['dependsOn']},
                         {'stackrox-operator', 'stackrox-certificates'})
        for name, spec in stages.items():
            enrollment = name == 'stackrox-secured-cluster'
            self.assertEqual(spec['prune'], enrollment)
            self.assertEqual(spec['deletionPolicy'], 'WaitForTermination' if enrollment else 'Orphan')
            self.assertTrue(spec['healthChecks'])
        for stage in ('certificates', 'central', 'secured-cluster'):
            self.assertEqual(stages['stackrox-' + stage]['decryption'],
                             {'provider': 'sops', 'secretRef': {'name': 'sops-age'}})

    def test_registration_credential(self):
        enrollment_docs = next(docs for ks, docs in self.entries
                               if ks['metadata']['name'] == 'stackrox-secured-cluster')
        secrets = [d for d in enrollment_docs if d['kind'] == 'Secret']
        self.assertCountEqual([(d['metadata'].get('namespace'), d['metadata']['name']) for d in secrets],
                              [('stackrox', 'cluster-registration-secret')],
                              'Add the owner-generated SOPS Secret to the SecuredCluster stage')
        secret, = secrets
        self.assertEqual(set(secret.get('data', {})), {'crs'})
        self.assertNotIn('stringData', secret)
        self.assertTrue(secret['data']['crs'].startswith('ENC[AES256_GCM,'),
                        'Registration credential must be SOPS encrypted')
        admin = next(d for d in self.objects if d['kind'] == 'Secret' and d['metadata']['name'] == 'stackrox-admin')
        self.assertEqual({entry['recipient'] for entry in secret.get('sops', {}).get('age', [])},
                         {entry['recipient'] for entry in admin['sops']['age']})

    def test_console_route_and_network_scope(self):
        config = yaml.safe_load((ROOT / 'infra/cloudflared/config.yaml').read_text())
        routes = config['ingress']
        self.assertEqual(routes[-1], {'service': 'http_status:404'})
        self.assertEqual([r for r in routes if r.get('hostname') == 'stackrox.cooked.beer'], [{
            'hostname': 'stackrox.cooked.beer',
            'service': 'https://central.stackrox.svc.cluster.local:443',
            'originRequest': {
                'originServerName': 'stackrox.internal.cooked.beer',
                'httpHostHeader': 'stackrox.cooked.beer',
                'noTLSVerify': False,
            },
        }])
        policy = yaml.safe_load((ROOT / 'infra/cloudflared/networkpolicies.yaml').read_text())
        rules = [r for r in policy['spec']['egress']
                 if any(t.get('namespaceSelector', {}).get('matchLabels', {}).get(
                     'kubernetes.io/metadata.name') == 'stackrox' for t in r.get('to', []))]
        self.assertEqual(rules, [{
            'to': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'stackrox'}},
                    'podSelector': {'matchLabels': {'app': 'central'}}}],
            'ports': [{'port': 8443, 'protocol': 'TCP'}],
        }])
        central_policy = next(d for d in self.objects if d['kind'] == 'CiliumNetworkPolicy'
                              and d['metadata']['name'] == 'stackrox')
        rules = [r for r in central_policy['specs']
                 if any(t.get('matchLabels', {}).get('io.kubernetes.pod.namespace') == 'cloudflared'
                        for i in r.get('ingress', []) for t in i.get('fromEndpoints', []))]
        self.assertEqual(rules, [{
            'endpointSelector': {'matchLabels': {
                'app': 'central', 'io.cilium.k8s.policy.serviceaccount': 'central'}},
            'ingress': [{'fromEndpoints': [{'matchLabels': {
                'io.kubernetes.pod.namespace': 'cloudflared', 'app': 'cloudflared'}}],
                'toPorts': [{'ports': [{'port': '8443', 'protocol': 'TCP'}]}]}],
        }])
        self.assertFalse(any(d['metadata']['name'] == 'stackrox-console' for d in self.objects))

    def test_api_issuer_egress_is_exact(self):
        policy = next(d for d in self.objects if d['kind'] == 'CiliumNetworkPolicy'
                      and d['metadata']['name'] == 'stackrox')
        cidr_rules = [s for s in policy['specs']
                      if any('toCIDR' in e or 'toCIDRSet' in e for e in s.get('egress', []))]
        self.assertEqual(cidr_rules, [{
            'endpointSelector': {'matchLabels': {
                'app': 'central', 'io.cilium.k8s.policy.serviceaccount': 'central'}},
            'egress': [{'toCIDR': ['192.168.1.199/32'],
                        'toPorts': [{'ports': [{'port': '6443', 'protocol': 'TCP'}]}]}],
        }])

    def test_detection_only(self):
        c, s = self.central['spec'], self.secured['spec']
        self.assertEqual(self.central['metadata']['namespace'], self.secured['metadata']['namespace'])
        self.assertTrue(all(not x['enabled'] for x in c['central']['exposure'].values()))
        self.assertEqual(s['clusterName'], 'cooked-k8s')
        self.assertEqual(s['admissionControl']['enforcement'], 'Disabled')
        self.assertEqual(s['admissionControl']['failurePolicy'], 'Ignore')
        self.assertEqual(s['scannerV4'], {'scannerComponent': 'AutoSense'})
        self.assertEqual(s['perNode']['collector']['collection'], 'CORE_BPF')
        self.assertEqual(s['perNode']['taintToleration'], 'TolerateTaints')
        self.assertEqual(s['perNode']['fileActivityMonitoring']['mode'], 'Disabled')
        for spec in (c, s):
            self.assertEqual(spec['network']['policies'], 'Disabled')
        roles = {o['name']: yaml.safe_load(o['patches'][0]['value'])
                 for o in s['overlays'] if o['kind'] == 'ClusterRole'}
        for name in ('edit-workloads', 'edit-compliance', 'update-namespaces'):
            self.assertEqual(roles['stackrox:' + name], [])
        self.assertEqual(roles['stackrox:network-policies'][0]['verbs'], ['get', 'list', 'watch'])

    def test_pins_and_exceptions(self):
        self.assertEqual(self.release['chart']['spec']['version'], '5.0.1')
        manager = self.release['values']['manager']
        images = [v for k, v in manager['envOverrides'].items() if k.startswith('RELATED_IMAGE_')]
        self.assertEqual(len(images), 5)
        for image in images + [manager['image']['repository']]:
            self.assertRegex(image, r'^quay\.io/stackrox-io/[a-z0-9-]+@sha256:[a-f0-9]{64}$')
        patch = self.release['postRenderers'][0]['kustomize']['patches'][0]
        self.assertEqual(patch['target']['name'], 'stackrox-operator-manager-role')
        rules = yaml.safe_load(patch['patch'])[1]['value']
        for rule in rules:
            self.assertFalse(set(rule['verbs']) & {'*', 'bind', 'escalate'})
            self.assertNotIn('*', rule['resources'])
        exception_docs = [d for d in self.objects if d['kind'] == 'PolicyException']
        self.assertCountEqual([d['metadata']['name'] for d in exception_docs],
                              ['stackrox-readiness', 'stackrox-collector-runtime'])
        collector = next(d for d in exception_docs if d['metadata']['name'] == 'stackrox-collector-runtime')
        reviewed = yaml.safe_load((ROOT / 'infra/stackrox/foundation/collector-exception.yaml').read_text())
        self.assertEqual(collector['metadata'], reviewed['metadata'])
        condition, = collector['spec']['matchConditions']
        reviewed_condition, = reviewed['spec']['matchConditions']
        self.assertEqual(condition['name'], reviewed_condition['name'])
        # Kustomize can insert a blank line in the folded CEL scalar.
        self.assertEqual([line for line in condition['expression'].splitlines() if line.strip()],
                         reviewed_condition['expression'].splitlines())
        exceptions = [d['spec'] for d in exception_docs]
        self.assertEqual({r['name'] for e in exceptions for r in e['policyRefs']},
                         {'platform-pod-standards-require-probes', 'platform-pod-standards-require-runtime-hardening'})
        for e in exceptions:
            self.assertIn("request.namespace == 'stackrox'", e['matchConditions'][0]['expression'])
        guard = next(d['spec'] for d in self.objects if d['kind'] == 'NamespacedValidatingPolicy')
        self.assertEqual(guard['validationActions'], ['Deny'])
        self.assertEqual(guard['failurePolicy'], 'Fail')
        self.assertEqual(guard['evaluation'], {
            'admission': {'enabled': True}, 'background': {'enabled': False},
        })
        for image in ('MAIN', 'CENTRAL_DB', 'SCANNER_V4', 'SCANNER_V4_DB'):
            self.assertIn(manager['envOverrides']['RELATED_IMAGE_' + image], str(guard['validations']))
        self.assertEqual(collector['spec']['policyRefs'], [{
            'name': 'platform-pod-standards-require-runtime-hardening', 'kind': 'ValidatingPolicy',
        }])

    def test_eight_node_render_budget(self):
        c, s = self.central['spec'], self.secured['spec']
        for name in ('indexer', 'matcher'):
            self.assertEqual(c['scannerV4'][name]['scaling'], {'autoScaling': 'Disabled', 'replicas': 1})
        self.assertEqual(s['admissionControl']['replicas'], 1)
        self.assertNotIn('kustomize.toolkit.fluxcd.io/prune', self.secured['metadata'].get('annotations', {}))
        parts = [self.release['values']['manager'], c['central'], c['central']['db'], c['centralWorker'],
                 c['configAsCode'], c['scannerV4']['indexer'], c['scannerV4']['matcher'], c['scannerV4']['db'],
                 s['sensor'], s['admissionControl']]
        # 5.0.1 renders no separate node-inventory container. Init containers
        # fit within their pod's regular sum. Both databases add cert-watcher.
        parts.extend([s['perNode']['collector'], s['perNode']['compliance']] * 8)
        for mode, cpu, memory, expected in [('requests', 10, 16, (6430, 21480)),
                                            ('limits', 250, 32, (23700, 44864))]:
            totals = [2 * cpu, 2 * memory]
            for part in parts:
                r = part['resources'][mode]
                totals[0] += int(r['cpu'].removesuffix('m'))
                totals[1] += int(r['memory'][:-2]) * (1024 if r['memory'].endswith('Gi') else 1)
            self.assertEqual(tuple(totals), expected)
        db, scanner = [x['db']['persistence']['persistentVolumeClaim'] for x in (c['central'], c['scannerV4'])]
        self.assertEqual([db['storageClassName'], scanner['storageClassName']], ['longhorn'] * 2)
        # The operator also creates central-db-backup at twice the main size.
        self.assertEqual([db['size'], scanner['size']], ['20Gi', '50Gi'])
        self.assertEqual(3 * int(db['size'].removesuffix('Gi')) + int(scanner['size'].removesuffix('Gi')), 110)
