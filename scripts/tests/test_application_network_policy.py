"""Guard application policy contracts and the first Cilium enforcement settings."""

from ipaddress import ip_network
from pathlib import Path
import subprocess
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


WORKLOAD_POLICY_ROOT = Path('clusters/home/apps/workload-policies')


GATUS = pod_peer({'app.kubernetes.io/instance': 'gatus', 'app.kubernetes.io/name': 'gatus'}, 'monitoring')
DNS = tcp_rule('to', 53, pod_peer({'k8s-app': 'kube-dns'}, 'kube-system'))
DNS['ports'].append({'port': 53, 'protocol': 'UDP'})
CLOUDFLARED = pod_peer({'app': 'cloudflared'}, 'cloudflared')
HOMEPAGE = pod_peer({'app': 'homepage'}, 'homepage')


def cilium_peer(peer):
    labels = dict(peer['podSelector']['matchLabels'])
    if 'namespaceSelector' in peer:
        labels['io.kubernetes.pod.namespace'] = peer['namespaceSelector']['matchLabels']['kubernetes.io/metadata.name']
    return {'matchLabels': labels}


def cilium_ports(*ports):
    return [{'ports': [{'port': str(port), 'protocol': protocol} for port, protocol in ports]}]


def cilium_tcp_rule(direction, port, *peers):
    return {direction: [cilium_peer(peer) for peer in peers], 'toPorts': cilium_ports((port, 'TCP'))}


def assert_public_egress(test, rule, ports):
    test.assertEqual(set(rule), {'toCIDRSet', 'toPorts'})
    test.assertEqual(rule['toPorts'], cilium_ports(*[(port, 'TCP') for port in ports]))
    peer, = rule['toCIDRSet']
    test.assertEqual(peer['cidr'], '0.0.0.0/0')
    excluded = [ip_network(cidr) for cidr in peer['except']]
    for cidr in ('0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
                 '172.16.0.0/12', '192.0.0.0/24', '192.0.2.0/24', '192.168.0.0/16', '198.18.0.0/15',
                 '198.51.100.0/24', '203.0.113.0/24', '224.0.0.0/4', '240.0.0.0/4'):
        test.assertTrue(any(ip_network(cidr).subnet_of(block) for block in excluded), cidr)


COREDNS_EGRESS = {
    'toEndpoints': [cilium_peer(DNS['to'][0])],
    'toPorts': cilium_ports((53, 'UDP'), (53, 'TCP')),
}
PRIVATE_DNS_EGRESS = {
    'toEndpoints': [cilium_peer(pod_peer({
        'app.kubernetes.io/name': 'internal-dns', 'io.cilium.k8s.policy.serviceaccount': 'internal-dns',
    }, 'internal-dns'))],
    'toPorts': cilium_ports((53, 'UDP'), (53, 'TCP')),
}



def assert_frontend_ingress(test, policy, app, namespace, port, peers):
    test.assertEqual(policy['apiVersion'], 'cilium.io/v2')
    test.assertEqual(policy['kind'], 'CiliumNetworkPolicy')
    test.assertEqual(policy['metadata']['namespace'], namespace)
    spec = policy['spec']
    test.assertEqual(set(spec), {'endpointSelector', 'enableDefaultDeny', 'ingressDeny'})
    test.assertEqual(spec['endpointSelector'], {'matchLabels': {'app': app}})
    test.assertEqual(spec['enableDefaultDeny'], {'ingress': False})
    deny, = spec['ingressDeny']
    test.assertEqual(set(deny), {'fromEndpoints', 'toPorts'})
    test.assertEqual(deny['toPorts'], [{'ports': [{'port': str(port), 'protocol': 'TCP'}]}])
    for selector in deny['fromEndpoints']:
        test.assertLessEqual(set(selector), {'matchLabels', 'matchExpressions'})
        for expr in selector['matchExpressions']:
            test.assertIn(expr['operator'], ('Exists', 'NotIn'))

    def denied(labels):
        return any(
            all(labels.get(key) == value for key, value in selector.get('matchLabels', {}).items())
            and all(expr['key'] in labels if expr['operator'] == 'Exists'
                    else labels.get(expr['key']) not in expr['values']
                    for expr in selector['matchExpressions'])
            for selector in deny['fromEndpoints']
        )

    namespace_key = 'io.kubernetes.pod.namespace'
    for peer in peers:
        labels = cilium_peer(peer)['matchLabels']
        labels.setdefault(namespace_key, namespace)
        test.assertFalse(denied(labels), labels)
        test.assertTrue(denied({**labels, namespace_key: 'policy-check'}), labels)
        for key in labels.keys() - {namespace_key}:
            incomplete = labels.copy()
            del incomplete[key]
            test.assertTrue(denied(incomplete), incomplete)

    test.assertTrue(denied({namespace_key: namespace, 'app': 'unapproved'}))
    for identity in ('world', 'host', 'remote-node'):
        test.assertFalse(denied({f'reserved:{identity}': ''}), identity)


class ApplicationNetworkPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policies = {
            doc['metadata']['name']: doc['spec']
            for file in ('immich-egress.yaml', 'invoiceninja.yaml')
            for doc in documents(WORKLOAD_POLICY_ROOT / file)
        }
        values = documents('infra/observability/gatus-helmrelease.yaml')[0]['spec']['values']
        cls.endpoints = {endpoint['name']: urlsplit(endpoint['url'])
                         for endpoint in values['config']['endpoints']}

    def test_cilium_uses_the_first_enforcement_candidate(self):
        cilium, = documents('infra/cilium/helmrelease.yaml')
        candidate, = documents('ops/network-policy/transition/cilium-values.candidate.yaml')
        values = cilium['spec']['values']
        self.assertEqual({key: values[key] for key in candidate}, candidate)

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

    def test_backends_accept_only_local_app_gatus_and_kubelet_on_service_port(self):
        root = 'clusters/home/apps/backend-ingress'
        rendered = subprocess.check_output(
            ['kustomize', 'build', root], cwd=ROOT, text=True,
        )
        policies = {(doc['metadata']['namespace'], doc['metadata']['name']): doc
                    for doc in yaml.safe_load_all(rendered)}
        self.assertEqual(set(policies), {
            (namespace, f'{name}-ingress')
            for namespace, backends in BACKENDS.items() for name in backends
        })
        gatus = {'matchLabels': {
            'io.kubernetes.pod.namespace': 'monitoring',
            **GATUS['podSelector']['matchLabels'],
        }}
        for namespace, backends in BACKENDS.items():
            app = FRONTENDS[namespace][0]
            for backend, port in backends.items():
                with self.subTest(backend=backend):
                    component = backend.removeprefix(f'{namespace}-')
                    self.assert_service_contract(namespace, f'{component}.yaml', backend, backend, port, port)
                    policy = policies[namespace, f'{backend}-ingress']
                    self.assertEqual(policy['apiVersion'], 'cilium.io/v2')
                    self.assertEqual(policy['kind'], 'CiliumNetworkPolicy')
                    to_ports = [{'ports': [{'port': str(port), 'protocol': 'TCP'}]}]
                    self.assertEqual(policy['spec'], {
                        'endpointSelector': {'matchLabels': {'app': backend}},
                        'ingress': [
                            {'fromEndpoints': [{'matchLabels': {'app': app}}, gatus],
                             'toPorts': to_ports},
                            {'fromEntities': ['host'], 'toPorts': to_ports},
                        ],
                    })

    def test_backend_ingress_is_owned_separately_from_application_roots(self):
        entrypoint, = documents('clusters/home/kustomization.yaml')
        owner_path = 'apps/backend-ingress-kustomization.yaml'
        self.assertIn(owner_path, entrypoint['resources'])
        owner, = documents(f'clusters/home/{owner_path}')
        self.assertEqual(owner['spec']['path'], './clusters/home/apps/backend-ingress')
        self.assertTrue(owner['spec']['prune'])
        self.assertCountEqual(owner['spec']['dependsOn'], [
            {'name': 'cilium'}, {'name': 'apps-media'}, {'name': 'apps-invoiceninja'},
        ])
        for root, namespace in (('clusters/home/apps/media', 'immich'), ('apps/invoiceninja', 'invoiceninja')):
            with self.subTest(root=root):
                rendered = subprocess.check_output(
                    ['kustomize', 'build', root, '--load-restrictor', 'LoadRestrictionsNone'],
                    cwd=ROOT, text=True,
                )
                self.assertFalse(any(
                    doc['kind'] in ('NetworkPolicy', 'CiliumNetworkPolicy')
                    and doc['metadata'].get('namespace') == namespace
                    for doc in yaml.safe_load_all(rendered)
                ))

    def test_frontends_only_allow_documented_sources_to_http_target(self):
        for namespace, (app, filename, check, service_port, pod_port) in FRONTENDS.items():
            with self.subTest(app=app):
                service = self.assert_service_contract(namespace, filename, app, check, service_port, pod_port)
                if namespace == 'immich':
                    self.assertEqual(service['type'], 'NodePort')
                    self.assertEqual(service['ports'][0]['nodePort'], 30283)
                    policy, = documents('apps/immich/policies/ingress.yaml')
                    assert_frontend_ingress(
                        self, policy, app, namespace, pod_port,
                        [GATUS, HOMEPAGE, pod_peer({'app': 'wireguard-client'}, 'wireguard')],
                    )
                else:
                    self.assertEqual(service.get('type', 'ClusterIP'), 'ClusterIP')
                    spec = self.policies['invoiceninja-frontend-ingress']
                    self.assertEqual(spec, {
                        'endpointSelector': {'matchLabels': {'app': app}},
                        'ingress': [
                            cilium_tcp_rule('fromEndpoints', pod_port, CLOUDFLARED, GATUS),
                            {'fromEntities': ['host'], 'toPorts': cilium_ports((8080, 'TCP'), (9000, 'TCP'))},
                        ],
                    })
                    deploy, = documents('apps/invoiceninja/deployment.yaml')
                    probes_by_name = {
                        probe['tcpSocket']['port']: container['ports'][0]['containerPort']
                        for container in deploy['spec']['template']['spec']['containers']
                        for key, probe in container.items() if key.endswith('Probe') and 'tcpSocket' in probe
                    }
                    self.assertEqual(probes_by_name, {'http': 8080, 'fastcgi': 9000})

    def test_frontend_egress_matches_backend_dns_and_public_dependencies(self):
        for app, backends in (
            ('immich-server', BACKENDS['immich']),
            ('immich-machine-learning', {}),
            ('invoiceninja', BACKENDS['invoiceninja']),
        ):
            with self.subTest(app=app):
                spec = self.policies[f'{app}-egress']
                self.assertEqual(set(spec), {'endpointSelector', 'egress'})
                self.assertEqual(spec['endpointSelector'], {'matchLabels': {'app': app}})
                *internal, dns, https = spec['egress']
                self.assertCountEqual(internal, [
                    cilium_tcp_rule('toEndpoints', port, pod_peer({'app': backend}))
                    for backend, port in backends.items()
                ])
                self.assertEqual(dns, COREDNS_EGRESS)
                assert_public_egress(self, https, (443,))

    def test_immich_frontend_owner_retains_media_and_cilium_dependencies(self):
        entrypoint = documents('clusters/home/kustomization.yaml')[0]
        self.assertIn('apps/immich-policies-kustomization.yaml', entrypoint['resources'])
        owner = documents('clusters/home/apps/immich-policies-kustomization.yaml')[0]
        self.assertEqual(owner['spec']['path'], './apps/immich/policies')
        self.assertCountEqual(owner['spec']['dependsOn'], [{'name': 'apps-media'}, {'name': 'cilium'}])
        policy_root = documents('apps/immich/policies/kustomization.yaml')[0]
        self.assertEqual(policy_root['namespace'], 'immich')
        self.assertEqual(policy_root['resources'], ['ingress.yaml'])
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

    def test_workload_policy_owner_renders_only_the_reviewed_ingress_and_egress(self):
        entrypoint, = documents('clusters/home/kustomization.yaml')
        owner_path = 'apps/workload-policies-kustomization.yaml'
        self.assertIn(owner_path, entrypoint['resources'])
        owner, = documents('clusters/home/' + owner_path)
        self.assertEqual(owner['spec']['path'], f'./{WORKLOAD_POLICY_ROOT}')
        self.assertTrue(owner['spec']['prune'])
        self.assertCountEqual(owner['spec']['dependsOn'], [
            {'name': 'app-backend-ingress'}, {'name': 'cilium'}, {'name': 'immich-policies'},
            {'name': 'internal-dns'}, {'name': 'media-frontend-ingress'},
        ])
        rendered = subprocess.check_output(['kustomize', 'build', str(WORKLOAD_POLICY_ROOT)],
                                           cwd=ROOT, text=True)
        policies = list(yaml.safe_load_all(rendered))
        self.assertCountEqual(
            [(p['apiVersion'], p['kind'], p['metadata']['namespace'], p['metadata']['name']) for p in policies],
            [('cilium.io/v2', 'CiliumNetworkPolicy', namespace, name) for namespace, name in [
                ('immich', 'immich-server-egress'), ('immich', 'immich-machine-learning-egress'),
                ('invoiceninja', 'invoiceninja-frontend-ingress'), ('invoiceninja', 'invoiceninja-egress'),
                *(('media', f'{app}-egress') for app in MEDIA_SERVICES),
            ]],
        )
        self.assertIn('restic-immich-photos.yaml',
                      documents('infra/backups/kustomization.yaml')[0]['resources'])


class KoitoMemosStirlingWgerPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policies = {
            namespace: {doc['metadata']['name']: doc['spec']
                        for doc in documents(f'apps/{namespace}/networkpolicies.yaml')}
            for namespace in ('koito', 'memos', 'stirling-pdf', 'wger')
        }

    def assert_dns(self, rule):
        self.assertEqual(rule['to'], DNS['to'])
        self.assertCountEqual(rule['ports'], DNS['ports'])

    def assert_public_web(self, rule, ports):
        self.assertCountEqual(rule['ports'], [{'port': port, 'protocol': 'TCP'} for port in ports])
        peer, = rule['to']
        self.assertEqual(set(peer), {'ipBlock'})
        self.assertEqual(peer['ipBlock']['cidr'], '0.0.0.0/0')
        exclusions = [ip_network(cidr) for cidr in peer['ipBlock']['except']]
        for cidr in ('10.245.0.0/16', '10.96.0.0/12', '10.77.0.0/24', '192.168.1.0/24',
                     '172.16.0.0/12', '100.64.0.0/10', '169.254.0.0/16', '127.0.0.0/8',
                     '198.18.0.0/15', '224.0.0.0/4', '240.0.0.0/4'):
            with self.subTest(cidr=cidr):
                self.assertTrue(any(ip_network(cidr).subnet_of(block) for block in exclusions))

    def assert_app_selector(self, spec, *apps):
        if len(apps) == 1:
            self.assertEqual(spec['podSelector'], {'matchLabels': {'app': apps[0]}})
        else:
            self.assertEqual(spec['podSelector'], {'matchExpressions': [
                {'key': 'app', 'operator': 'In', 'values': list(apps)},
            ]})

    def test_single_workloads_keep_ingress_and_allow_only_dns_and_public_web(self):
        for namespace, port, peers in (
                ('koito', 4110, (CLOUDFLARED, GATUS, HOMEPAGE)),
                ('memos', 5230, (CLOUDFLARED, GATUS)),
                ('stirling-pdf', 8080, (CLOUDFLARED, GATUS, HOMEPAGE))):
            with self.subTest(app=namespace):
                policies = self.policies[namespace]
                self.assertEqual(set(policies), {f'{namespace}-ingress'})
                spec = policies[f'{namespace}-ingress']
                self.assert_app_selector(spec, namespace)
                self.assertCountEqual(spec['policyTypes'], ['Ingress', 'Egress'])
                self.assertEqual(spec['ingress'], [tcp_rule('from', port, *peers)])
                dns, public_web = spec['egress']
                self.assert_dns(dns)
                self.assert_public_web(public_web, (80, 443))

    def test_wger_ingress_reciprocates_the_proxy_and_database_paths(self):
        policies = self.policies['wger']
        self.assertEqual(set(policies), {
            'wger-ingress', 'wger-web-ingress', 'wger-powersync-ingress', 'wger-postgres-ingress',
            'wger-redis-ingress', 'wger-celery-ingress', 'wger-data-egress', 'wger-dns-egress',
            'wger-external-egress',
        })
        for app, port, clients, gatus in (
                ('wger-web', 8000, ['wger', 'wger-powersync'], False),
                ('wger-postgres', 5432,
                 ['wger-web', 'wger-celery-worker', 'wger-celery-beat', 'wger-powersync'], True),
                ('wger-redis', 6379, ['wger-web', 'wger-celery-worker', 'wger-celery-beat'], True)):
            spec = policies[f'{app}-ingress']
            self.assert_app_selector(spec, app)
            expected = [{'podSelector': {'matchExpressions': [
                {'key': 'app', 'operator': 'In', 'values': clients},
            ]}}]
            if gatus:
                expected.append(GATUS)
            self.assertEqual(spec['ingress'], [tcp_rule('from', port, *expected)])
        self.assertEqual(policies['wger-ingress']['ingress'], [tcp_rule('from', 8080, CLOUDFLARED, GATUS)])
        self.assertEqual(policies['wger-powersync-ingress']['ingress'],
                         [tcp_rule('from', 8080, pod_peer({'app': 'wger'}))])
        celery = policies['wger-celery-ingress']
        self.assert_app_selector(celery, 'wger-celery-worker', 'wger-celery-beat')
        self.assertEqual(celery['policyTypes'], ['Ingress'])
        self.assertEqual(celery['ingress'], [])

    def test_wger_egress_scopes_dns_upstreams_and_external_https(self):
        policies = self.policies['wger']
        for policy, apps, destinations in (
                ('wger-ingress', ('wger',), {'wger-web': 8000, 'wger-powersync': 8080}),
                ('wger-powersync-ingress', ('wger-powersync',), {'wger-postgres': 5432, 'wger-web': 8000}),
                ('wger-data-egress', ('wger-web', 'wger-celery-worker', 'wger-celery-beat'),
                 {'wger-postgres': 5432, 'wger-redis': 6379}),
                ('wger-postgres-ingress', ('wger-postgres',), {}),
                ('wger-redis-ingress', ('wger-redis',), {})):
            with self.subTest(policy=policy):
                spec = policies[policy]
                self.assert_app_selector(spec, *apps)
                self.assertIn('Egress', spec['policyTypes'])
                self.assertCountEqual(spec['egress'], [
                    tcp_rule('to', port, pod_peer({'app': app})) for app, port in destinations.items()
                ])
        dns = policies['wger-dns-egress']
        self.assert_app_selector(dns, 'wger', 'wger-web', 'wger-powersync',
                                 'wger-celery-worker', 'wger-celery-beat')
        self.assertEqual(dns['policyTypes'], ['Egress'])
        dns_rule, = dns['egress']
        self.assert_dns(dns_rule)
        external = policies['wger-external-egress']
        self.assert_app_selector(external, 'wger-web', 'wger-celery-worker')
        self.assertEqual(external['policyTypes'], ['Egress'])
        public_web, = external['egress']
        self.assert_public_web(public_web, (443,))

    def test_policy_sources_remain_in_app_roots_without_namespace_bootstrap(self):
        for namespace in self.policies:
            with self.subTest(app=namespace):
                self.assertIn('networkpolicies.yaml',
                              documents(f'apps/{namespace}/kustomization.yaml')[0]['resources'])
                ns, = documents(f'apps/{namespace}/namespace.yaml')
                self.assertNotIn('homelab.cooked.beer/bootstrap', ns['metadata'].get('labels', {}))


