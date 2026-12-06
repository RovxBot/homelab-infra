"""Keep the shared connector policy in step with its configured origins."""
from pathlib import Path
import unittest
from urllib.parse import urlsplit

import yaml


ROOT = Path(__file__).resolve().parents[2]
CLOUDFLARED = ROOT / 'infra/cloudflared'

# Services whose backend port or selector differs from the origin URL.
BACKENDS = {
    'gitea-http.gitea': (3000, {'app.kubernetes.io/name': 'gitea', 'app.kubernetes.io/instance': 'gitea'}),
    'homepage-assets.homepage': (8080, {'app': 'homepage-assets'}),
    'invoiceninja.invoiceninja': (8080, {'app': 'invoiceninja'}),
    'koito-web.koito': (4110, {'app': 'koito'}),
    'memos-web.memos': (5230, {'app': 'memos'}),
    'stirling-pdf.stirling-pdf': (8080, {'app': 'stirling-pdf'}),
    'wger.wger': (8080, {'app': 'wger'}),
    'kubernetes-mcp-portal-oauth.diagnostics-pilot': (8444, {'app': 'kubernetes-mcp-portal'}),
}


def connection(namespace, labels, port, protocol='TCP'):
    return namespace, tuple(sorted(labels.items())), port, protocol


class CloudflaredPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = yaml.safe_load((CLOUDFLARED / 'networkpolicies.yaml').read_text())
        cls.host_policy = yaml.safe_load((CLOUDFLARED / 'policies/home-assistant.yaml').read_text())

    def test_workload_peers_match_active_origins_dns_and_candidate_oauth_port(self):
        shared = yaml.safe_load((CLOUDFLARED / 'config.yaml').read_text())['ingress']
        portal = ROOT / 'infra/kubernetes-mcp/portal/cloudflared-ingress.example.yaml'
        candidate = yaml.safe_load(portal.read_text())
        expected = {
            connection('kube-system', {'k8s-app': 'kube-dns'}, 53, protocol)
            for protocol in ('UDP', 'TCP')
        }
        host_origin_count = 0
        for route in shared + candidate:
            target = urlsplit(route['service'])
            if route['service'] == 'http_status:404':
                continue
            self.assertIn(target.scheme, ('http', 'https'))
            name, namespace, suffix = target.hostname.split('.', 2)
            self.assertEqual(suffix, 'svc.cluster.local')
            if (name, namespace) == ('home-assistant', 'home-assistant'):
                self.assertEqual(target.port, 8123)
                host_origin_count += 1
                continue
            port, selector = BACKENDS.get(f'{name}.{namespace}', (target.port, {'app': name}))
            expected.add(connection(namespace, selector, port))

        actual = {
            connection(peer['namespaceSelector']['matchLabels']['kubernetes.io/metadata.name'],
                       peer['podSelector']['matchLabels'], port['port'], port['protocol'])
            for rule in self.policy['spec']['egress']
            for peer in rule['to'] if 'ipBlock' not in peer
            for port in rule['ports']
        }
        self.assertEqual(actual, expected)
        self.assertEqual(host_origin_count, 1)
        self.assertEqual(self.host_policy['spec']['endpointSelector']['matchLabels'], {'app': 'cloudflared'})
        self.assertEqual(self.host_policy['spec']['egress'], [{
            'toEntities': ['host', 'remote-node'],
            'toPorts': [{'ports': [{'port': '8123', 'protocol': 'TCP'}]}],
        }])

    def test_edge_peers_match_the_dedicated_tunnel(self):
        dedicated_path = ROOT / 'infra/cloudflared-mcp/networkpolicy.yaml'
        dedicated = yaml.safe_load(dedicated_path.read_text())

        def edge_destinations(policy):
            return {
                (peer['ipBlock']['cidr'], port['port'], port['protocol'])
                for rule in policy['spec']['egress']
                for peer in rule['to'] if 'ipBlock' in peer
                for port in rule['ports']
            }

        expected = edge_destinations(dedicated)
        self.assertEqual(len(expected), 40)
        self.assertEqual({(port, protocol) for _, port, protocol in expected}, {(7844, 'TCP'), (7844, 'UDP')})
        self.assertEqual(edge_destinations(self.policy), expected)


if __name__ == '__main__':
    unittest.main()
