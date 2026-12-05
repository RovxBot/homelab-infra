"""Guard the runner pool and public egress boundaries before activation."""

from ipaddress import ip_network
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[3]


def policy_documents(path):
    return [doc for doc in yaml.safe_load_all((ROOT / path).read_text())
            if doc['kind'] in {'NetworkPolicy', 'CiliumNetworkPolicy'}]


def specs(path):
    return {doc['metadata']['name']: doc['spec'] for doc in policy_documents(path)}


class NetworkPolicyTests(unittest.TestCase):
    def test_job_namespaces_isolate_pods_without_the_matching_pool_label(self):
        policies = (policy_documents('apps/gitea-runners/egress.yaml')
                    + policy_documents('apps/gitea-runners/networkpolicies.yaml'))
        for namespace, pool in (('gitea-jobs', 'core-linux'),
                                ('wowdecomp-ci-jobs', 'wowdecomp-linux')):
            with self.subTest(namespace=namespace):
                scoped = [doc for doc in policies if doc['metadata']['namespace'] == namespace]
                self.assertCountEqual([doc['metadata']['name'] for doc in scoped],
                                      ['runner-jobs-default-deny', f'{pool}-jobs'])
                self.assertTrue(all(doc['kind'] == 'NetworkPolicy' for doc in scoped))
                rules = {doc['metadata']['name']: doc['spec'] for doc in scoped}
                self.assertEqual(rules['runner-jobs-default-deny'], {
                    'podSelector': {},
                    'policyTypes': ['Ingress', 'Egress'],
                    'ingress': [],
                    'egress': [],
                })
                # Additive rules can grant traffic only to Pods with this label.
                self.assertEqual(rules[f'{pool}-jobs']['podSelector'], {
                    'matchLabels': {'homelab.cooked.beer/runner-pool': pool},
                })

    def test_dynamic_https_excludes_private_and_management_ranges(self):
        gitea = specs('apps/gitea/egress.yaml')
        runners = specs('apps/gitea-runners/egress.yaml')
        for policy in (gitea['gitea-external-egress'], runners['gitea-runner-egress'],
                       runners['core-linux-jobs']):
            external = [rule for rule in policy['egress']
                        if any('ipBlock' in peer for peer in rule['to'])]
            self.assertEqual(len(external), 1)
            rule, = external
            self.assertEqual(rule['ports'], [{'port': 443, 'protocol': 'TCP'}])
            peer, = rule['to']
            block = peer['ipBlock']
            self.assertEqual(block['cidr'], '0.0.0.0/0')
            exceptions = [ip_network(cidr) for cidr in block['except']]
            for cidr in ('10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
                         '172.16.0.0/12', '192.168.0.0/16'):
                self.assertTrue(any(ip_network(cidr).subnet_of(net) for net in exceptions), cidr)

    def test_each_job_can_reach_only_its_own_pool_cache(self):
        policies = specs('apps/gitea-runners/egress.yaml')
        ingress = specs('apps/gitea-runners/networkpolicies.yaml')
        for pool, controller, config in (
            ('core-linux', 'gitea-runner', 'config.yaml'),
            ('wowdecomp-linux', 'wowdecomp-linux-runner', 'wowdecomp/config.yaml'),
        ):
            with self.subTest(pool=pool):
                policy = policies[f'{pool}-jobs']
                labels = {'homelab.cooked.beer/runner-pool': pool}
                namespace = yaml.safe_load((ROOT / 'apps/gitea-runners' / config).read_text())['kubernetes']['namespace']
                self.assertEqual(policy['podSelector']['matchLabels'], labels)
                self.assertEqual(set(policy['policyTypes']), {'Ingress', 'Egress'})
                self.assertEqual(policy['ingress'], [])
                cluster_rules = [rule for rule in policy['egress'] if 'ipBlock' not in rule['to'][0]]
                self.assertEqual([rule['ports'] for rule in cluster_rules], [
                    [{'port': 53, 'protocol': 'UDP'}, {'port': 53, 'protocol': 'TCP'}],
                    [{'port': 3000, 'protocol': 'TCP'}],
                    [{'port': 8088, 'protocol': 'TCP'}],
                ])
                self.assertEqual(cluster_rules[-1]['to'], [{
                    'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'gitea-runners'}},
                    'podSelector': {'matchLabels': {'app': controller}},
                }])
                cache_ingress = ingress[f'{controller}-ingress']['ingress'][-1]
                self.assertEqual(cache_ingress['ports'], [{'port': 8088, 'protocol': 'TCP'}])
                self.assertEqual(cache_ingress['from'], [{
                    'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': namespace}},
                    'podSelector': {'matchLabels': labels},
                }])

    def test_fixed_proxy_rules_cover_the_same_public_ipv4_ranges(self):
        mcp = specs('apps/gitea/mcp.yaml')['gitea-mcp-ingress']
        wowdecomp = specs('apps/gitea-runners/egress.yaml')['wowdecomp-linux-jobs']
        self.assertEqual(mcp['egress'][-1], wowdecomp['egress'][-1])
        self.assertEqual(mcp['egress'][-1]['ports'], [{'port': 443, 'protocol': 'TCP'}])
        for peer in mcp['egress'][-1]['to']:
            self.assertTrue(ip_network(peer['ipBlock']['cidr']).is_global)

    def test_runner_controller_identities_are_pool_scoped(self):
        root = ROOT / 'apps/gitea-runners'
        documents = [
            doc for path in ('rbac.yaml', 'runner.yaml', 'wowdecomp/resources.yaml')
            for doc in yaml.safe_load_all((root / path).read_text())
        ]
        accounts = [doc for doc in documents if doc['kind'] == 'ServiceAccount']
        bindings = [doc for doc in documents if doc['kind'] == 'RoleBinding']
        roles = [doc for doc in documents if doc['kind'] == 'Role']
        deployments = {doc['metadata']['name']: doc for doc in documents
                       if doc['kind'] == 'Deployment'}
        pools = (
            ('gitea-runner', 'core-linux-runner', 'gitea-jobs', 'config.yaml'),
            ('wowdecomp-linux-runner', 'wowdecomp-linux-runner',
             'wowdecomp-ci-jobs', 'wowdecomp/config.yaml'),
        )
        self.assertCountEqual(
            [(doc['metadata']['namespace'], doc['metadata']['name']) for doc in accounts],
            [('gitea-runners', account) for _, account, _, _ in pools],
        )
        self.assertEqual(len(bindings), 2)
        self.assertEqual(len(roles), 2)
        self.assertFalse(any(doc['kind'] == 'ClusterRoleBinding' for doc in documents))
        expected_permissions = {
            ('pods',): {'create', 'get', 'list', 'delete'},
            ('pods/exec',): {'create', 'get'},
            ('pods/log',): {'get'},
            ('secrets',): {'create', 'delete'},
        }
        for controller, account, namespace, config_path in pools:
            with self.subTest(controller=controller):
                sa, = [doc for doc in accounts if doc['metadata']['name'] == account]
                self.assertIs(sa['automountServiceAccountToken'], False)
                pod = deployments[controller]['spec']['template']['spec']
                self.assertEqual(pod['serviceAccountName'], account)
                self.assertIs(pod['automountServiceAccountToken'], True)
                config = yaml.safe_load((root / config_path).read_text())
                self.assertEqual(config['kubernetes']['namespace'], namespace)
                binding, = [doc for doc in bindings
                            if doc['metadata']['namespace'] == namespace]
                self.assertEqual(binding['subjects'], [{
                    'kind': 'ServiceAccount', 'name': account,
                    'namespace': 'gitea-runners',
                }])
                self.assertEqual(binding['roleRef'], {
                    'apiGroup': 'rbac.authorization.k8s.io',
                    'kind': 'Role', 'name': 'runner',
                })
                role, = [doc for doc in roles if doc['metadata']['namespace'] == namespace]
                self.assertEqual(role['metadata']['name'], 'runner')
                self.assertEqual(len(role['rules']), len(expected_permissions))
                for rule in role['rules']:
                    self.assertEqual(set(rule), {'apiGroups', 'resources', 'verbs'})
                    self.assertEqual(rule['apiGroups'], [''])
                self.assertEqual({tuple(rule['resources']): set(rule['verbs'])
                                  for rule in role['rules']}, expected_permissions)