MEDIA_SERVICES = {
    'jellyfin': (8096, 32096, 'jellyfin'),
    'jellyseerr': (5055, 30055, 'jellyseerr-login'),
    'prowlarr': (9696, 30696, 'prowlarr-ping'),
    'radarr': (7878, 30878, 'radarr'),
    'sabnzbd': (8080, 30880, 'sabnzbd'),
    'sonarr': (8989, 30989, 'sonarr-ping'),
}
MEDIA_API_CLIENTS = {
    'jellyfin': ('jellyseerr',),
    'jellyseerr': (),
    'prowlarr': ('radarr', 'sonarr'),
    'radarr': ('jellyseerr', 'prowlarr'),
    'sabnzbd': ('prowlarr', 'radarr', 'sonarr'),
    'sonarr': ('jellyseerr', 'prowlarr'),
}
class MediaNetworkPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policies = {doc['metadata']['name']: doc['spec']
                        for doc in documents(WORKLOAD_POLICY_ROOT / 'media-egress.yaml')}

    def test_ingress_allows_only_monitoring_proxies_and_documented_application_apis(self):
        policies = {doc['metadata']['name']: doc for doc in
                    documents('clusters/home/apps/media/frontend-ingress/ingress.yaml')}
        self.assertEqual(set(policies), {f'{app}-frontend-ingress' for app in MEDIA_SERVICES})
        private_proxy = pod_peer({
            'app': 'media-private-https', 'io.cilium.k8s.policy.serviceaccount': 'media-private-https',
        }, 'media')
        for app, (port, _, _) in MEDIA_SERVICES.items():
            with self.subTest(app=app):
                peers = [GATUS, HOMEPAGE, private_proxy]
                peers.extend(pod_peer({'app': client}) for client in MEDIA_API_CLIENTS[app])
                if app == 'jellyfin':
                    peers.extend([
                        pod_peer({'app': 'wireguard-client'}, 'wireguard'),
                        pod_peer({'app': 'jellyfin-lan-https',
                                  'io.cilium.k8s.policy.serviceaccount': 'jellyfin-lan-https'}, 'media'),
                    ])
                else:
                    peers.append(CLOUDFLARED)
                assert_frontend_ingress(self, policies[f'{app}-frontend-ingress'], app, 'media', port, peers)

    def test_egress_preserves_direct_apis_and_scopes_dns_and_public_ports(self):
        consumers = {'jellyseerr', 'prowlarr', 'radarr', 'sonarr'}
        for app in MEDIA_SERVICES:
            with self.subTest(app=app):
                spec = self.policies[f'{app}-egress']
                self.assertEqual(set(spec), {'endpointSelector', 'egress'})
                self.assertEqual(spec['endpointSelector'], {'matchLabels': {'app': app}})
                internal = [rule for rule in spec['egress'] if 'toEndpoints' in rule]
                direct = [rule for rule in internal if all(
                    'io.kubernetes.pod.namespace' not in peer['matchLabels'] for peer in rule['toEndpoints']
                )]
                self.assertCountEqual(direct, [
                    cilium_tcp_rule('toEndpoints', MEDIA_SERVICES[target][0], pod_peer({'app': target}))
                    for target, clients in MEDIA_API_CLIENTS.items() if app in clients
                ])
                self.assertEqual(len(internal), len(direct) + (2 if app in consumers else 1))
                self.assertIn(PRIVATE_DNS_EGRESS if app in consumers else COREDNS_EGRESS, internal)
                public, = [rule for rule in spec['egress'] if rule not in internal]
                ports = {'jellyfin': (443, 9001), 'sabnzbd': (443, 563)}.get(app, (443,))
                assert_public_egress(self, public, ports)

    def test_service_ports_monitoring_and_tunnel_routes_match_policy(self):
        gatus, = documents('infra/observability/gatus-helmrelease.yaml')
        checks = {endpoint['name']: urlsplit(endpoint['url'])
                  for endpoint in gatus['spec']['values']['config']['endpoints']}
        homepage, = documents('apps/homepage/config/services.yaml')
        homepage_checks = [urlsplit(config['siteMonitor'])
                           for group in homepage for entries in group.values() for entry in entries
                           for config in entry.values() if 'siteMonitor' in config]
        tunnel, = documents('infra/cloudflared/config.yaml')
        origins = [urlsplit(route['service']) for route in tunnel['ingress']]
        tunnel_policies = documents('infra/cloudflared/networkpolicies.yaml')
        tunnel_egress = [rule for policy in tunnel_policies if policy['kind'] == 'NetworkPolicy'
                         and policy['spec']['podSelector'] == {'matchLabels': {'app': 'cloudflared'}}
                         for rule in policy['spec'].get('egress', [])]
        for app, (port, node_port, check) in MEDIA_SERVICES.items():
            with self.subTest(app=app):
                service, = documents(f'apps/{app}/service.yaml')
                self.assertEqual(service['metadata']['namespace'], 'media')
                spec = service['spec']
                self.assertEqual(spec['type'], 'NodePort')
                self.assertEqual(spec.get('externalTrafficPolicy', 'Cluster'), 'Cluster')
                self.assertEqual(spec['selector'], {'app': app})
                service_port, = spec['ports']
                self.assertEqual((service_port['port'], service_port['targetPort'], service_port['nodePort']),
                                 (port, port, node_port))
                deploy, = documents(f'apps/{app}/deployment.yaml')
                template = deploy['spec']['template']
                self.assertEqual(template['metadata']['labels']['app'], app)
                self.assertFalse(template['spec'].get('hostNetwork', False))
                named_ports = [p for c in template['spec']['containers'] for p in c.get('ports', [])
                               if p.get('name') == 'http']
                self.assertEqual(named_ports, [{'name': 'http', 'containerPort': port}])

                destination = (f'{app}.media.svc.cluster.local', port)
                self.assertEqual((checks[check].hostname, checks[check].port), destination)
                self.assertIn(destination, [(url.hostname, url.port) for url in homepage_checks])
                if app != 'jellyfin':
                    self.assertIn(destination, [(url.hostname, url.port) for url in origins])
                    self.assertTrue(any(
                        pod_peer({'app': app}, 'media') in rule.get('to', [])
                        and {'port': port, 'protocol': 'TCP'} in rule.get('ports', [])
                        for rule in tunnel_egress
                    ))
                else:
                    self.assertNotIn(destination, [(url.hostname, url.port) for url in origins])

    def test_media_owner_enrolls_only_frontend_ingress(self):
        entrypoint, = documents('clusters/home/kustomization.yaml')
        owner_path = 'apps/media-frontend-ingress-kustomization.yaml'
        self.assertIn(owner_path, entrypoint['resources'])
        owner, = documents('clusters/home/' + owner_path)
        self.assertEqual(owner['spec']['path'], './clusters/home/apps/media/frontend-ingress')
        self.assertTrue(owner['spec']['prune'])
        self.assertCountEqual(owner['spec']['dependsOn'], [
            {'name': 'cilium'}, {'name': 'apps-media'}, {'name': 'apps-arr'},
            {'name': 'media-private-https'}, {'name': 'jellyfin-lan-https'},
        ])
        ingress, = documents('clusters/home/apps/media/frontend-ingress/kustomization.yaml')
        self.assertEqual(ingress['resources'], ['ingress.yaml'])


