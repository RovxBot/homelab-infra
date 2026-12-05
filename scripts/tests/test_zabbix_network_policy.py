"""Guard the isolated Zabbix PostgreSQL ingress contract."""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]


def documents(path):
    with (ROOT / path).open() as source:
        return list(yaml.safe_load_all(source))


class ZabbixNetworkPolicyTests(unittest.TestCase):
    def test_database_policy_matches_only_the_two_database_clients(self):
        zabbix = Path('infra/zabbix')
        service, database = documents(zabbix / 'postgres.yaml')
        selector = {'app': 'zabbix-postgres'}
        self.assertEqual(service['spec']['type'], 'ClusterIP')
        self.assertEqual(service['spec']['selector'], selector)
        self.assertEqual(database['spec']['template']['metadata']['labels'], selector)
        self.assertEqual(service['spec']['ports'], [
            {'name': 'postgres', 'port': 5432, 'targetPort': 'postgres'},
        ])
        postgres, = database['spec']['template']['spec']['containers']
        self.assertIn({'name': 'postgres', 'containerPort': 5432}, postgres['ports'])

        clients = []
        for name, filename in (('zabbix-server', 'server.yaml'), ('zabbix-frontend', 'frontend.yaml')):
            deployment, = [doc for doc in documents(zabbix / filename) if doc['kind'] == 'Deployment']
            template = deployment['spec']['template']
            self.assertEqual(template['metadata']['labels']['app'], name)
            self.assertFalse(template['spec'].get('hostNetwork', False))
            self.assertTrue(any(
                env.get('value') == service['metadata']['name']
                for container in template['spec']['containers']
                for env in container.get('env', [])
                if env['name'] == 'DB_SERVER_HOST'
            ))
            clients.append({'podSelector': {'matchLabels': {'app': name}}})

        policy, = documents(zabbix / 'policies/networkpolicies.yaml')
        self.assertEqual(policy['metadata']['namespace'], 'zabbix')
        self.assertEqual(policy['spec'], {
            'podSelector': {'matchLabels': selector},
            'policyTypes': ['Ingress'],
            'ingress': [{'from': clients, 'ports': [{'protocol': 'TCP', 'port': 5432}]}],
        })
