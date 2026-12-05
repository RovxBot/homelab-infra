"""Guard Immich and Invoice Ninja policy contracts before Cilium activation."""

from ipaddress import ip_network
from pathlib import Path
import unittest
from urllib.parse import urlsplit

import yaml


ROOT = Path(__file__).resolve().parents[2]
BACKENDS = {
    'immich': {'immich-postgres': 5432, 'immich-redis': 6379, 'immich-machine-learning': 3003},
    'invoiceninja': {'invoiceninja-mysql': 3306, 'invoiceninja-redis': 6379},
}
FRONTENDS = {
    'immich': ('immich-server', 'server.yaml', 'immich-server', 2283, 2283),
    'invoiceninja': ('invoiceninja', 'service.yaml', 'invoice-ninja', 80, 8080),
}


def documents(path):
    return [doc for doc in yaml.safe_load_all((ROOT / path).read_text()) if doc]


def pod_peer(labels, namespace=None):
    peer = {'podSelector': {'matchLabels': labels}}
    if namespace is not None:
        peer['namespaceSelector'] = {'matchLabels': {'kubernetes.io/metadata.name': namespace}}
    return peer


def tcp_rule(direction, port, *peers):
    return {direction: list(peers), 'ports': [{'port': port, 'protocol': 'TCP'}]}


GATUS = pod_peer({'app.kubernetes.io/instance': 'gatus', 'app.kubernetes.io/name': 'gatus'}, 'monitoring')
DNS = tcp_rule('to', 53, pod_peer({'k8s-app': 'kube-dns'}, 'kube-system'))
DNS['ports'].append({'port': 53, 'protocol': 'UDP'})


class ApplicationNetworkPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policies = {
            app: {doc['metadata']['name']: doc['spec']
                  for doc in documents(f'apps/{app}/networkpolicies.yaml')}
            for app in FRONTENDS
        }
        values = documents('infra/observability/gatus-helmrelease.yaml')[0]['spec']['values']
        cls.endpoints = {endpoint['name']: urlsplit(endpoint['url'])
                         for endpoint in values['config']['endpoints']}

    def assert_service_contract(self, namespace, filename, app, check, service_port, pod_port):
        directory = ROOT / 'apps' / namespace
        service, = [doc['spec'] for doc in documents(directory / filename) if doc['kind'] == 'Service']
        self.assertEqual(service['selector'], {'app': app})
        definitions = [doc for path in directory.glob('*.yaml') if path.name != 'kustomization.yaml'
                       for doc in documents(path) if doc['kind'] == 'Deployment']
        deployment, = [doc['spec']['template'] for doc in definitions if doc['metadata']['name'] == app]
        self.assertEqual(deployment['metadata']['labels']['app'], app)
        ports = [port for container in deployment['spec']['containers'] for port in container['ports']]
        incoming, = service['ports']
        target, = [port['containerPort'] for port in ports
                   if incoming['targetPort'] in (port.get('name'), port['containerPort'])]
        self.assertEqual((incoming['port'], target), (service_port, pod_port))
        endpoint = self.endpoints[check]
        self.assertEqual((endpoint.hostname, endpoint.port),
                         (f'{app}.{namespace}.svc.cluster.local', service_port))
        return service

    def test_backends_accept_only_local_app_and_gatus_on_service_port(self):
        for namespace, backends in BACKENDS.items():
            app = FRONTENDS[namespace][0]
            for backend, port in backends.items():
                with self.subTest(backend=backend):
                    component = backend.removeprefix(f'{namespace}-')
                    self.assert_service_contract(namespace, f'{component}.yaml', backend, backend, port, port)
                    spec = self.policies[namespace][f'{backend}-ingress']
                    expected = {
                        'podSelector': {'matchLabels': {'app': backend}},
                        'policyTypes': ['Ingress'],
                        'ingress': [tcp_rule('from', port, pod_peer({'app': app}), GATUS)],
                    }
                    if backend != 'immich-machine-learning':
                        expected['policyTypes'].append('Egress')
                        expected['egress'] = []
                    self.assertEqual(spec, expected)

    def test_frontends_only_allow_documented_sources_to_http_target(self):
        for namespace, (app, filename, check, service_port, pod_port) in FRONTENDS.items():
            with self.subTest(app=app):
                service = self.assert_service_contract(namespace, filename, app, check, service_port, pod_port)
                if namespace == 'immich':
                    self.assertEqual(service['type'], 'NodePort')
                    self.assertEqual(service['ports'][0]['nodePort'], 30283)
                    spec = self.policies[namespace]['immich-server']
                    peers = [GATUS, pod_peer({'app': 'wireguard-client'}, 'wireguard'),
                             {'ipBlock': {'cidr': '192.168.1.0/24'}}]
                else:
                    self.assertEqual(service.get('type', 'ClusterIP'), 'ClusterIP')
                    spec = self.policies[namespace]['invoiceninja-app']
                    peers = [pod_peer({'app': 'cloudflared'}, 'cloudflared'), GATUS]
                self.assertEqual(spec['podSelector'], {'matchLabels': {'app': app}})
                self.assertCountEqual(spec['policyTypes'], ['Ingress', 'Egress'])
                self.assertEqual(spec['ingress'], [tcp_rule('from', pod_port, *peers)])

    def test_frontend_egress_pairs_each_local_backend_with_its_own_port(self):
        for namespace, policy in (('immich', 'immich-server'), ('invoiceninja', 'invoiceninja-app')):
            with self.subTest(policy=policy):
                spec = self.policies[namespace][policy]
                expected = [tcp_rule('to', port, pod_peer({'app': backend}))
                            for backend, port in BACKENDS[namespace].items()]
                actual = spec['egress'][:-2] if namespace == 'invoiceninja' else spec['egress']
                self.assertCountEqual(actual, expected)

    def test_external_egress_uses_coredns_and_public_ipv4_https(self):
        immich = self.policies['immich']['immich-external-egress']
        self.assertEqual(immich['policyTypes'], ['Egress'])
        self.assertEqual(immich['podSelector'], {'matchExpressions': [
            {'key': 'app', 'operator': 'In', 'values': ['immich-server', 'immich-machine-learning']},
        ]})
        invoice = self.policies['invoiceninja']['invoiceninja-app']
        for egress in (immich['egress'], invoice['egress'][-2:]):
            dns, https = egress
            self.assertEqual(dns['to'], DNS['to'])
            self.assertCountEqual(dns['ports'], DNS['ports'])
            self.assertEqual(https['ports'], [{'port': 443, 'protocol': 'TCP'}])
            peer, = https['to']
            self.assertEqual(set(peer), {'ipBlock'})
            self.assertEqual(peer['ipBlock']['cidr'], '0.0.0.0/0')
            excluded = [ip_network(cidr) for cidr in peer['ipBlock']['except']]
            for cidr in ('10.245.0.0/16', '10.96.0.0/12', '10.77.0.0/24', '192.168.0.0/16',
                         '172.16.0.0/12', '100.64.0.0/10', '169.254.0.0/16', '127.0.0.0/8'):
                with self.subTest(cidr=cidr):
                    self.assertTrue(any(ip_network(cidr).subnet_of(block) for block in excluded))

    def test_immich_remote_node_exception_is_only_for_frontend_http(self):
        policy, = documents('apps/immich/policies/nodeport-forwarding.yaml')
        self.assertEqual(policy['kind'], 'CiliumNetworkPolicy')
        self.assertEqual(policy['spec'], {
            'endpointSelector': {'matchLabels': {'app': 'immich-server'}},
            'ingress': [{'fromEntities': ['remote-node'],
                         'toPorts': [{'ports': [{'port': '2283', 'protocol': 'TCP'}]}]}],
        })
        cilium = documents('infra/cilium/helmrelease.yaml')[0]
        self.assertEqual(cilium['spec']['values']['policyEnforcementMode'], 'never')

    def test_cilium_policy_waits_for_apps_media_and_cilium_crd(self):
        entrypoint = documents('clusters/home/kustomization.yaml')[0]
        self.assertIn('apps/immich-policies-kustomization.yaml', entrypoint['resources'])
        owner = documents('clusters/home/apps/immich-policies-kustomization.yaml')[0]
        self.assertEqual(owner['spec']['path'], './apps/immich/policies')
        self.assertCountEqual(owner['spec']['dependsOn'], [{'name': 'apps-media'}, {'name': 'cilium'}])
        policy_root = documents('apps/immich/policies/kustomization.yaml')[0]
        self.assertEqual(policy_root['namespace'], 'immich')
        self.assertEqual(policy_root['resources'], ['nodeport-forwarding.yaml'])
        media = documents('clusters/home/apps/apps-kustomization.yaml')[0]
        self.assertFalse(media['spec'].get('dependsOn'))
        self.assertNotIn('policies', documents('apps/immich/kustomization.yaml')[0]['resources'])

    def test_photo_backup_is_selected_and_reaches_only_dns_and_backblaze(self):
        job, policy = documents('infra/backups/restic-immich-photos.yaml')
        template = job['spec']['jobTemplate']['spec']['template']
        spec = policy['spec']
        self.assertEqual(policy['metadata']['namespace'], job['metadata']['namespace'])
        self.assertEqual(spec['podSelector'], {'matchLabels': {'app': job['metadata']['name']}})
        self.assertEqual(template['metadata']['labels'], spec['podSelector']['matchLabels'])
        self.assertCountEqual(spec['policyTypes'], ['Ingress', 'Egress'])
        self.assertEqual(spec['ingress'], [])
        dns, https = spec['egress']
        self.assertEqual(dns['to'], DNS['to'])
        self.assertCountEqual(dns['ports'], DNS['ports'])
        self.assertEqual(https['ports'], [{'port': 443, 'protocol': 'TCP'}])
        self.assertCountEqual(https['to'], [{'ipBlock': {'cidr': network}} for network in (
            '45.11.36.0/22', '104.153.232.0/21', '149.137.128.0/20',
            '153.76.128.0/20', '206.190.208.0/21', '207.166.148.0/22',
        )])
        self.assertIn({'name': 'photos', 'mountPath': '/data', 'readOnly': True},
                      template['spec']['containers'][0]['volumeMounts'])

    def test_only_reviewed_policies_are_included(self):
        self.assertEqual(set(self.policies['immich']),
                         {f'{name}-ingress' for name in BACKENDS['immich']} |
                         {'immich-server', 'immich-external-egress'})
        self.assertEqual(set(self.policies['invoiceninja']),
                         {f'{name}-ingress' for name in BACKENDS['invoiceninja']} | {'invoiceninja-app'})
        for app in FRONTENDS:
            self.assertIn('networkpolicies.yaml',
                          documents(f'apps/{app}/kustomization.yaml')[0]['resources'])
        self.assertIn('restic-immich-photos.yaml',
                      documents('infra/backups/kustomization.yaml')[0]['resources'])