class HomeAutomationNetworkPolicyTests(unittest.TestCase):
    def test_candidate_limits_node_exceptions_to_the_broker_and_private_reader(self):
        policies = documents('clusters/home/apps/home-automation/policies/networkpolicies.yaml')
        self.assertTrue(all(policy['kind'] == 'CiliumNetworkPolicy' for policy in policies))
        specs = {(p['metadata']['namespace'], p['metadata']['name']): p['spec'] for p in policies}

        def peer(namespace, **labels):
            return {'matchLabels': {'io.kubernetes.pod.namespace': namespace, **labels}}

        def rule(peer_kind, peers, port, *protocols):
            return {peer_kind: peers, 'toPorts': [{'ports': [
                {'port': port, 'protocol': protocol} for protocol in protocols
            ]}]}

        self.assertEqual(specs, {
            ('mqtt', 'mosquitto-ingress-candidate'): {
                'endpointSelector': {'matchLabels': {'app': 'mosquitto'}},
                'ingress': [
                    rule('fromEndpoints', [peer('birdnet-go', app='birdnet-go')], '1883', 'TCP'),
                    rule('fromEntities', ['host', 'remote-node'], '1883', 'TCP'),
                ],
            },
            ('birdnet-go', 'birdnet-go-connectivity-candidate'): {
                'endpointSelector': {'matchLabels': {'app': 'birdnet-go'}},
                'ingress': [
                    rule('fromEndpoints', [peer('cloudflared', app='cloudflared')], '8080', 'TCP'),
                    rule('fromEntities', ['host', 'remote-node'], '8090', 'TCP'),
                ],
                'enableDefaultDeny': {'egress': False},
                'egress': [
                    rule('toEndpoints', [peer('mqtt', app='mosquitto')], '1883', 'TCP'),
                    rule('toEndpoints', [peer('kube-system', **{'k8s-app': 'kube-dns'})], '53', 'TCP', 'UDP'),
                ],
            },
        })
        self.assertEqual(len(specs), len(policies))

    def test_services_use_the_expected_network_namespace_and_listeners(self):
        for path, app, service_ports, host_network in (
                ('infra/mosquitto', 'mosquitto', {'mosquitto': 1883}, False),
                ('apps/birdnet-go', 'birdnet-go', {'birdnet-go': 8080, 'birdnet-dashboard': 8090}, False),
                ('apps/home-assistant', 'home-assistant', {'home-assistant': 8123}, True)):
            with self.subTest(app=app):
                deploy, = documents(f'{path}/deployment.yaml')
                template = deploy['spec']['template']
                self.assertEqual(template['metadata']['labels']['app'], app)
                self.assertEqual(template['spec'].get('hostNetwork', False), host_network)
                if host_network:
                    self.assertEqual(template['spec']['dnsPolicy'], 'ClusterFirstWithHostNet')
                ports = {port['name']: port['containerPort'] for c in template['spec']['containers']
                         for port in c['ports']}
                services = documents(f'{path}/service.yaml')
                self.assertEqual({s['metadata']['name'] for s in services}, service_ports.keys())
                for service in services:
                    spec = service['spec']
                    port, = spec['ports']
                    self.assertEqual(spec.get('type', 'ClusterIP'), 'ClusterIP')
                    self.assertEqual(spec['selector'], {'app': app})
                    self.assertEqual(port['port'], service_ports[service['metadata']['name']])
                    self.assertEqual(ports[port['targetPort']], port['port'])

    def test_tunnel_has_only_the_two_http_origins(self):
        tunnel, = documents('infra/cloudflared/config.yaml')
        origins = [urlsplit(route['service']) for route in tunnel['ingress']]
        internal_domains = ('home-assistant.svc.cluster.local', 'birdnet-go.svc.cluster.local',
                            'mqtt.svc.cluster.local')
        self.assertCountEqual(
            [(origin.scheme, origin.hostname, origin.port) for origin in origins
             if origin.hostname and origin.hostname.endswith(internal_domains)],
            [('http', 'home-assistant.home-assistant.svc.cluster.local', 8123),
             ('http', 'birdnet-go.birdnet-go.svc.cluster.local', 8080)],
        )
        home, = documents('infra/cloudflared/policies/home-assistant.yaml')
        self.assertEqual(home['spec']['endpointSelector'], {'matchLabels': {'app': 'cloudflared'}})
        self.assertEqual(home['spec']['egress'], [{
            'toEntities': ['host', 'remote-node'],
            'toPorts': [{'ports': [{'port': '8123', 'protocol': 'TCP'}]}],
        }])
        shared, = documents('infra/cloudflared/networkpolicies.yaml')
        self.assertTrue(any(
            pod_peer({'app': 'birdnet-go'}, 'birdnet-go') in rule.get('to', [])
            and {'port': 8080, 'protocol': 'TCP'} in rule.get('ports', [])
            for rule in shared['spec']['egress']
        ))

    def test_broker_keeps_authentication_and_directional_topic_permissions(self):
        config = (ROOT / 'infra/mosquitto/mosquitto.conf').read_text().splitlines()
        self.assertIn('allow_anonymous false', config)
        self.assertIn('password_file /mosquitto/credentials/password_file', config)
        self.assertIn('acl_file /mosquitto/config/acl', config)
        rules = (ROOT / 'infra/mosquitto/acl').read_text().strip().split('\n\n')
        self.assertEqual([rule.splitlines() for rule in rules], [
            ['user birdnet', 'topic write birdnet', 'topic write birdnet/#',
             'topic write homeassistant/#', 'topic read homeassistant/status'],
            ['user homeassistant', 'topic read birdnet', 'topic read birdnet/#',
             'topic read homeassistant/#', 'topic write homeassistant/status'],
        ])

    def test_application_configs_use_the_internal_broker_and_token_protected_reader(self):
        birdnet, = documents('apps/birdnet-go/config.example.yaml')
        mqtt = birdnet['realtime']['mqtt']
        broker = urlsplit(mqtt['broker'])
        self.assertEqual((broker.scheme, broker.hostname, broker.port),
                         ('tcp', 'mosquitto.mqtt.svc.cluster.local', 1883))
        self.assertEqual(mqtt['username'], 'birdnet')
        self.assertEqual(mqtt['homeassistant']['discovery_prefix'], 'homeassistant')
        self.assertFalse(mqtt['retain'])
        package, = documents('apps/home-assistant/config/packages/birdnet.yaml')
        sensor, = package['mqtt']['sensor']
        self.assertEqual(sensor['state_topic'], mqtt['topic'])
        reader = package['birdnet_dashboard']
        self.assertEqual(reader['url'], 'http://birdnet-dashboard.birdnet-go.svc.cluster.local:8090')
        self.assertEqual(reader['token_file'], '/run/birdnet-dashboard/token')

class WotlkNetworkPolicyTests(unittest.TestCase):
    root = Path('clusters/home/apps/wotlk/policies')
    label = 'homelab.cooked.beer/wotlk-job'

    def test_game_ports_and_soap_remain_separate(self):
        policies = {d['metadata']['name']: d['spec']
                    for d in documents(self.root / 'networkpolicies.yaml')}
        game = [{'ipBlock': {'cidr': '192.168.1.0/24'}},
                {'ipBlock': {'cidr': '10.77.0.0/24'}},
                pod_peer({'app': 'wireguard-client'}, 'wireguard'), GATUS]
        for app, port, host in (
                ('wotlk-authserver', 3724, '10.70.60.17'),
                ('wotlk-worldserver', 8085, '10.70.60.14')):
            deploy, = documents(f'apps/wotlk/{app.removeprefix("wotlk-")}-deployment.yaml')
            pod = deploy['spec']['template']['spec']
            self.assertFalse(pod.get('hostNetwork', False))
            bound = [p for c in pod['containers'] for p in c.get('ports', [])
                     if 'hostPort' in p]
            self.assertEqual([(p['containerPort'], p['hostPort'], p['hostIP']) for p in bound],
                             [(port, port, host)])
            expected = [tcp_rule('from', port, *game)]
            if app == 'wotlk-worldserver':
                expected.append(tcp_rule('from', 7878,
                                         pod_peer({'app': 'grimguzzler-registration'}),
                                         pod_peer({self.label: 'weekly-restart'}), GATUS))
            self.assertEqual(policies[f'{app}-candidate']['ingress'], expected)
        soap, = documents('apps/wotlk/worldserver-soap-service.yaml')
        self.assertEqual(soap['spec'].get('type', 'ClusterIP'), 'ClusterIP')
        self.assertEqual(soap['spec']['ports'][0]['port'], 7878)

    def test_production_mysql_is_the_only_rendered_wotlk_policy(self):
        owner, = documents('clusters/home/apps/wotlk-kustomization.yaml')
        self.assertEqual(owner['metadata']['name'], 'apps-wotlk')
        self.assertFalse(owner['spec'].get('suspend', False))
        rendered = subprocess.check_output([
            'kubectl', 'kustomize', '--load-restrictor', 'LoadRestrictionsNone',
            owner['spec']['path'],
        ], cwd=ROOT, text=True)
        resources = [doc for doc in yaml.safe_load_all(rendered) if doc]
        policy, = [doc for doc in resources if doc['kind'].endswith('NetworkPolicy')]
        self.assertEqual(policy['apiVersion'], 'networking.k8s.io/v1')
        self.assertEqual(policy['kind'], 'NetworkPolicy')
        self.assertEqual(policy['metadata']['namespace'], 'wotlk')
        self.assertEqual(policy['metadata']['name'], 'wotlk-mariadb')
        db = policy['spec']
        self.assertEqual(db['podSelector'], {'matchLabels': {'app': 'wotlk-mariadb'}})
        self.assertCountEqual(db['policyTypes'], ['Ingress', 'Egress'])
        selected = []
        for doc in resources + documents('apps/wotlk/mysql-staging/mysql.yaml') + documents(
                'apps/grimguzzler-registration/deployment.yaml'):
            spec = doc.get('spec', {})
            if doc['kind'] == 'CronJob':
                spec = spec['jobTemplate']['spec']
            labels = spec.get('template', {}).get('metadata', {}).get('labels', {})
            if labels.get('app') == 'wotlk-mariadb':
                selected.append((doc['kind'], doc['metadata']['name']))
        self.assertEqual(selected, [('StatefulSet', 'wotlk-mariadb')])
        self.assertEqual(db['egress'], [])
        self.assertEqual(db['ingress'], [tcp_rule('from', 3306,
            pod_peer({'app': 'wotlk-authserver'}),
            pod_peer({'app': 'wotlk-worldserver'}),
            pod_peer({'app': 'grimguzzler-registration'}),
            GATUS)])

    def test_registration_and_restart_candidates_are_scoped(self):
        policies = {d['metadata']['name']: d['spec']
                    for d in documents(self.root / 'networkpolicies.yaml')}
        self.assertEqual(policies['wotlk-registration-candidate']['ingress'],
                         [tcp_rule('from', 80, CLOUDFLARED, GATUS, HOMEPAGE)])
        job, = documents('apps/wotlk/restart-cronjob.yaml')
        pod = job['spec']['jobTemplate']['spec']['template']
        restart = policies['wotlk-restart-candidate']
        self.assertEqual(restart['podSelector'], {'matchExpressions': [{
            'key': self.label, 'operator': 'In', 'values': [pod['metadata']['labels'][self.label]],
        }]})
        self.assertEqual(restart['ingress'], [])
        restart_dns, restart_soap = restart['egress']
        self.assertEqual(restart_soap, tcp_rule('to', 7878, pod_peer({'app': 'wotlk-worldserver'})))
        self.assertEqual(set(restart_dns), {'to', 'ports'})
        self.assertEqual(restart_dns['to'], DNS['to'])
        self.assertCountEqual(restart_dns['ports'], DNS['ports'])
        self.assertEqual(policies['wotlk-restart-apiserver-candidate'], {
            'endpointSelector': {'matchLabels': {
                self.label: 'weekly-restart',
                'io.cilium.k8s.policy.serviceaccount': pod['spec']['serviceAccountName'],
            }},
            'egress': [{'toEntities': ['kube-apiserver'],
                        'toPorts': [{'ports': [{'port': '6443', 'protocol': 'TCP'}]}]}],
        })
        self.assertEqual(len(policies), 5)

class DashboardSecurityNetworkPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policies = {(d['metadata']['namespace'], d['metadata']['name']): d['spec']
                        for d in documents('clusters/home/apps/dashboard-security/policies/networkpolicies.yaml')}

    def test_homepage_egress_matches_configured_monitors(self):
        spec = self.policies['homepage', 'homepage-candidate']
        # Match the configured Service URLs to their actual backend ports.
        monitors = {
            ('homepage', 'homepage', 3000): ('homepage', 3000),
            ('immich', 'immich-server', 2283): ('immich-server', 2283),
            ('wger', 'wger', 80): ('wger', 8080),
            ('stirling-pdf', 'stirling-pdf', 80): ('stirling-pdf', 8080),
            ('koito', 'koito-web', 80): ('koito', 4110),
            ('media', 'jellyfin', 8096): ('jellyfin', 8096),
            ('media', 'jellyseerr', 5055): ('jellyseerr', 5055),
            ('media', 'sonarr', 8989): ('sonarr', 8989),
            ('media', 'radarr', 7878): ('radarr', 7878),
            ('media', 'sabnzbd', 8080): ('sabnzbd', 8080),
            ('media', 'prowlarr', 9696): ('prowlarr', 9696),
            ('wotlk', 'grimguzzler-registration', 80): ('grimguzzler-registration', 80),
            ('security', 'vaultwarden', 80): ('vaultwarden', 80),
            ('longhorn-system', 'longhorn-frontend', 80): ('longhorn-ui', 8000),
            ('home-assistant', 'home-assistant', 8123): None,
        }
        groups, = documents('apps/homepage/config/services.yaml')
        actual = set()
        for group in groups:
            for entries in group.values():
                for entry in entries:
                    for service in entry.values():
                        if 'siteMonitor' in service:
                            url = urlsplit(service['siteMonitor'])
                            name, namespace, *_ = url.hostname.split('.')
                            actual.add((namespace, name, url.port))
        self.assertEqual(actual, set(monitors))
        expected = [tcp_rule('to', port, pod_peer({'app': app}, ns))
                    for (ns, _, _), backend in monitors.items() if backend
                    for app, port in [backend]]
        dns, *egress = spec['egress']
        self.assertEqual(dns['to'], DNS['to'])
        self.assertCountEqual(dns['ports'], DNS['ports'])
        self.assertCountEqual(egress, expected)
        self.assertEqual(self.policies['homepage', 'homepage-ha-candidate']['egress'], [{
            'toEntities': ['host', 'remote-node'],
            'toPorts': [{'ports': [{'port': '8123', 'protocol': 'TCP'}]}],
        }])

    def test_reciprocal_monitor_and_asset_rules(self):
        for ns, app, port in (('immich', 'immich-server', 2283), ('wger', 'wger', 8080)):
            spec = self.policies[ns, 'homepage-monitor-candidate']
            self.assertEqual(spec, {
                'podSelector': {'matchLabels': {'app': app}},
                'policyTypes': ['Ingress'],
                'ingress': [tcp_rule('from', port, HOMEPAGE)],
            })
        spec = self.policies['homepage', 'homepage-assets-candidate']
        self.assertEqual(spec['ingress'], [tcp_rule('from', 8080, CLOUDFLARED, GATUS)])
        self.assertEqual(spec['policyTypes'], ['Ingress', 'Egress'])
        self.assertEqual(spec['egress'], [])
        self.assertNotIn(('homepage', 'homepage-assets-apiserver-candidate'), self.policies)
        self.assertNotIn(('flux-system', 'homepage-artifact-candidate'), self.policies)
        self.assertEqual(self.policies['homepage', 'homepage-apiserver-candidate'], {
            'endpointSelector': {'matchLabels': {'app': 'homepage'}},
            'egress': [{'toEntities': ['kube-apiserver'],
                        'toPorts': [{'ports': [{'port': '6443', 'protocol': 'TCP'}]}]}],
        })

    def test_assets_use_immutable_image_without_credentials_or_pvc_mount(self):
        deployment, = documents('apps/homepage/assets-deployment.yaml')
        pod = deployment['spec']['template']['spec']
        self.assertIs(pod['automountServiceAccountToken'], False)
        self.assertNotIn('serviceAccountName', pod)
        self.assertNotIn('initContainers', pod)
        self.assertEqual(pod['volumes'], [{'name': 'tmp', 'emptyDir': {}}])
        nginx, = pod['containers']
        self.assertRegex(nginx['image'], r'^ghcr\.io/rovxbot/homepage-assets@sha256:[0-9a-f]{64}$')
        self.assertEqual(nginx['volumeMounts'], [{'name': 'tmp', 'mountPath': '/tmp'}])
        for key in ('startupProbe', 'readinessProbe'):
            self.assertEqual(nginx[key]['httpGet'], {'path': '/assets/998981.jpg', 'port': 'http'})
        inventory, = documents('apps/homepage/kustomization.yaml')
        self.assertNotIn('assets-pvc.yaml', inventory['resources'])
        self.assertFalse((ROOT / 'apps/homepage/assets-pvc.yaml').exists())

    def test_nodeports_and_vaultwarden_egress_gate(self):
        for path, port, nodeport in (('apps/homepage/service.yaml', 3000, 30300),
                                     ('apps/vaultwarden/service.yaml', 80, 32080)):
            service, = documents(path)
            self.assertEqual(service['spec']['type'], 'NodePort')
            self.assertEqual(service['spec']['ports'][0]['targetPort'], port)
            self.assertEqual(service['spec']['ports'][0]['nodePort'], nodeport)
        vault = self.policies['security', 'vaultwarden-candidate']
        self.assertEqual(vault['policyTypes'], ['Ingress'])
        self.assertNotIn('egress', vault)
        self.assertEqual(vault['ingress'], [tcp_rule('from', 80, CLOUDFLARED, GATUS,
                                                    HOMEPAGE, {'ipBlock': {'cidr': '192.168.1.0/24'}})])
        self.assertEqual(len(self.policies), 7)
